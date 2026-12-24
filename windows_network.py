"""管理当前 Windows 用户的代理设置，以及本工具 TUN 网卡的生命周期。"""
import ctypes as ct
from ctypes import wintypes as wt
import json
import re
import subprocess
import time

from subscription_parser import atomic_write


class _Value(ct.Union):
    _fields_ = [('number', wt.DWORD), ('pointer', ct.c_void_p), ('time', wt.FILETIME)]


class _Option(ct.Structure):
    _fields_ = [('option', wt.DWORD), ('value', _Value)]


class _Options(ct.Structure):
    _fields_ = [('size', wt.DWORD), ('connection', wt.LPWSTR), ('count', wt.DWORD),
                ('error', wt.DWORD), ('items', ct.POINTER(_Option))]


def _wininet(values=None):
    # 每次设置或恢复使用一个 WinINet 请求，保留 PAC、自动检测及代理绕过配置。
    api = ct.WinDLL('wininet', use_last_error=True)
    kernel = ct.WinDLL('kernel32', use_last_error=True)
    kernel.GlobalFree.argtypes = (ct.c_void_p,)
    query = api.InternetQueryOptionW
    query.argtypes = (wt.HANDLE, wt.DWORD, ct.c_void_p, ct.POINTER(wt.DWORD))
    write = api.InternetSetOptionW
    write.argtypes = (wt.HANDLE, wt.DWORD, ct.c_void_p, wt.DWORD)
    options = (_Option * 4)()
    for i, item in enumerate(options):
        item.option = i + 1
    request = _Options(ct.sizeof(_Options), None, len(options), 0, options)
    if values is None:
        # Windows 的有效代理状态和界面勾选状态可能不同，尤其是 PAC/WPAD。
        # 保存界面标记，恢复仍使用 INTERNET_PER_CONN_FLAGS（1）。
        for flag_option in (10, 1):
            options[0].option = flag_option
            size = wt.DWORD(ct.sizeof(request))
            try:
                if query(None, 75, ct.byref(request), ct.byref(size)):
                    return [options[0].value.number, *(
                        ct.wstring_at(item.value.pointer) if item.value.pointer else '' for item in options[1:]
                    )]
                error = ct.get_last_error()
            finally:
                for item in options[1:]:
                    if item.value.pointer:
                        kernel.GlobalFree(item.value.pointer)
                        item.value.pointer = None
        raise ct.WinError(error)
    strings = [ct.create_unicode_buffer(value) for value in values[1:]]
    options[0].value.number = values[0]
    for item, value in zip(options[1:], strings):
        item.value.pointer = ct.addressof(value)
    if not write(None, 75, ct.byref(request), ct.sizeof(request)):
        raise ct.WinError(ct.get_last_error())
    write(None, 39, None, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
    write(None, 37, None, 0)  # INTERNET_OPTION_REFRESH


class SystemProxy:
    """通过可恢复日志临时接管当前用户的 WinINet 代理。"""

    def __init__(self, journal, access=_wininet):
        """journal 为必填 Path；access 为可选读取/写入函数，默认连接 WinINet。

        构造不修改系统。接管时写日志，日志存在时可恢复此前网络设置。
        """
        self.journal = journal
        self.access = access

    def enable(self, port):
        """将当前用户代理设为回环端口 port（1～65535），失败抛 OSError/ValueError。"""
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('系统代理端口无效。')
        current = self.access()
        original = current
        if self.journal.is_file():
            state = json.loads(self.journal.read_text('utf-8'))
            if current == state['owned']:
                original = state['original']
            else:
                raise ValueError('系统代理已由其他程序修改，请先取消当前接管。')
        desired = [3, f'127.0.0.1:{port}', '', '']
        if desired == current and self.journal.is_file():
            return
        atomic_write(self.journal, json.dumps(dict(original=original, owned=desired, previous=current)))
        try:
            self.access(desired)
            if self.access() != desired:
                raise OSError('Windows 未确认代理设置已生效。')
            atomic_write(self.journal, json.dumps(dict(original=original, owned=desired)))
        except Exception:
            self.restore()
            raise

    def owns(self):
        """返回当前系统设置是否仍由本工具接管；无参数，读取失败抛 OSError。"""
        return self.journal.is_file() and self.access() == json.loads(
            self.journal.read_text('utf-8'))['owned']

    def restore(self):
        """恢复本工具仍拥有的系统代理设置，无参数；写入失败抛 OSError。"""
        if not self.journal.is_file():
            return
        state = json.loads(self.journal.read_text('utf-8'))
        current = self.access()
        if current == state['owned'] or current == state.get('previous'):
            if current != state['original']:
                self.access(state['original'])
                if self.access() != state['original']:
                    raise OSError('Windows 原代理尚未恢复，已保留恢复日志。')
        # 用户或其他客户端改过代理时，保留其新设置。
        self.journal.unlink(missing_ok=True)


def _powershell(script):
    try:
        command = '[Console]::OutputEncoding=[Text.Encoding]::UTF8;' + script
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                capture_output=True, creationflags=0x08000000, timeout=8)
    except subprocess.TimeoutExpired:
        raise OSError('Windows TUN 网卡检查或清理超时。') from None
    if result.returncode:
        diagnostic = result.stderr.decode('utf-8', 'replace')
        match = re.search(r'FullyQualifiedErrorId\s*:\s*([^\r\n]+)', diagnostic)
        detail = match.group(1).strip() if match else f'PowerShell {result.returncode}'
        raise OSError(f'无法读取或清理 Windows TUN 网卡（{detail}）。')
    return result.stdout.decode('utf-8', 'replace').strip()


