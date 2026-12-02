SCHEMA = '''
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, geometry TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS zones (
    device TEXT NOT NULL REFERENCES devices(id), zone INTEGER NOT NULL, generation INTEGER NOT NULL,
    pointer INTEGER NOT NULL, phase TEXT NOT NULL, PRIMARY KEY(device, zone)
);
CREATE TABLE IF NOT EXISTS grains (
    device TEXT NOT NULL, zone INTEGER NOT NULL, generation INTEGER NOT NULL, slot INTEGER NOT NULL,
    first_logical INTEGER NOT NULL, bytes BLOB NOT NULL, PRIMARY KEY(device, zone, generation, slot),
    FOREIGN KEY(device, zone) REFERENCES zones(device, zone)
);
CREATE TABLE IF NOT EXISTS logical_map (
    device TEXT NOT NULL, logical INTEGER NOT NULL, zone INTEGER NOT NULL, generation INTEGER NOT NULL,
    slot INTEGER NOT NULL, PRIMARY KEY(device, logical), UNIQUE(device, zone, generation, slot),
    FOREIGN KEY(device, zone, generation, slot) REFERENCES grains(device, zone, generation, slot)
);
CREATE TABLE IF NOT EXISTS command_log (
    seq INTEGER PRIMARY KEY, device TEXT NOT NULL REFERENCES devices(id), revision INTEGER NOT NULL,
    command TEXT NOT NULL, outcome TEXT NOT NULL, details TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS command_page ON command_log(device, seq);
'''
