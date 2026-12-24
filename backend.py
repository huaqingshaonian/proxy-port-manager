from __future__ import annotations
import ipaddress, re
import ctypes
from ctypes import wintypes
from concurrent.futures import ThreadPoolExecutor
import copy, json, socket, subprocess, sys, time, uuid, os, threading, logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import requests
from urllib.parse import quote
from subscription_parser import parse_subscription, read_source, atomic_write
from desktop_proxy import desktop_rules
from windows_network import tun_preflight, wait_for_tun, cleanup_tun

BASE = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).parent
RESOURCE = Path(getattr(sys, '_MEIPASS', BASE))
DATA = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData' / 'Local'))) / 'ProxyManager'
PROBE_TARGETS = {
    'cloudflare': ('Cloudflare', 'https://cp.cloudflare.com/generate_204', (204,)),
    'firefox': ('Firefox', 'https://detectportal.firefox.com/success.txt', (200,)),
}

def migrate_data():
    DATA.mkdir(parents=True, exist_ok=True)
    old = BASE / 'data' / 'nodes.json'
    if not (DATA / 'nodes.json').exists() and old.exists():
        content = old.read_text('utf-8')
        json.loads(content)
        atomic_write(DATA / 'nodes.json', content)


def port_free(port, listen="127.0.0.1"):
    sockets=[]
    try:
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            s=socket.socket(socket.AF_INET, kind); sockets.append(s)
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'): s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            s.bind((listen,port))
        return True
    except OSError: return False
    finally:
        for s in sockets: s.close()

def import_nodes(text, subscription, start, existing, skip_busy=True, dedupe=True, pin=False):
    if subscription:
        if not text.strip().startswith(('https://','http://')): raise ValueError('请输入 HTTP 或 HTTPS 订阅链接')
        text=read_source(text.strip(), timeout=15, retries=0)
    nodes, errors=parse_subscription(text)
    result=[]; skipped=[]; duplicates=0
    ids={n['id'] for n in existing}; ports={n['port'] for n in existing}
    pin_order=max([n.get('pin',0) for n in existing]+[0])
    for n in nodes:
        if not n.get('mihomo_proxy'): errors.append({'error':n.get('export_error','无法转换')}); continue
        if dedupe and n['id'] in ids: duplicates+=1; continue
        if start>65535: raise ValueError('端口超出范围')
        while start in ports or not port_free(start):
            if not skip_busy: raise ValueError(f'端口 {start} 已占用')
            skipped.append(start); start+=1
            if start>65535: raise ValueError('没有足够的可用端口，请降低起始端口')
        if start>65535: raise ValueError('端口超出范围')
        pin_order+=1
        n.update(key=uuid.uuid4().hex,port=start,pin=pin_order if pin else 0,enabled=False,status='未检测',delay=None,checked='',source='机场订阅' if subscription else '手动添加')
        result.append(n); ids.add(n['id']); ports.add(start); start+=1
    if not result and not duplicates: raise ValueError('没有可导入的节点：'+ '；'.join(dict.fromkeys(e.get('error',e.get('message','格式无效')) for e in errors)) if errors else '没有可导入的节点，请检查链接或订阅格式')
    return result, f'新增 {len(result)} 个，重复 {duplicates} 个，跳过占用端口 {len(skipped)} 个，不支持或无效 {len(errors)} 个'

