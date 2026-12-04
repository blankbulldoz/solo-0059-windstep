import re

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
    slot INTEGER NOT NULL, PRIMARY KEY(device, logical),
    FOREIGN KEY(device, zone, generation, slot) REFERENCES grains(device, zone, generation, slot)
);
CREATE INDEX IF NOT EXISTS logical_map_location ON logical_map(device, zone, generation, slot);
CREATE TABLE IF NOT EXISTS command_log (
    seq INTEGER PRIMARY KEY, device TEXT NOT NULL REFERENCES devices(id), revision INTEGER NOT NULL,
    command TEXT NOT NULL, outcome TEXT NOT NULL, details TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS command_page ON command_log(device, seq);
'''

# 基线版本的 logical_map 在物理位置上带 UNIQUE 约束，一个物理块只能被一个逻辑地址引用。
# 批量复制以“共享物理块 + 写时复制”实现，需要允许同一 grain 被多个逻辑地址指向，
# 因此把该约束降级为普通索引。旧介质文件按表重建方式迁移，数据逐行保留。
LEGACY_UNIQUE_MARKER = 'unique(device,zone,generation,slot)'


def _compact(sql):
    return re.sub(r'\s+', '', sql or '').lower()


def migrate(conn):
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='logical_map'").fetchone()
    if row is None or LEGACY_UNIQUE_MARKER not in _compact(row['sql']):
        # 新库已由 SCHEMA 建出无唯一约束的表；确保位置索引存在即可。
        conn.execute('CREATE INDEX IF NOT EXISTS logical_map_location '
                     'ON logical_map(device, zone, generation, slot)')
        return
    conn.execute('''
        CREATE TABLE logical_map_new (
            device TEXT NOT NULL, logical INTEGER NOT NULL, zone INTEGER NOT NULL, generation INTEGER NOT NULL,
            slot INTEGER NOT NULL, PRIMARY KEY(device, logical),
            FOREIGN KEY(device, zone, generation, slot) REFERENCES grains(device, zone, generation, slot)
        )''')
    conn.execute('''INSERT INTO logical_map_new(device, logical, zone, generation, slot)
                    SELECT device, logical, zone, generation, slot FROM logical_map''')
    conn.execute('DROP TABLE logical_map')
    conn.execute('ALTER TABLE logical_map_new RENAME TO logical_map')
    conn.execute('CREATE INDEX logical_map_location ON logical_map(device, zone, generation, slot)')
