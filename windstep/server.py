import argparse
from http.server import ThreadingHTTPServer
from pathlib import Path
import sqlite3
from .database import Database
from .http_surface import Handler
from .retention import RetentionPolicy


def make_server(path, port, retention=None):
    database = Database(path)
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.database = database
    server.retention = retention or RetentionPolicy()
    return server


def main():
    parser = argparse.ArgumentParser(description='启动风阶分区块存储服务')
    parser.add_argument('--port', default=8936, type=int, help='回环监听端口')
    parser.add_argument('--state', default=Path('.windstep/windstep-media.sqlite3'), type=Path,
                        help='模拟介质文件路径')
    parser.add_argument('--inspection-max-pages', default=240, type=int,
                        help='每个设备保留的巡检页快照上限，超出按最旧未置顶页回收')
    parser.add_argument('--inspection-ttl', default=7 * 24 * 3600, type=int,
                        help='巡检有效期秒数，到期巡检及其页快照回收')
    args = parser.parse_args()
    if sqlite3.sqlite_version_info < (3, 35, 0):
        parser.error('需要 SQLite 3.35 或以上')
    if not 0 <= args.port <= 65535:
        parser.error('端口超出范围')
    try:
        retention = RetentionPolicy.parse(args.inspection_max_pages, args.inspection_ttl)
    except ValueError as exc:
        parser.error(str(exc))
    with make_server(args.state, args.port, retention) as server:
        print(f'风阶已启动 · http://127.0.0.1:{server.server_port}/', flush=True)
        print(f'巡检保留：每设备最多 {retention.max_pages} 页 · 有效期 {retention.ttl_seconds} 秒',
              flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
