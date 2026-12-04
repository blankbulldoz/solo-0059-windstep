from .retirement import state
from .zones import Phase
from .zone_table import load_zones


def usage(conn, device):
    geometry = device.geometry
    zones = load_zones(conn, device)
    live = dict(conn.execute('SELECT zone, count(*) FROM logical_map WHERE device=? GROUP BY zone', (device.id,)))
    rows = []
    for zone in zones:
        valid = live.get(zone.index, 0)
        tail = zone.tail(geometry)
        retirement = state(conn, device, zone.index, zone)
        rows.append({'zone': zone.index, 'phase': zone.phase, 'generation': zone.generation,
                     'pointer': zone.pointer, 'base': geometry.address(zone.index, 0),
                     'retiring': zone.retiring, 'retirement': retirement if zone.retiring else None,
                     'live': valid, 'stale': zone.pointer - valid, 'tail': tail,
                     'stranded': geometry.capacity - zone.pointer - tail, 'gap': geometry.span - geometry.capacity})
    totals = {key: sum(row[key] for row in rows) for key in ('live', 'stale', 'tail', 'stranded', 'gap')}
    totals.update(open=sum(zone.phase == Phase.OPEN for zone in zones), active=sum(zone.active for zone in zones))
    return {'device': device.describe(), 'totals': totals, 'zones': rows}
