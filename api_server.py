"""Small local HTTP API; all application reads and mutations run on the Qt thread."""
import hmac, json, socket, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from PySide6.QtCore import QObject, Signal

class ApiBridge(QObject):
    requested = Signal(object)
    def __init__(self, callback):
        super().__init__(); self.requested.connect(self.handle); self.callback=callback
    def handle(self, request):
        with request['lock']:
            if request.get('cancelled'): return
            try: request['result']=self.callback(request['action'])
            except Exception: request['result']=(500, {'code':'internal_error','message':'服务内部错误'})
            request['event'].set()
    def call(self, action):
        request={'action':action,'event':threading.Event(),'lock':threading.Lock()}
        self.requested.emit(request)
        if not request['event'].wait(5):
            with request['lock']:
                if not request['event'].is_set():
                    request['cancelled']=True
                    return 503, {'code':'busy','message':'界面暂忙，请稍后重试'}
        return request['result']

class LocalServer(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=False
    def server_bind(self):
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'): self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

class ApiServer:
    def __init__(self, bridge, reserved=(), start_port=10081, host="127.0.0.1", token=""):
        """启动 HTTP 后台线程，无返回值，绑定失败抛 OSError。

        bridge 为必填 Qt 请求桥。reserved 为需跳过的端口集合，默认空。
        start_port 为查找起点（默认 10081，范围 1～65535）。
        host 为监听 IP（默认回环），token 为可选 Bearer 字符串（空值禁用）。
        """
        self.bridge=bridge; self.server=None; self.host=host
        self.token = token
        owner=self
        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup(); self.connection.settimeout(5)
            def log_message(self,*args): pass
            def reply(self,status,payload):
                data=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode('utf-8')
                self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(data))); self.send_header('Cache-Control','no-store'); self.send_header('Connection','close')
                if status==429: self.send_header('Retry-After',str(payload.get('retry_after_seconds',30)))
                if status==401: self.send_header('WWW-Authenticate', 'Bearer')
                self.end_headers()
                try: self.wfile.write(data)
                except (OSError,TimeoutError): pass
            def do_GET(self):
                """无额外参数。写入首页或 JSON 响应，检测请求可能启动任务。返回 None，断开时可能抛 OSError。"""
                path=urlsplit(self.path).path
                token = owner.token
                if path in ('/api/nodes', '/api/check') and token:
                    scheme, _, supplied = self.headers.get('Authorization', '').partition(' ')
                    if scheme.lower() != 'bearer' or not hmac.compare_digest(
                            supplied.encode('utf-8'), token.encode('utf-8')):
                        self.reply(401, {'code':'unauthorized','message':'需要有效的 API Token'})
                        return
                if path=='/':
                    data=(Path(__file__).parent/'assets'/'api.html').read_bytes()
                    self.send_response(200)
                    self.send_header('Content-Type','text/html; charset=utf-8')
                    self.send_header('Content-Length',str(len(data)))
                    self.send_header('Cache-Control','no-store')
                    self.send_header('X-Frame-Options','DENY')
                    self.end_headers()
                    self.wfile.write(data)
                elif path=='/api/nodes': self.reply(*owner.bridge.call('nodes'))
                elif path=='/api/check':
                    # GET 会启动任务，拒绝浏览器跨站调用及预取，保留地址栏和普通程序调用。
                    site=self.headers.get('Sec-Fetch-Site')
                    origin=self.headers.get('Origin')
                    purpose=self.headers.get('Sec-Purpose','')+self.headers.get('Purpose','')
                    if site not in (None,'none','same-origin') or (origin and origin!='http://'+self.headers.get('Host','')) or 'prefetch' in purpose.lower():
                        self.reply(403,{'code':'forbidden','message':'拒绝跨站或预取检测请求'})
                        return
                    self.reply(*owner.bridge.call('check'))
                else: self.reply(404,{'code':'not_found','message':'接口不存在'})
            def do_POST(self):
                """无额外参数。写入 405 或 404，不启动检测，返回 None，断开时可能抛 OSError。"""
                if urlsplit(self.path).path=='/api/check':
                    self.reply(405,{'code':'method_not_allowed','message':'请使用 GET /api/check'})
                else: self.reply(404,{'code':'not_found','message':'接口不存在'})
        for port in range(start_port,65536):
            if port in reserved: continue
            try: self.server=LocalServer((host,port),Handler); break
            except OSError as e:
                if e.errno not in (98,10048,13,10013) and getattr(e,'winerror',None) not in (10048,10013): raise
        if self.server is None: raise OSError('没有可用的 API 端口')
        self.port=self.server.server_address[1]
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':.1},daemon=True); self.thread.start()
    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=2)