LAN_NETWORKS = tuple(ipaddress.ip_network(x) for x in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16','fc00::/7'))

def validate_direct_entries(entries):
    result=[]; seen=set()
    for entry in entries:
        address=entry.get('address','').strip().rstrip('.')
        if not address: raise ValueError('直连地址不能为空')
        try:
            network=ipaddress.ip_network(address,strict=True)
        except ValueError:
            if '/' in address or ':' in address or re.fullmatch(r'[0-9.]+',address):
                raise ValueError('无效的 IP 或网段：'+address)
            try: address=address.encode('idna').decode('ascii').lower()
            except UnicodeError: raise ValueError('无效域名：'+address)
            if len(address)>253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',part) for part in address.split('.')):
                raise ValueError('请输入精确域名，不含协议、路径、端口或通配符')
            kind='domain'
        else:
            if not any(network.version==lan.version and network.subnet_of(lan) for lan in LAN_NETWORKS):
                raise ValueError('仅允许内网 IP 或网段，不允许公网、回环及链路本地地址：'+address)
            address=str(network) if '/' in address else str(network.network_address)
            kind='ip'
        if address in seen: raise ValueError('地址重复：'+address)
        seen.add(address)
        result.append({'address':address,'enabled':bool(entry.get('enabled',True)),'note':str(entry.get('note','')),'kind':kind})
    return result

def config_for(nodes, listen="127.0.0.1", direct_entries=(), proxy_auth=None, *, desktop=None):
    """生成配置字典，不写文件。

    nodes 为必填节点列表，listen 为监听 IP 字符串（默认回环），
    direct_entries 为可选直连规则序列（默认空），proxy_auth 为可选
    (用户名, 密码) 字符串元组（默认 None）。desktop 为可选桌面配置字典，
    含节点 key、端口 port、模式 mode、规则列表 rules 和可选 tun 网卡名称。
    规则无效时抛 ValueError。
    """
    cfg={'mode':'rule','log-level':'warning','allow-lan':listen != '127.0.0.1','ipv6':True,'listeners':[],'proxies':[],'rules':['MATCH,REJECT']}
    entries=validate_direct_entries(direct_entries)
    rules=[]
    for entry in entries:
        if not entry['enabled']: continue
        address=entry['address']
        if entry['kind']=='domain':
            cfg.setdefault('sub-rules',{})['lan-only']=[
                f"{'IP-CIDR6' if lan.version==6 else 'IP-CIDR'},{lan},DIRECT" for lan in LAN_NETWORKS]+['MATCH,REJECT']
            rules.append(f'SUB-RULE,(DOMAIN,{address}),lan-only')
        else:
            net=ipaddress.ip_network(address)
            rules.append(f"{'IP-CIDR6' if net.version==6 else 'IP-CIDR'},{net},DIRECT,no-resolve")
    for n in nodes:
        if not n['enabled']: continue
        p=copy.deepcopy(n['mihomo_proxy']); p['name']='node-'+n['key']; cfg['proxies'].append(p)
        cfg['listeners'].append({'name':'in-'+n['key'],'type':'mixed','listen':listen,'port':n['port'],'udp':True})
        if proxy_auth:
            username, password = proxy_auth
            cfg['listeners'][-1]['users'] = [{'username': username, 'password': password}]
        rules.append(f"IN-NAME,in-{n['key']},{p['name']}")
    cfg['rules']=rules+['MATCH,REJECT']
    if desktop:
        target = 'node-' + desktop['key']
        if target not in {p['name'] for p in cfg['proxies']}:
            raise ValueError('请先选择一个已启用的桌面代理节点。')
        # 桌面和 TUN 的规则独立于旧固定端口的绑定和直连白名单。
        sub = desktop_rules(desktop['rules'] if desktop['mode'] == 'rule' else (), target)
        cfg.setdefault('sub-rules', {})['desktop-route'] = sub
        cfg['find-process-mode'] = 'always'
        cfg['listeners'].append({'name':'desktop-in', 'type':'mixed', 'listen':'127.0.0.1',
                                 'port':desktop['port'], 'udp':True, 'users':[],
                                 'rule':'desktop-route'})
        if desktop.get('tun'):
            cfg['tun'] = {'enable':True, 'device':desktop['tun'], 'stack':'gvisor',
                          'auto-route':True, 'auto-detect-interface':True,
                          'dns-mode':'disabled', 'strict-route':False}
            # 透明入站通常只收到 IP，从 HTTP/TLS/QUIC 识别域名供规则匹配。
            # 不替换连接目标，也不更改 Windows 现有 DNS。
            cfg['sniffer'] = {'enable':True, 'override-destination':False, 'parse-pure-ip':True,
                              'sniff':{'HTTP':{'ports':[80, '8080-8880']},
                                       'TLS':{'ports':[443, 8443]}, 'QUIC':{'ports':[443, 8443]}},
                              'skip-src-address':['127.0.0.0/8', '::1/128']}
            cfg['rules'].insert(0, 'SUB-RULE,(IN-TYPE,TUN),desktop-route')
    return cfg

class _ChildJob:
    """Windows Job Object 在 GUI 崩溃时也回收受管的子进程。"""

    def __init__(self):
        class BasicLimits(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                        ('flags', wintypes.DWORD), ('min_ws', ctypes.c_size_t),
                        ('max_ws', ctypes.c_size_t), ('process_count', wintypes.DWORD),
                        ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                        ('scheduling', wintypes.DWORD)]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [('basic', BasicLimits), ('io', ctypes.c_ulonglong * 6),
                        ('memory', ctypes.c_size_t * 4)]

        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = (
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        self.kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def assign(self, process):
        # Popen 已持有真实进程句柄，直接使用它可避免 PID 被回收后误绑其他进程。
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            error = ctypes.get_last_error()
            if process.poll() is None:
                raise ctypes.WinError(error)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _listener_ready(listener, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    host = '127.0.0.1' if listener['listen'] == '0.0.0.0' else listener['listen']
    users = listener.get('users')
    method = b'\x02' if users else b'\x00'
    try:
        with socket.create_connection((host, listener['port']), min(.3, remaining)) as peer:
            with peer.makefile('rb') as response:
                # 只完成 SOCKS5 握手和本地认证，不发出 CONNECT，避免探测依赖外部节点。
                peer.sendall(b'\x05\x01' + method)
                if response.read(2) != b'\x05' + method:
                    return False
                if not users:
                    return True
                username = users[0]['username'].encode()
                password = users[0]['password'].encode()
                if not 1 <= len(username) <= 255 or not 1 <= len(password) <= 255:
                    return False
                peer.sendall(b'\x01' + bytes([len(username)]) + username + bytes([len(password)]) + password)
                return response.read(2) == b'\x01\x00'
    except OSError:
        return False


class Core:
    def __init__(self):
        """初始化未启动的核心，无参数，不启动进程或写文件。"""
        self.process=None; self.log=None; self.log_thread=None; self.listen="127.0.0.1"; self.direct_entries=[]
        self.proxy_auth = None
        self._job = None
        self._last_good = None
        self._ready = False
        self.desktop = None
        self._tun_active = None
    def running(self): return self.process is not None and self.process.poll() is None

    def ready(self):
        """返回是否已完成监听验证且核心仍存活，无参数，无副作用。"""
        return self._ready and self.running()

    def stop(self):
        """关闭受管进程、日志和 Job Object，无参数、无返回值。"""
        self._ready = False
        if self.running():
            self.process.terminate()
            try: self.process.wait(timeout=5)
            except subprocess.TimeoutExpired: self.process.kill(); self.process.wait()
        self.process=None
        if self.log_thread: self.log_thread.join(timeout=3); self.log_thread=None
        if self.log: self.log.close(); self.log=None
        if self._job:
            self._job.close()
            self._job = None
        if self._tun_active:
            cleanup_tun(self._tun_active)
            self._tun_active = None
            (DATA/'tun-restore.txt').unlink(missing_ok=True)

    def recover_tun(self):
        """尝试清理上次退出遗留的专用 TUN 路由，无参数，失败抛 OSError/ValueError。"""
        path = DATA/'tun-restore.txt'
        if path.is_file():
            cleanup_tun(path.read_text('utf-8').strip())
            path.unlink()

    def _spawn(self, args, **options):
        if self._job is None:
            self._job = _ChildJob()
        process = subprocess.Popen(args, creationflags=0x08000000, **options)
        try:
            self._job.assign(process)
        except OSError:
            process.kill()
            process.communicate()
            raise
        return process

    def _args(self, path):
        return [str(RESOURCE/'mihomo.exe'), '-d', str(DATA/'runtime'), '-f', str(path)]

    def _validate(self, config):
        path = DATA/'runtime.candidate.json'
        atomic_write(path, json.dumps(config, ensure_ascii=False))
        try:
            args = self._args(path)
            with self._spawn([args[0], '-t', *args[1:]], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL) as check:
                try:
                    status = check.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    check.kill()
                    check.wait()
                    raise ValueError('核心配置校验超时。') from None
            if status:
                raise ValueError(f'核心配置校验失败（退出码 {status}）。请检查新节点或规则。')
        finally:
            path.unlink(missing_ok=True)

    def _activate(self, config):
        self.stop()
        tun = config.get('tun', {}).get('device')
        if tun:
            tun_preflight(tun)
        listeners = config['listeners']
        conflicts = [item['port'] for item in listeners if not port_free(item['port'], item['listen'])]
        if conflicts:
            raise ValueError(f"端口 {conflicts[0]} 已被占用，请修改本地端口。")
        path = DATA/'runtime.json'
        atomic_write(path, json.dumps(config, ensure_ascii=False))
        if not listeners:
            return
        try:
            if tun:
                atomic_write(DATA/'tun-restore.txt', tun)
            self._tun_active = tun
            self._launch(path, listeners)
            if tun:
                wait_for_tun(tun, config['tun'].get('route-address', ()))
        except Exception:
            self.stop()
            raise
        self._ready = True

    def _launch(self, path, listeners):
        self.log=RotatingFileHandler(DATA/'core.log', maxBytes=2*1024*1024, backupCount=2, encoding='utf-8')
        self.process=self._spawn(self._args(path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        pipe=self.process.stdout; handler=self.log
        def consume():
            try:
                while True:
                    chunk=pipe.readline(8192)
                    if not chunk: break
                    handler.emit(logging.LogRecord('mihomo',logging.WARNING,'',0,chunk.decode('utf-8','replace').rstrip(),(),None))
            finally: pipe.close()
        self.log_thread=threading.Thread(target=consume,daemon=True); self.log_thread.start()
        deadline = time.monotonic() + 8
        pending = listeners
        with ThreadPoolExecutor(max_workers=min(len(pending), 32)) as pool:
            while pending and self.running() and time.monotonic() < deadline:
                failures = pool.map(_listener_ready, pending, [deadline] * len(pending))
                pending = [item for item, ready in zip(pending, failures) if not ready]
                if pending:
                    time.sleep(.08)
        if not self.running():
            raise ValueError('Mihomo 启动后退出，请查看 core.log。')
        if pending:
            raise ValueError(f"代理端口 {pending[0]['port']} 未通过就绪检查，请查看 core.log。")

    def start(self, nodes, *, commit=None):
        """应用必填节点列表，所有监听端口验证通过后记录为可恢复配置。

        commit 为可选无参回调，默认 None，在端口就绪后提交调用方的数据。
        无返回值。可能启动或停止子进程并写入用户数据目录。校验、监听
        或提交失败时向调用方报告异常，并尝试恢复最近一次可用的配置。
        """
        config = (config_for(nodes, self.listen, self.direct_entries, self.proxy_auth, desktop=self.desktop)
                  if self.desktop else config_for(nodes, self.listen, self.direct_entries, self.proxy_auth)
                  if self.proxy_auth else config_for(nodes, self.listen, self.direct_entries))
        # 候选文件校验失败时，现有进程和 runtime.json 均继续使用旧配置。
        self._validate(config)
        previous = self._last_good
        runtime = DATA/'runtime.json'
        previous_text = runtime.read_text('utf-8') if previous is None and runtime.is_file() else None
        try:
            self._activate(config)
            if commit is not None:
                commit()
        except Exception as exc:
            self.stop()
            if previous is not None:
                try:
                    self._activate(previous)
                except (ValueError, OSError) as rollback:
                    # 即使旧端口暂不可用，磁盘上的配置也恢复为已验证版本。
                    atomic_write(DATA/'runtime.json', json.dumps(previous, ensure_ascii=False))
                    raise ValueError(f'{exc}\n旧配置恢复失败：{rollback}') from None
                raise ValueError(f'{exc}\n已恢复上一次可用配置。') from None
            if previous_text is not None:
                atomic_write(runtime, previous_text)
            else:
                runtime.unlink(missing_ok=True)
            raise
        self._last_good = config

    def can_restart(self):
        """返回是否有带监听端口的已验证配置，无参数，无副作用。"""
        return bool(self._last_good and self._last_good['listeners'])

    def restart(self):
        """用上次通过就绪检查的配置重启，保留原端口和规则。

        无参数、无返回值，更新运行文件和子进程。出错时抛 ValueError / OSError。
        """
        if not self.can_restart():
            raise ValueError('没有可恢复的运行配置。')
        self._activate(self._last_good)

def node_proxy_url(port, host='127.0.0.1', auth=None):
    """返回指定本地节点 HTTP 代理 URL，不连接网络。

    port 为必填整数端口（1～65535），host 为可选 IPv4 字符串（默认回环）。
    auth 为可选 (用户名, 密码) 字符串组，默认无认证。参数须已由配置验证。
    """
    userinfo = ''
    if auth:
        username, password = auth
        userinfo = f"{quote(username, safe='')}:{quote(password, safe='')}@"
    return f'http://{userinfo}{host}:{port}'


def probe(n):
    """经本地代理发起一次 HTTPS 检测，返回 (节点 key, 状态, 毫秒或 None)。

    n 为必填字典，含 key 和本地 port（1～65535）。可选 _probe_host
    默认回环，_probe_auth 默认无认证，_probe_url 和 _probe_statuses
    默认使用 Cloudflare。请求失败返回状态，缺少必填字段时抛 KeyError。
    """
    started=time.perf_counter()
    try:
        with requests.Session() as s:
            s.trust_env=False
            p = node_proxy_url(n['port'], n.get('_probe_host', '127.0.0.1'), n.get('_probe_auth'))
            _, default_url, default_statuses = PROBE_TARGETS['cloudflare']
            # 避免跟随目标跳转，确保一轮只请求用户选定的服务。
            with s.get(n.get('_probe_url', default_url), proxies={'http':p,'https':p},
                       timeout=(5,8), stream=True, allow_redirects=False) as r:
                status='在线' if r.status_code in n.get('_probe_statuses', default_statuses) else '连接失败'
        return n['key'],status,round((time.perf_counter()-started)*1000) if status=='在线' else None
    except requests.Timeout: return n['key'],'超时',None
    except requests.RequestException: return n['key'],'连接失败',None

