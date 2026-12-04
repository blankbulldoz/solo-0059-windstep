from .zones import Phase, Zone


def load_zones(conn, device):
    return [Zone(row['zone'], row['generation'], row['pointer'], Phase(row['phase']), bool(row['retiring']))
            for row in conn.execute('SELECT * FROM zones WHERE device = ? ORDER BY zone', (device.id,))]


def save_zones(conn, device, zones):
    conn.executemany('UPDATE zones SET generation=?, pointer=?, phase=?, retiring=? WHERE device=? AND zone=?',
                     ((zone.generation, zone.pointer, zone.phase, int(zone.retiring), device.id, zone.index)
                      for zone in zones))


def discard_slots(conn, device, zone):
    conn.execute('DELETE FROM grains WHERE device=? AND zone=? AND generation=?',
                 (device.id, zone.index, zone.generation))
