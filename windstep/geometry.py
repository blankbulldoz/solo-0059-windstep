from dataclasses import asdict, dataclass, fields
from .errors import Rejected
from .inputs import integer, parameters


@dataclass(frozen=True)
class Geometry:
    zones: int
    span: int
    capacity: int
    block_bytes: int
    logical_blocks: int
    open_limit: int
    active_limit: int

    @classmethod
    def parse(cls, raw):
        parameters(raw, (field.name for field in fields(cls)))
        zones = integer(raw['zones'], '区数', 2, 24)
        span = integer(raw['span'], '每区跨度', 2, 256)
        capacity = integer(raw['capacity'], '每区容量', 1, span)
        active = integer(raw['active_limit'], '活跃额度', 1, zones)
        return cls(zones, span, capacity,
                   integer(raw['block_bytes'], '块字节数', 4, 256),
                   integer(raw['logical_blocks'], '逻辑区长', 1, 65536),
                   integer(raw['open_limit'], '开放额度', 1, active), active)

    def describe(self):
        return asdict(self)

    def address(self, zone, slot):
        return zone * self.span + slot

    def range(self, start, count, maximum=256):
        integer(start, '起始逻辑块', 0, self.logical_blocks - 1)
        integer(count, '逻辑块数', 1, maximum)
        if start + count > self.logical_blocks:
            raise Rejected('range', '逻辑范围超过设备上限', 400)
        return range(start, start + count)
