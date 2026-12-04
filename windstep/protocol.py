import json
import re
from urllib.parse import parse_qsl, urlsplit
from .errors import Rejected


PREFIX = '/api/windstep'
DEVICE_ID = re.compile(r'[0-9a-f]{32}\Z')
DECIMAL = re.compile(r'[0-9]{1,19}\Z')
TAKEOVER_MARK = '@takeover'
TAKEOVER_ACTIONS = frozenset(('begin', 'header', 'block', 'reference', 'finish', 'abort'))


def route(target):
    try:
        url = urlsplit(target)
    except ValueError as exc:
        raise Rejected('path', '请求路径无效', 400) from exc
    if url.scheme or url.netloc or url.fragment:
        raise Rejected('path', '请求路径无效', 400)
    if url.path == PREFIX + '/devices':
        if url.query:
            raise Rejected('query', '此入口不接受查询字段', 400)
        return None, None, {}
    if url.path.startswith(PREFIX + '/takeover/'):
        if url.query:
            raise Rejected('query', '此入口不接受查询字段', 400)
        action = url.path[len(PREFIX + '/takeover/'):]
        if action not in TAKEOVER_ACTIONS:
            raise Rejected('route', '接管入口不存在', 404)
        return TAKEOVER_MARK, action, {}
    if not url.path.startswith(PREFIX + '/devices/'):
        raise Rejected('route', '路径不存在', 404)
    parts = url.path[len(PREFIX + '/devices/'):].split('/')
    if len(parts) != 2 or not DEVICE_ID.fullmatch(parts[0]):
        raise Rejected('route', '路径不存在', 404)
    return *parts, query_args(url.query)


def query_args(query):
    args = {}
    try:
        for key, value in parse_qsl(query, strict_parsing=True, max_num_fields=4):
            if key in args or not DECIMAL.fullmatch(value):
                raise ValueError
            args[key] = int(value)
    except ValueError as exc:
        raise Rejected('query', '查询字段须为不重复的非负整数', 400) from exc
    return args


def read_json(handler):
    if handler.headers.get_content_type() != 'application/json':
        raise Rejected('body_type', '请求体须提供 JSON', 415)
    headers = handler.headers.get_all('Content-Length', [])
    if len(headers) != 1 or not DECIMAL.fullmatch(headers[0]) or handler.headers.get('Transfer-Encoding'):
        raise Rejected('body_length', '请求须提供有效的内容长度', 400)
    size = int(headers[0])
    if not 0 < size <= 32_768:
        raise Rejected('body_length', '请求体大小超限或为空', 413)
    try:
        return json.loads(handler.rfile.read(size).decode('utf-8'))
    except (RecursionError, ValueError) as exc:
        raise Rejected('json', '无法解析 JSON 请求体', 400) from exc
