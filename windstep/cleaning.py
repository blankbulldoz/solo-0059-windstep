from hashlib import sha256
import json
from .allocator import Allocator
from .errors import Rejected
from .inputs import parameters
from .maintenance import reset_media, select_zone
from .mapping import live_grains, place
from .zone_table import load_zones, save_zones
from .zones import Phase


def _plan(conn, device, source):
    geometry = device.geometry
    if source.phase == Phase.EMPTY:
        raise Rejected('zone_phase', '空区没有可整理的数据')
    live = live_grains(conn, device, source)
    allocator = Allocator(geometry, load_zones(conn, device), excluded=[source.index])
    plan = {'revision': device.revision, 'zone': source.index, 'generation': source.generation,
            'live': len(live), 'stale': source.pointer - len(live)}
    try:
        locations = allocator.reserve(len(live))
    except Rejected as blocked:
        return {**plan, 'eligible': False, 'blocked': blocked.describe()}, live, [], allocator
    plan.update(eligible=True, net_tail=geometry.capacity - source.tail(geometry) - len(live),
                moves=[{'logical': row['identity'], 'from_slot': row['slot'], 'to': dst.describe(geometry)}
                       for row, dst in zip(live, locations, strict=True)])
    material = json.dumps([device.id, plan], sort_keys=True, separators=(',', ':')).encode()
    plan['token'] = sha256(material).hexdigest()
    return plan, live, locations, allocator


def preview(conn, device, raw):
    parameters(raw, ('zone',))
    return _plan(conn, device, select_zone(conn, device, raw))[0]


def clean(conn, device, raw):
    parameters(raw, ('zone', 'token'))
    source = select_zone(conn, device, raw)
    if source.retiring:
        raise Rejected('retiring', '区正在退役，请用块数预算推进退役')
    plan, live, locations, allocator = _plan(conn, device, source)
    if not plan['eligible'] or raw['token'] != plan['token']:
        raise Rejected('stale_plan', '整理计划已变化，请重新预览')
    for row, location in zip(live, locations, strict=True):
        place(conn, device, row['identity'], location, row['bytes'])
    save_zones(conn, device, allocator.zones)
    reset_media(conn, device, source)
    return {'zone': source.index, 'generation': source.generation, 'moved': len(live),
            'net_tail': plan['net_tail']}, True
