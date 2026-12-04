def place(conn, device, logical, location, data):
    key = (device.id, location.zone, location.generation, location.slot)
    conn.execute('INSERT INTO grains VALUES (?, ?, ?, ?, ?, ?)', (*key, logical, data))
    conn.execute('''INSERT INTO logical_map VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(device, logical) DO UPDATE SET
                    zone=excluded.zone, generation=excluded.generation, slot=excluded.slot''',
                 (device.id, logical, *key[1:]))


def locate_range(conn, device, logical):
    rows = conn.execute('''SELECT logical, zone, generation, slot, bytes FROM logical_map
                          JOIN grains USING(device, zone, generation, slot)
                          WHERE device=? AND logical>=? AND logical<? ORDER BY logical''',
                        (device.id, logical.start, logical.stop))
    return {row['logical']: row for row in rows}


def trim_range(conn, device, logical):
    return [row[0] for row in conn.execute('''DELETE FROM logical_map
                WHERE device=? AND logical>=? AND logical<? RETURNING logical''',
                (device.id, logical.start, logical.stop))]


def live_grains(conn, device, zone):
    return list(conn.execute('''SELECT m.logical AS identity, g.first_logical, g.slot, g.bytes FROM logical_map m
                JOIN grains g USING(device, zone, generation, slot)
                WHERE m.device=? AND zone=? AND generation=? ORDER BY g.slot''',
                (device.id, zone.index, zone.generation)))
