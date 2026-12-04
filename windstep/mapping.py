def insert_grain(conn, device, logical, location, data):
    key = (device.id, location.zone, location.generation, location.slot)
    conn.execute('INSERT INTO grains VALUES (?, ?, ?, ?, ?, ?)', (*key, logical, data))


def point_to(conn, device, logical, location):
    """让一个逻辑地址指向既有物理块；复制共享时不新写 grain。"""
    conn.execute('''INSERT INTO logical_map VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(device, logical) DO UPDATE SET
                    zone=excluded.zone, generation=excluded.generation, slot=excluded.slot''',
                 (device.id, logical, location.zone, location.generation, location.slot))


def place(conn, device, logical, location, data):
    insert_grain(conn, device, logical, location, data)
    point_to(conn, device, logical, location)


def locate_range(conn, device, logical):
    rows = conn.execute('''SELECT logical, zone, generation, slot, bytes FROM logical_map
                          JOIN grains USING(device, zone, generation, slot)
                          WHERE device=? AND logical>=? AND logical<? ORDER BY logical''',
                        (device.id, logical.start, logical.stop))
    return {row['logical']: row for row in rows}


def current_location(conn, device, logical):
    row = conn.execute('''SELECT zone, generation, slot FROM logical_map
                          WHERE device=? AND logical=?''',
                       (device.id, logical)).fetchone()
    if row is None:
        return None
    return row['zone'], row['generation'], row['slot']


def trim_range(conn, device, logical):
    return [row[0] for row in conn.execute('''DELETE FROM logical_map
                WHERE device=? AND logical>=? AND logical<? RETURNING logical''',
                (device.id, logical.start, logical.stop))]


def delete_logicals(conn, device, logicals):
    logicals = list(logicals)
    if not logicals:
        return []
    placeholders = ','.join('?' for _ in logicals)
    rows = conn.execute(f'''DELETE FROM logical_map
                            WHERE device=? AND logical IN ({placeholders}) RETURNING logical''',
                        (device.id, *logicals))
    return [row[0] for row in rows]


def live_grains(conn, device, zone):
    return list(conn.execute('''SELECT logical, slot, bytes FROM logical_map
                JOIN grains USING(device, zone, generation, slot)
                WHERE device=? AND zone=? AND generation=? ORDER BY slot''',
                (device.id, zone.index, zone.generation)))


def distinct_live_grains(conn, device, zone):
    """源区当前代中仍被引用的物理块，每个 grain 一行，并汇总全部逻辑引用地址。"""
    rows = conn.execute('''
        SELECT g.slot AS slot, g.bytes AS bytes, g.first_logical AS first_logical,
               COUNT(m.logical) AS ref_count, GROUP_CONCAT(m.logical) AS logical_csv
        FROM grains g
        JOIN logical_map m
          ON m.device = g.device AND m.zone = g.zone
         AND m.generation = g.generation AND m.slot = g.slot
        WHERE g.device = ? AND g.zone = ? AND g.generation = ?
        GROUP BY g.device, g.zone, g.generation, g.slot
        ORDER BY g.slot''', (device.id, zone.index, zone.generation)).fetchall()
    grains = []
    for row in rows:
        logicals = sorted(int(value) for value in row['logical_csv'].split(',')) if row['logical_csv'] else []
        grains.append({'slot': row['slot'], 'bytes': row['bytes'],
                       'first_logical': row['first_logical'],
                       'logicals': logicals, 'ref_count': row['ref_count']})
    return grains


def repoint_grain(conn, device, old, new):
    """把所有仍指向旧物理块的逻辑引用一次性改到新物理块，返回改指的引用数。"""
    cursor = conn.execute('''UPDATE logical_map SET zone=?, generation=?, slot=?
                             WHERE device=? AND zone=? AND generation=? AND slot=?''',
                          (new.zone, new.generation, new.slot,
                           device.id, old.zone, old.generation, old.slot))
    return cursor.rowcount


def references_by_slot(conn, device, zone_index, generation):
    rows = conn.execute('''SELECT slot, logical FROM logical_map
                           WHERE device=? AND zone=? AND generation=? ORDER BY logical''',
                        (device.id, zone_index, generation))
    refs = {}
    for row in rows:
        refs.setdefault(row['slot'], []).append(row['logical'])
    return refs