def _validate_alias(alias):
    if not re.fullmatch(r'ProxyMgr-[0-9a-f]{8}', alias):
        raise ValueError('TUN 网卡名称无效。')


def tun_preflight(alias):
    """检查必填 TUN 网卡名称、管理员权限和默认路由；失败抛 ValueError/OSError。"""
    _validate_alias(alias)
    if not ct.windll.shell32.IsUserAnAdmin():
        raise ValueError('开启 TUN 需要以管理员身份重新运行本工具。')
    if _powershell(
        f"if (Get-NetAdapter -Name '{alias}' -ErrorAction SilentlyContinue) {{ 'conflict' }} "
        "elseif (!(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue)) { 'offline' }; exit 0"
    ):
        raise ValueError('TUN 前置检查失败，请确认默认网络可用且专用网卡名称未被占用。')


def wait_for_tun(alias, prefixes=()):
    """等待必填 TUN 网卡安装路由，失败抛 ValueError/OSError。

    prefixes 为可选 CIDR 序列，默认空时验证 IPv4 默认路由或完整的两条分拆路由。
    """
    _validate_alias(alias)
    expected = set(prefixes)
    until = time.monotonic() + 8
    while time.monotonic() < until:
        routes = set(_powershell(
            f"$a=Get-NetAdapter -Name '{alias}' -ErrorAction SilentlyContinue; "
            "if ($a) { Get-NetRoute -InterfaceIndex $a.ifIndex -ErrorAction SilentlyContinue | "
            "Select-Object -ExpandProperty DestinationPrefix }; exit 0"
        ).splitlines())
        if (expected <= routes if expected else
                '0.0.0.0/0' in routes or {'0.0.0.0/1', '128.0.0.0/1'} <= routes):
            return
        time.sleep(.2)
    raise ValueError('TUN 网卡未就绪或未接管路由。')


def cleanup_tun(alias):
    """清理必填专用网卡的残留路由，无返回值；系统操作失败时抛 OSError。"""
    _validate_alias(alias)
    # WinTUN 会随进程释放；仅兜底移除专用接口上的路由，不触碰物理网卡或全局 DNS。
    remaining = _powershell(
        f"$a=Get-NetAdapter -Name '{alias}' -ErrorAction SilentlyContinue; "
        "if ($a) { "
        "$routes=@(Get-NetRoute -InterfaceIndex $a.ifIndex -ErrorAction SilentlyContinue | "
        "Where-Object Protocol -eq 'NetMgmt'); "
        "foreach ($route in $routes) { $route | Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue }; "
        "if (Get-NetRoute -InterfaceIndex $a.ifIndex -ErrorAction SilentlyContinue | "
        "Where-Object Protocol -eq 'NetMgmt') { 'remaining' } }; exit 0"
    )
    if remaining == 'remaining':
        raise OSError('专用 TUN 网卡仍有残留路由，已保留恢复记录。')
