from .media_usage import usage
from .inputs import integer


def inspect(conn, device, index, overview=None):
    index = integer(index, '区号', 0, device.geometry.zones - 1)
    if overview is None:
        overview = usage(conn, device)
    zone = overview['zones'][index]
    rows = conn.execute('''SELECT g.slot, g.first_logical, g.bytes, m.logical FROM grains g
                           LEFT JOIN logical_map m USING(device, zone, generation, slot)
                           WHERE g.device=? AND g.zone=? AND g.generation=? ORDER BY g.slot''',
                        (device.id, index, zone['generation']))
    cells = [{**dict(row), 'bytes': row['bytes'].hex(), 'physical': zone['base'] + row['slot']} for row in rows]
    return {'revision': device.revision, 'zone': zone, 'blocks': cells}
