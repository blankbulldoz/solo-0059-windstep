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
CREATE TABLE IF NOT EXISTS inspection_sessions (
    id TEXT PRIMARY KEY, device TEXT NOT NULL REFERENCES devices(id),
    viewer TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', zone INTEGER NOT NULL, page_size INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', pinned INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL, expires_at REAL NOT NULL, last_seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS inspection_session_device ON inspection_sessions(device, created_at);
CREATE TABLE IF NOT EXISTS inspection_pages (
    id TEXT PRIMARY KEY, inspection TEXT NOT NULL REFERENCES inspection_sessions(id) ON DELETE CASCADE,
    device TEXT NOT NULL REFERENCES devices(id), page_index INTEGER NOT NULL,
    slot_start INTEGER NOT NULL, slot_end INTEGER NOT NULL,
    viewed_at REAL NOT NULL, revision INTEGER NOT NULL, zone_generation INTEGER NOT NULL,
    snapshot TEXT NOT NULL, hash TEXT NOT NULL,
    UNIQUE(inspection, page_index)
);
CREATE INDEX IF NOT EXISTS inspection_page_device ON inspection_pages(device, viewed_at);
CREATE INDEX IF NOT EXISTS inspection_page_inspection ON inspection_pages(inspection, page_index);
CREATE TABLE IF NOT EXISTS retention_events (
    id TEXT PRIMARY KEY, device TEXT NOT NULL REFERENCES devices(id), at REAL NOT NULL,
    reason TEXT NOT NULL, inspection TEXT, viewer TEXT, zone INTEGER, page_index INTEGER,
    slot_start INTEGER, slot_end INTEGER, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS retention_event_device ON retention_events(device, at);
'''
