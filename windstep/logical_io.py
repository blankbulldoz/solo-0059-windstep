from .allocator import Allocator
from .errors import Rejected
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
    zones = load_zones(conn, device)
    if pinned is not None and zones[pinned].retiring:
        raise Rejected('retiring', '区正在退役，不再接受普通写入')
    allocator = Allocator(geometry, zones, pinned=pinned,
                          excluded={zone.index for zone in zones if zone.retiring})
    locations = allocator.reserve(len(blocks))
    for index, location, block in zip(logical, locations, blocks, strict=True):
        place(conn, device, index, location, block)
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
    parameters(raw, ('start', 'count'))
    logical = device.geometry.range(raw['start'], raw['count'])
    released = sorted(trim_range(conn, device, logical))
    return {'released': released}, bool(released)
