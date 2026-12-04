from http.server import BaseHTTPRequestHandler
import json
import sqlite3
from .assets import static_resource
from .commands import apply, create
from .devices import list_devices
from .errors import Rejected
from .inspection_api import handle_get as inspection_get
from .inspection_api import handle_post as inspection_post
from .observations import observe
from .protocol import PREFIX, read_json, route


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
            device, segments, args = route(self.path)
            db = self.server.database
            retention = getattr(self.server, 'retention', None)
            if writing:
                if args:
                    raise Rejected('query', '写入须在 JSON 请求体提供字段', 400)
                payload = read_json(self)
                if device is None:
                    status, result = (201, create(db, payload))
                elif segments and segments[0] == 'inspections':
                    status, result = inspection_post(db, device, segments[1:], payload, retention)
                else:
                    status, result = apply(db, device, segments[0], payload)
            elif device is None:
                with db.session() as conn:
                    status, result = 200, {'devices': list_devices(conn)}
            elif segments and segments[0] == 'inspections':
                status, result = inspection_get(db, device, segments[1:], args, retention)
            else:
                status, result = 200, observe(db, device, segments[0], args)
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
        except Exception as failure:  # noqa: BLE001 - 回环服务需始终给出 JSON 回执
            self.log_error('API 处理失败: %r', failure)
            self._json(500, {'code': 'internal', 'message': '服务内部错误'})

    def do_GET(self):
        self._handle_api(False)

    def do_POST(self):
        self._handle_api(True)
