import json
import re
from urllib.parse import parse_qsl, urlsplit
from .errors import Rejected


PREFIX = '/api/windstep'
DEVICE_ID = re.compile(r'[0-9a-f]{32}\Z')
DECIMAL = re.compile(r'[0-9]{1,19}\Z')
INSPECTION_INT_QUERY = {'index': (0, 100000), 'limit': (1, 200)}
INSPECTION_TEXT_QUERY = {'viewer', 'status'}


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
        return None, (), {}
    if not url.path.startswith(PREFIX + '/devices/'):
        raise Rejected('route', '路径不存在', 404)
    parts = url.path[len(PREFIX + '/devices/'):].split('/')
    if not parts or not DEVICE_ID.fullmatch(parts[0]):
        raise Rejected('route', '路径不存在', 404)
    device_id = parts[0]
    segments = tuple(parts[1:])
    if segments and segments[0] == 'inspections':
        return device_id, segments, inspection_query_args(url.query)
    if len(segments) != 1:
        raise Rejected('route', '路径不存在', 404)
    return device_id, segments, query_args(url.query)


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


def inspection_query_args(query):
    args = {}
    try:
        pairs = parse_qsl(query, strict_parsing=True, max_num_fields=8)
    except ValueError as exc:
        raise Rejected('query', '巡检查询字段无效', 400) from exc
    for key, value in pairs:
        if key in args:
            raise Rejected('query', '查询字段不得重复', 400)
        if key in INSPECTION_INT_QUERY:
            low, high = INSPECTION_INT_QUERY[key]
            if not DECIMAL.fullmatch(value):
                raise ValueError
            number = int(value)
            if not low <= number <= high:
                raise ValueError
            args[key] = number
        elif key in INSPECTION_TEXT_QUERY:
            if not value or len(value) > 64 or any(ord(ch) < 32 for ch in value):
                raise Rejected('query', f'{key} 过滤值无效', 400)
            args[key] = value
        else:
            raise Rejected('query', f'未知查询字段：{key}', 400)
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
