"""桌面代理规则编译和在线节点 TCP 随机入口。"""
import ipaddress
import random
import re
import select
import socket
import socketserver
import threading


def desktop_rules(entries, target):
    """将必填规则字典列表和出站名称编译为 Mihomo 规则。

    类型支持 domain（后缀）、network（CIDR）、app（进程名）。返回字符串列表，
    输入错误抛 ValueError，无网络和磁盘副作用。
    """
    actions = {'proxy': target, 'direct': 'DIRECT', 'reject': 'REJECT'}
    result = []
    for row, entry in enumerate(entries, 1):
        value = entry['value'].strip()
        kind = entry['kind']
        try:
            if kind == 'domain':
                value = value.rstrip('.').encode('idna').decode('ascii').lower()
                if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', value):
                    raise ValueError
                field = 'DOMAIN-SUFFIX'
            elif kind == 'network':
                network = ipaddress.ip_network(value, strict=False)
                field, value = ('IP-CIDR6' if network.version == 6 else 'IP-CIDR'), str(network)
            elif kind == 'app' and re.fullmatch(r'[^,\x00-\x1f/\\()]+\.exe', value, re.IGNORECASE):
                field = 'PROCESS-NAME'
            else:
                raise ValueError
            result.append(f"{field},{value},{actions[entry['action']]}")
        except (KeyError, ValueError, UnicodeError):
            raise ValueError(f'规则第 {row} 行无效，请检查匹配内容和动作。') from None
    return result + [f'MATCH,{target}']


def desktop_port_for(first, reserved, available, *, previous=None):
    """从 first（1024～65535）起选本地端口，优先复用可选 previous。

    reserved 为禁止使用的端口集合，available 为必填检查函数。
    返回整数端口，范围无空位时抛 ValueError，无写入。
    """
    if previous is not None and previous >= first and previous not in reserved and available(previous):
        return previous
    for port in range(first, 65536):
        if port not in reserved and available(port):
            return port
    raise ValueError('没有可用的系统代理端口。')


class RandomProxy:
    """仅在回环监听，把每条新 TCP 连接随机转给一个在线固定端口。"""

    def __init__(self, port):
        """port 为必填本地端口（1～65535）。开始监听，冲突抛 OSError。"""
        self.port = port
        self.targets = ()
        self._closed = threading.Event()
        self._slots = threading.BoundedSemaphore(64)
        owner = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                targets = owner.targets
                if targets and owner._slots.acquire(blocking=False):
                    try:
                        with socket.create_connection(random.choice(targets), timeout=3) as upstream:
                            owner._forward(self.request, upstream)
                    except OSError:
                        pass  # 不重放请求，避免写操作重复发生。
                    finally:
                        owner._slots.release()

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            def server_bind(self):
                if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                    self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                super().server_bind()

        self._server = Server(('127.0.0.1', port), Handler)
        self._server_thread = threading.Thread(
            target=self._server.serve_forever, kwargs={'poll_interval': .1}, daemon=True)
        self._server_thread.start()

    def _forward(self, client, upstream):
        sources = {client: upstream, upstream: client}
        client.settimeout(3)
        while sources and not self._closed.is_set():
            readable, _, _ = select.select(list(sources), [], [], .25)
            for sender in readable:
                receiver = sources[sender]
                data = sender.recv(65536)
                if data:
                    receiver.sendall(data)
                else:
                    sources.pop(sender)
                    receiver.shutdown(socket.SHUT_WR)

    def close(self):
        """停止监听和转发，无参数，无返回值。"""
        self._closed.set()
        self._server.shutdown()
        self._server.server_close()
        self._server_thread.join()
