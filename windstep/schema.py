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
CREATE TABLE IF NOT EXISTS logical_identity (
    device TEXT NOT NULL REFERENCES devices(id),
    logical INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 0,
    event_count INTEGER NOT NULL DEFAULT 0,
    writes INTEGER NOT NULL DEFAULT 0,
    releases INTEGER NOT NULL DEFAULT 0,
    last_kind TEXT,
    last_seq INTEGER,
    PRIMARY KEY(device, logical)
);
CREATE TABLE IF NOT EXISTS logical_events (
    seq INTEGER PRIMARY KEY,
    device TEXT NOT NULL REFERENCES devices(id),
    logical INTEGER NOT NULL,
    kind TEXT NOT NULL,
    fingerprint TEXT,
    length INTEGER,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS logical_event_page ON logical_events(device, logical, seq);
CREATE TABLE IF NOT EXISTS read_credentials (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL REFERENCES devices(id),
    start INTEGER NOT NULL,
    count INTEGER NOT NULL,
    snapshot TEXT NOT NULL,
    issued_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    ttl_seconds INTEGER NOT NULL,
    evaluations INTEGER NOT NULL DEFAULT 0,
    last_used_at REAL,
    last_result TEXT
);
CREATE INDEX IF NOT EXISTS credential_page ON read_credentials(device);
'''
