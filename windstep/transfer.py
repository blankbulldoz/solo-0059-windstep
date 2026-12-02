import re
from .errors import Rejected


HEX = re.compile(r'[a-fA-F0-9]+\Z')


def decode_blocks(encoded, geometry):
    unit = 2 * geometry.block_bytes
    if not isinstance(encoded, str) or not HEX.fullmatch(encoded) or len(encoded) % unit or len(encoded) > 48 * unit:
        raise Rejected('payload', f'数据须为 1–48 个完整块，每块 {unit} 位十六进制', 400)
    return [bytes.fromhex(encoded[pos:pos + unit]) for pos in range(0, len(encoded), unit)]
