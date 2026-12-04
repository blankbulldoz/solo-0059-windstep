from .zones import Phase
from .zone_table import load_zones


def usage(conn, device):
    geometry = device.geometry
    zones = load_zones(conn, device)
    # 每个物理 grain 的当前逻辑引用数；复制共享后一个 grain 可被多个地址引用。
    location_refs = conn.execute('''SELECT zone, generation, slot, COUNT(*) AS refs
                                   FROM logical_map WHERE device=?
                                   GROUP BY zone, generation, slot''',
                                (device.id,)).fetchall()
    stats = {}
    total_references = 0
    total_shared_grains = 0
    for row in location_refs:
        key = (row['zone'], row['generation'])
        entry = stats.setdefault(key, {'refs': 0, 'occupied': 0, 'shared': 0})
        entry['refs'] += row['refs']
        entry['occupied'] += 1
        total_references += row['refs']
        if row['refs'] > 1:
            entry['shared'] += 1
            total_shared_grains += 1
    rows = []
    for zone in zones:
        stat = stats.get((zone.index, zone.generation), {'refs': 0, 'occupied': 0, 'shared': 0})
        occupied = stat['occupied']
        tail = zone.tail(geometry)
        rows.append({'zone': zone.index, 'phase': zone.phase, 'generation': zone.generation,
                     'pointer': zone.pointer, 'base': geometry.address(zone.index, 0),
                     # live/stale 按去重物理块统计：被至少一个地址引用的 grain 为有效实占。
                     'live': occupied, 'stale': zone.pointer - occupied,
                     # refs 是指向本区当前代物理块的逻辑地址总数（共享时大于 live）。
                     'refs': stat['refs'], 'shared': stat['shared'],
                     'tail': tail,
                     'stranded': geometry.capacity - zone.pointer - tail,
                     'gap': geometry.span - geometry.capacity})
    totals = {key: sum(row[key] for row in rows)
              for key in ('live', 'stale', 'tail', 'stranded', 'gap', 'refs', 'shared')}
    totals['references'] = total_references
    totals['grains'] = sum(row['pointer'] for row in rows)
    totals.update(open=sum(zone.phase == Phase.OPEN for zone in zones),
                  active=sum(zone.active for zone in zones))
    return {'device': device.describe(), 'totals': totals, 'zones': rows}
