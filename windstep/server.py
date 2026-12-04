import argparse
from http.server import ThreadingHTTPServer
from pathlib import Path
import sqlite3
from .database import Database
from .http_surface import Handler
from .takeover import TakeoverRegistry


def make_server(path, port):
    database = Database(path)
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.database = database
    server.takeovers = TakeoverRegistry()
    return server


def main():
    parser = argparse.ArgumentParser(description='启动风阶分区块存储服务')
    parser.add_argument('--port', default=8936, type=int, help='回环监听端口')
    parser.add_argument('--state', default=Path('.windstep/windstep-media.sqlite3'), type=Path,
                        help='模拟介质文件路径')
    args = parser.parse_args()
    if sqlite3.sqlite_version_info < (3, 35, 0):
        parser.error('需要 SQLite 3.35 或以上')
    if not 0 <= args.port <= 65535:
        parser.error('端口超出范围')
    with make_server(args.state, args.port) as server:
        print(f'风阶已启动 · http://127.0.0.1:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
