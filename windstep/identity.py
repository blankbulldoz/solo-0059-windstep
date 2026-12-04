"""读时身份：每个逻辑地址的客户变更版本与事件账本。

身份只由两类客户动作推进：客户写入（追加/覆盖）与客户释放（trim 真正
删除映射）。整理（clean）只切换物理落位、条件释放只按凭据解除未变地址，
都不属于客户变更，因此不会推进身份。这样：

- 整理只换物理位置、字节不变 -> 版本不变，凭据仍可释放；
- 客户覆写写回同样字节 -> 每次写入都推进版本，仍判冲突；
- 空洞经过“写入再释放”回到空洞 -> 版本连续推进，终态相同也判冲突。

``logical_identity`` 是每地址一行的紧凑判定状态（版本与计数），
``logical_events`` 是只增长的事件账本，供冲突归因与负载状态计量。
"""

from hashlib import sha256
import time


def fingerprint(data):
    return sha256(bytes(data)).hexdigest()


def seed_range(conn, device, logicals):
    """确保范围内每个地址都有身份行；已有行（含历史版本）保持不动。"""
    conn.executemany(
        '''INSERT INTO logical_identity(device, logical, version, event_count,
                                        writes, releases, last_kind)
           VALUES (?, ?, 0, 0, 0, 0, NULL)
           ON CONFLICT(device, logical) DO NOTHING''',
        [(device.id, logical) for logical in logicals])


def note_write(conn, device, logical, data):
    """记录一次客户写入（追加或覆盖），返回新事件游标 seq。"""
    created = time.time()
    cursor = conn.execute(
        '''INSERT INTO logical_events(device, logical, kind, fingerprint, length, created_at)
           VALUES (?, ?, 'write', ?, ?, ?)''',
        (device.id, logical, fingerprint(data), len(data), created))
    seq = cursor.lastrowid
    conn.execute(
        '''INSERT INTO logical_identity(device, logical, version, event_count,
                                        writes, releases, last_kind, last_seq)
           VALUES (?, ?, 1, 1, 1, 0, 'write', ?)
           ON CONFLICT(device, logical) DO UPDATE SET
               version = version + 1,
               event_count = event_count + 1,
               writes = writes + 1,
               last_kind = 'write',
               last_seq = excluded.last_seq''',
        (device.id, logical, seq))
    return seq


def note_releases(conn, device, logicals):
    """为每一个真正解除了映射的逻辑地址记录一次客户释放。"""
    for logical in sorted(logicals):
        created = time.time()
        cursor = conn.execute(
            '''INSERT INTO logical_events(device, logical, kind, fingerprint, length, created_at)
               VALUES (?, ?, 'release', NULL, NULL, ?)''',
            (device.id, logical, created))
        seq = cursor.lastrowid
        conn.execute(
            '''INSERT INTO logical_identity(device, logical, version, event_count,
                                            writes, releases, last_kind, last_seq)
               VALUES (?, ?, 1, 1, 0, 1, 'release', ?)
               ON CONFLICT(device, logical) DO UPDATE SET
                   version = version + 1,
                   event_count = event_count + 1,
                   releases = releases + 1,
                   last_kind = 'release',
                   last_seq = excluded.last_seq''',
            (device.id, logical, seq))


def identity_map(conn, device, logicals):
    rows = conn.execute(
        '''SELECT logical, version, event_count, writes, releases, last_kind, last_seq
           FROM logical_identity WHERE device=? AND logical IN (%s)'''
        % ','.join('?' for _ in logicals),
        (device.id, *logicals))
    return {row['logical']: row for row in rows}


def events_after(conn, device, logical, after_seq):
    return [dict(row) for row in conn.execute(
        '''SELECT seq, kind, fingerprint, length, created_at FROM logical_events
           WHERE device=? AND logical=? AND seq>? ORDER BY seq''',
        (device.id, logical, after_seq or 0))]


def accounting(conn, device, hotspot_limit=8):
    """两种负载各自留下多少用于判定冲突的状态。

    热点地址（event_count >= 2）反复改，每地址一行紧凑身份 + 多条事件；
    单次地址（event_count == 1）只碰一次；零事件地址只是被凭据纳入过。
    另计凭据快照条目，因为快照本身也是判定状态。
    """
    totals = conn.execute(
        '''SELECT COUNT(*) AS tracked,
                  COALESCE(SUM(event_count), 0) AS events,
                  COALESCE(SUM(writes), 0) AS writes,
                  COALESCE(SUM(releases), 0) AS releases,
                  COALESCE(SUM(CASE WHEN event_count >= 2 THEN 1 ELSE 0 END), 0) AS hotspots,
                  COALESCE(SUM(CASE WHEN event_count = 1 THEN 1 ELSE 0 END), 0) AS single_touch,
                  COALESCE(SUM(CASE WHEN event_count = 0 THEN 1 ELSE 0 END), 0) AS untouched,
                  COALESCE(SUM(CASE WHEN event_count >= 2 THEN event_count ELSE 0 END), 0) AS hotspot_events,
                  COALESCE(SUM(CASE WHEN event_count = 1 THEN event_count ELSE 0 END), 0) AS single_events
           FROM logical_identity WHERE device=?''', (device.id,)).fetchone()
    event_rows = conn.execute(
        'SELECT COUNT(*) AS n FROM logical_events WHERE device=?', (device.id,)).fetchone()['n']
    credential_rows = conn.execute(
        'SELECT COUNT(*) AS n, COALESCE(SUM(count), 0) AS entries FROM read_credentials WHERE device=?',
        (device.id,)).fetchone()
    hot = [dict(row) for row in conn.execute(
        '''SELECT logical, version, event_count, writes, releases, last_kind
           FROM logical_identity WHERE device=? AND event_count >= 2
           ORDER BY event_count DESC, logical ASC LIMIT ?''',
        (device.id, hotspot_limit))]
    return {
        'identity_rows': totals['tracked'],
        'tracked_addresses': totals['tracked'],
        'event_records': event_rows,
        'mutation_events': totals['events'],
        'write_events': totals['writes'],
        'release_events': totals['releases'],
        'workloads': [
            {'class': 'hotspot', 'definition': '同一地址客户变更至少两次',
             'addresses': totals['hotspots'], 'identity_rows': totals['hotspots'],
             'event_records': totals['hotspot_events']},
            {'class': 'single_touch', 'definition': '同一地址客户变更恰好一次',
             'addresses': totals['single_touch'], 'identity_rows': totals['single_touch'],
             'event_records': totals['single_events']},
            {'class': 'untouched', 'definition': '被读时凭据纳入但尚无客户变更',
             'addresses': totals['untouched'], 'identity_rows': totals['untouched'],
             'event_records': 0},
        ],
        'hot_addresses': hot,
        'credentials': {'rows': credential_rows['n'], 'snapshot_entries': credential_rows['entries']},
    }
