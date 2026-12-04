from .allocator import Allocator
from .identity import note_releases, note_write
from .inputs import integer, parameters
from .locations import Location
from .mapping import locate_range, place, trim_range
from .transfer import decode_blocks
from .zone_table import load_zones, save_zones


def append(conn, device, raw):
    parameters(raw, ('start', 'hex'), ('zone',))
    geometry = device.geometry
    blocks = decode_blocks(raw['hex'], geometry)
    logical = geometry.range(raw['start'], len(blocks), 48)
    pinned = integer(raw['zone'], '目标区', 0, geometry.zones - 1) if 'zone' in raw else None
    allocator = Allocator(geometry, load_zones(conn, device), pinned=pinned)
    locations = allocator.reserve(len(blocks))
    for index, location, block in zip(logical, locations, blocks, strict=True):
        place(conn, device, index, location, block)
        # 客户写入（含同字节覆写）推进读时身份；整理搬运走 cleaning.place，不经过这里。
        note_write(conn, device, index, block)
    save_zones(conn, device, allocator.zones)
    return {'blocks': [{'logical': index, **location.describe(geometry)}
                       for index, location in zip(logical, locations, strict=True)]}, True


def fetch(conn, device, start, count):
    logical = device.geometry.range(start, count)
    blocks = locate_range(conn, device, logical)
    entries = []
    for index in logical:
        row = blocks.get(index)
        if row is None:
            entries.append({'logical': index, 'hex': None, 'location': None})
        else:
            location = Location(row['zone'], row['generation'], row['slot'])
            entries.append({'logical': index, 'hex': row['bytes'].hex(), 'location': location.describe(device.geometry)})
    return {'revision': device.revision, 'blocks': entries}


def trim(conn, device, raw):
    # 老调用方的普通释放只带 start/count，契约不变。
    # 在现有释放入口上也可用读时凭据发起条件释放（范围由凭据绑定）。
    if 'credential' in raw or 'token' in raw:
        from .handover import conditional_release
        return conditional_release(conn, device, raw)
    parameters(raw, ('start', 'count'))
    logical = device.geometry.range(raw['start'], raw['count'])
    released = sorted(trim_range(conn, device, logical))
    # 只有真正解除映射的地址才算一次客户释放；对已是空洞的 trim 是空操作。
    note_releases(conn, device, released)
    return {'released': released}, bool(released)
