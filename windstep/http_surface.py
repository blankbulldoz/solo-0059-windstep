from http.server import BaseHTTPRequestHandler
import json
import sqlite3
from .assets import static_resource
from .commands import apply, create
from .devices import list_devices
from .errors import Rejected
from .observations import observe
from .protocol import PREFIX, TAKEOVER_MARK, read_json, route


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def _send(self, status, mime, content):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)

    def _json(self, status, result):
        self._send(status, 'application/json; charset=utf-8', json.dumps(result, ensure_ascii=False).encode())

    def _handle_api(self, writing):
        try:
            port = self.server.server_port
            if self.headers.get('Host') not in {f'127.0.0.1:{port}', f'localhost:{port}'}:
                raise Rejected('local_host', '仅接受本机回环主机名', 400)
            if any(ord(character) < 32 for character in self.path):
                raise Rejected('path', '请求路径无效', 400)
            if not writing and not self.path.startswith(PREFIX + '/'):
                mime, content = static_resource(self.path)
                self._send(200, mime, content)
                return
            device, action, args = route(self.path)
            db = self.server.database
            if writing:
                if args:
                    raise Rejected('query', '写入须在 JSON 请求体提供字段', 400)
                payload = read_json(self)
                if device == TAKEOVER_MARK:
                    registry = self.server.takeovers
                    if action == 'begin':
                        status, result = 201, registry.begin(payload)
                    elif action == 'finish':
                        status, result = 201, registry.finish(db, payload)
                    elif action == 'abort':
                        status, result = 200, registry.abort(payload)
                    elif action == 'header':
                        status, result = 200, registry.header(payload)
                    elif action == 'block':
                        status, result = 200, registry.block(payload)
                    else:
                        status, result = 200, registry.reference(payload)
                elif device:
                    status, result = apply(db, device, action, payload)
                else:
                    status, result = 201, create(db, payload)
            elif device:
                if device == TAKEOVER_MARK:
                    raise Rejected('route', '接管入口仅接受 POST', 405)
                status, result = 200, observe(db, device, action, args)
            else:
                with db.session() as conn:
                    status, result = 200, {'devices': list_devices(conn)}
            self._json(status, result)
        except ValueError:
            self._json(400, {'code': 'path', 'message': '请求路径无效'})
        except Rejected as failure:
            self._json(failure.status, failure.describe())
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except sqlite3.OperationalError as failure:
            if failure.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                self._json(503, {'code': 'busy', 'message': '介质暂忙，请重试'})
            else:
                self.log_error('SQLite: %s', failure)
                self._json(500, {'code': 'media_io', 'message': '无法访问介质文件'})

    def do_GET(self):
        self._handle_api(False)

    def do_POST(self):
        self._handle_api(True)
