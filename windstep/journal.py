import json
from .inputs import integer


def record(conn, device, revision, command, outcome, details):
    return conn.execute('INSERT INTO command_log(device,revision,command,outcome,details) VALUES(?,?,?,?,?)',
                        (device.id, revision, command, outcome, json.dumps(details, ensure_ascii=False))).lastrowid


def page(conn, device, after, limit):
    integer(after, '游标', 0, 2**63 - 1)
    integer(limit, '每页条数', 1, 100)
    rows = list(conn.execute('SELECT seq,revision,command,outcome,details FROM command_log '
                             'WHERE device=? AND seq>? ORDER BY seq LIMIT ?', (device.id, after, limit + 1)))
    entries = [{**dict(row), 'details': json.loads(row['details'])} for row in rows[:limit]]
    return {'revision': device.revision, 'entries': entries, 'more': len(rows) > limit,
            'next': entries[-1]['seq'] if entries else after}
