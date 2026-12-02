from .errors import Rejected


def integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Rejected('argument', f'{name}须为 {low} 到 {high} 的整数', 400)
    return value


def parameters(raw, required, optional=()):
    required = set(required)
    if not isinstance(raw, dict) or required - raw.keys() or raw.keys() - required - set(optional):
        raise Rejected('argument', '请求字段缺失或含未知字段', 400)
    return raw


def label(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 32 or not value.isprintable():
        raise Rejected('argument', '名称须为 1 到 32 个可见字符', 400)
    return value.strip()
