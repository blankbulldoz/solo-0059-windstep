from .media_usage import usage
from .inputs import integer
from .mapping import references_by_slot


def inspect(conn, device, index, overview=None):
    index = integer(index, '区号', 0, device.geometry.zones - 1)
    if overview is None:
        overview = usage(conn, device)
    zone = overview['zones'][index]
    refs_by_slot = references_by_slot(conn, device, index, zone['generation'])
    rows = conn.execute('''SELECT g.slot, g.first_logical, g.bytes, m.logical FROM grains g
                           LEFT JOIN logical_map m USING(device, zone, generation, slot)
                           WHERE g.device=? AND g.zone=? AND g.generation=? ORDER BY g.slot, m.logical''',
                        (device.id, index, zone['generation']))
    cells = []
    for row in rows:
        references = refs_by_slot.get(row['slot'], [])
        cells.append({**dict(row), 'bytes': row['bytes'].hex(),
                      'physical': zone['base'] + row['slot'],
                      'references': references, 'ref_count': len(references)})
    return {'revision': device.revision, 'zone': zone, 'blocks': cells}
