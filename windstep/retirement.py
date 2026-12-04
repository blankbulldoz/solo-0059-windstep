from .allocator import Allocator
from .errors import Rejected
from .inputs import integer, parameters
from .maintenance import reset_media
from .mapping import live_grains, place
from .zone_table import load_zones, save_zones
from .zones import Phase


def _job(conn, device, index):
    row = conn.execute('SELECT generation, cursor FROM retirements WHERE device=? AND zone=?',
                       (device.id, index)).fetchone()
    return None if row is None else dict(row)


def jobs(conn, device):
    return {row['zone']: dict(row) for row in
            conn.execute('SELECT zone, generation, cursor FROM retirements WHERE device=? ORDER BY zone',
                         (device.id,))}


def copies(conn, device, index):
    return list(conn.execute('''SELECT logical, dst_zone, dst_generation, dst_slot FROM retirement_copies
                                WHERE device=? AND zone=? ORDER BY logical''', (device.id, index)))


def state(conn, device, index, zone=None):
    if zone is None:
        zone = load_zones(conn, device)[index]
    job = _job(conn, device, index)
    active = zone.retiring and job is not None and job['generation'] == zone.generation
    live = live_grains(conn, device, zone)
    cursor = job['cursor'] if active else 0
    copy_rows = copies(conn, device, index) if active else []
    direct = conn.execute('''SELECT count(*) AS n FROM logical_map m
                             JOIN grains g USING(device, zone, generation, slot)
                             WHERE m.device=? AND zone=? AND generation=? AND slot<?''',
                          (device.id, index, zone.generation, cursor)).fetchone()['n']
    current = {row['logical']: (row['zone'], row['generation'], row['slot'])
               for row in conn.execute('SELECT logical, zone, generation, slot FROM logical_map WHERE device=?',
                                       (device.id,))}
    live_copies = sum(current.get(row['logical']) == (row['dst_zone'], row['dst_generation'], row['dst_slot'])
                      for row in copy_rows)
    remaining = sum(row['slot'] >= cursor for row in live) if active else len(live)
    return {'zone': index, 'generation': zone.generation, 'phase': zone.phase, 'retiring': zone.retiring,
            'pointer': zone.pointer, 'cursor': cursor, 'copied': len(copy_rows), 'live': len(live),
            'remaining': remaining, 'stale': cursor - direct,
            'live_copies': live_copies, 'stale_copies': len(copy_rows) - live_copies,
            'safe_to_reset': len(live) == 0 and (not active or cursor >= zone.pointer)}


def states(conn, device):
    zones = load_zones(conn, device)
    book = jobs(conn, device)
    return [state(conn, device, zone.index, zone) for zone in zones if zone.retiring]


def _current(conn, device, zone, row):
    found = conn.execute('''SELECT m.zone, m.generation, m.slot, g.bytes FROM logical_map m
                            JOIN grains g USING(device, zone, generation, slot)
                            WHERE m.device=? AND m.logical=?''', (device.id, row['identity'])).fetchone()
    return (found is not None and found['zone'] == zone.index and found['generation'] == zone.generation
            and found['slot'] == row['slot'] and found['bytes'] == row['bytes'])


def advance(conn, device, raw):
    parameters(raw, ('zone', 'budget'))
    geometry = device.geometry
    index = integer(raw['zone'], '区号', 0, geometry.zones - 1)
    budget = integer(raw['budget'], '本次块数预算', 1, geometry.capacity)
    zones = load_zones(conn, device)
    source = zones[index]
    job = _job(conn, device, index)
    resumed = source.retiring and job is not None and job['generation'] == source.generation
    changed = False
    if resumed:
        cursor = job['cursor']
    else:
        if source.phase == Phase.EMPTY:
            raise Rejected('zone_phase', '空区没有可退役的写入')
        source.retiring = True
        if source.phase == Phase.OPEN:
            source.close()
        zones[index] = source
        save_zones(conn, device, zones)
        conn.execute('''INSERT INTO retirements(device, zone, generation, cursor) VALUES (?, ?, ?, 0)
                        ON CONFLICT(device, zone) DO UPDATE SET generation=excluded.generation, cursor=0''',
                     (device.id, index, source.generation))
        conn.execute('DELETE FROM retirement_copies WHERE device=? AND zone=?', (device.id, index))
        cursor = 0
        changed = True
    started = cursor
    live = live_grains(conn, device, source)
    candidates = [row for row in live if row['slot'] >= cursor]
    if not candidates and cursor < source.pointer:
        cursor = source.pointer
    allocator = Allocator(geometry, zones, excluded={zone.index for zone in zones
                                                           if zone.retiring or zone.index == index})
    allocator.zones[index] = source
    opened = {zone.index for zone in allocator.zones if zone.phase == Phase.OPEN}
    touched = set()
    moved = 0
    stopped = None
    for row in candidates:
        if moved >= budget:
            break
        if not _current(conn, device, source, row):
            cursor = row['slot'] + 1
            continue
        try:
            location = allocator.reserve(1)[0]
        except Rejected as blocked:
            stopped = blocked.code
            break
        place(conn, device, row['identity'], location, row['bytes'])
        conn.execute('''INSERT INTO retirement_copies
                        (device, zone, logical, dst_zone, dst_generation, dst_slot)
                        VALUES (?, ?, ?, ?, ?, ?)''',
                     (device.id, index, row['identity'], location.zone, location.generation, location.slot))
        moved += 1
        touched.add(location.zone)
        cursor = row['slot'] + 1
    for zone in allocator.zones:
        if zone.index in touched and zone.index not in opened and zone.phase == Phase.OPEN:
            zone.close()
    completed = cursor >= source.pointer and not stopped and not live_grains(conn, device, source)
    allocator.zones[index].retiring = True
    save_zones(conn, device, allocator.zones)
    conn.execute('UPDATE retirements SET cursor=? WHERE device=? AND zone=?', (cursor, device.id, index))
    changed = changed or moved > 0 or cursor > started or bool(touched)
    result = state(conn, device, index, allocator.zones[index])
    if completed:
        reset_media(conn, device, allocator.zones[index])
        changed = True
        result.update(generation=allocator.zones[index].generation, phase=allocator.zones[index].phase,
                      retiring=False, remaining=0, safe_to_reset=True)
    result.update(budget=budget, moved=moved, stopped=stopped, resumed=resumed, completed=completed)
    return result, changed


def release(conn, device, raw):
    parameters(raw, ('zone',))
    index = integer(raw['zone'], '区号', 0, device.geometry.zones - 1)
    zone = load_zones(conn, device)[index]
    job = _job(conn, device, index)
    if not zone.retiring or job is None or job['generation'] != zone.generation:
        raise Rejected('not_retiring', '区未在退役')
    zone.retiring = False
    conn.execute('DELETE FROM retirements WHERE device=? AND zone=?', (device.id, index))
    conn.execute('DELETE FROM retirement_copies WHERE device=? AND zone=?', (device.id, index))
    save_zones(conn, device, [zone])
    return {'zone': index, 'generation': zone.generation}, True
