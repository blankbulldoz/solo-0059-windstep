from hashlib import sha256
import json
from .allocator import Allocator
from .errors import Rejected
from .inputs import parameters
from .locations import Location
from .maintenance import reset_media, select_zone
from .mapping import distinct_live_grains, insert_grain, repoint_grain
from .zone_table import load_zones, save_zones


def _plan(conn, device, source):
    geometry = device.geometry
    if source.phase == 'empty':
        raise Rejected('zone_phase', '空区没有可整理的数据')
    grains = distinct_live_grains(conn, device, source)
    reference_count = sum(grain['ref_count'] for grain in grains)
    allocator = Allocator(geometry, load_zones(conn, device), excluded=[source.index])
    plan = {'revision': device.revision, 'zone': source.index, 'generation': source.generation,
            'live': len(grains), 'references': reference_count,
            'stale': source.pointer - len(grains)}
    try:
        locations = allocator.reserve(len(grains))
    except Rejected as blocked:
        return {**plan, 'eligible': False, 'blocked': blocked.describe()}, grains, [], allocator
    plan.update(eligible=True, net_tail=geometry.capacity - source.tail(geometry) - len(grains),
                moves=[{'from_slot': grain['slot'],
                        'from_physical': geometry.address(source.index, grain['slot']),
                        'to': dst.describe(geometry),
                        'logicals': grain['logicals'], 'references': grain['ref_count']}
                       for grain, dst in zip(grains, locations, strict=True)])
    material = json.dumps([device.id, plan], sort_keys=True, separators=(',', ':')).encode()
    plan['token'] = sha256(material).hexdigest()
    return plan, grains, locations, allocator


def preview(conn, device, raw):
    parameters(raw, ('zone',))
    return _plan(conn, device, select_zone(conn, device, raw))[0]


def clean(conn, device, raw):
    parameters(raw, ('zone', 'token'))
    source = select_zone(conn, device, raw)
    plan, grains, locations, allocator = _plan(conn, device, source)
    if not plan['eligible'] or raw['token'] != plan['token']:
        raise Rejected('stale_plan', '整理计划已变化，请重新预览')
    physical_written = 0
    references_moved = 0
    moves_receipt = []
    for grain, location in zip(grains, locations, strict=True):
        old = Location(source.index, source.generation, grain['slot'])
        # 每个被多个地址引用的物理块只写一次，随后把全部逻辑引用改到新落点。
        insert_grain(conn, device, grain['logicals'][0], location, grain['bytes'])
        moved_refs = repoint_grain(conn, device, old, location)
        physical_written += 1
        references_moved += moved_refs
        moves_receipt.append({'from_slot': grain['slot'], 'to': location.describe(device.geometry),
                               'logicals': grain['logicals'], 'references': moved_refs})
    save_zones(conn, device, allocator.zones)
    reset_media(conn, device, source)
    return {'zone': source.index, 'generation': source.generation,
            'moved': physical_written, 'physical_written': physical_written,
            'references': references_moved, 'moves': moves_receipt,
            'net_tail': plan['net_tail']}, True
