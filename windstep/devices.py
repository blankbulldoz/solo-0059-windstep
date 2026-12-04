from dataclasses import dataclass
import json
from uuid import uuid4
from .errors import Rejected
from .geometry import Geometry
from .inputs import label, parameters


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    geometry: Geometry
    revision: int

    def describe(self):
        return {'id': self.id, 'name': self.name, 'geometry': self.geometry.describe(), 'revision': self.revision}


def provision(conn, raw):
    parameters(raw, ('name', 'geometry'))
    name = label(raw['name'])
    geometry = Geometry.parse(raw['geometry'])
    device = Device(uuid4().hex, name, geometry, 0)
    conn.execute('INSERT INTO devices(id, name, geometry) VALUES (?, ?, ?)',
                 (device.id, name, json.dumps(geometry.describe())))
    conn.executemany('INSERT INTO zones(device, zone, generation, pointer, phase) VALUES (?, ?, 0, 0, ?)',
                     ((device.id, index, 'empty') for index in range(geometry.zones)))
    return device


def from_row(row):
    return Device(row['id'], row['name'], Geometry(**json.loads(row['geometry'])), row['revision'])


def get_device(conn, device_id):
    row = conn.execute('SELECT * FROM devices WHERE id = ?', (device_id,)).fetchone()
    if row is None:
        raise Rejected('device_missing', '工作区不存在', 404)
    return from_row(row)


def list_devices(conn):
    return [from_row(row).describe() for row in conn.execute('SELECT * FROM devices ORDER BY rowid DESC')]


def bump_revision(conn, device):
    revision = device.revision + 1
    conn.execute('UPDATE devices SET revision = ? WHERE id = ?', (revision, device.id))
    return revision
