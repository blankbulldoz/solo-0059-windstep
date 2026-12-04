"""交班条件释放：读时凭据 + 按身份确认的条件释放。

工作流：批处理先读一段逻辑范围并签发读时凭据，凭据把每个地址在读时刻的
身份版本、事件游标和字节指纹快照进 SQLite（重启后仍可使用，直到过期）。
交班时调用条件释放：

- 身份版本与快照一致的地址，说明读后没有客户写入或释放，按凭据解除映射；
- 版本不一致的地址视为冲突，按逻辑地址顺序合并成连续冲突段返回，不自动
  释放，由调用方按段重读后再处理。

整理搬运不推进身份，条件释放自身的解除也不推进身份，因此两类“物理位置
或终态相同”的变化不会被误判；而同字节覆写、空洞→写入→释放→空洞都会
推进版本，必然进入冲突段。
"""

import json
import math
import re
import time
from uuid import uuid4

from .errors import Rejected
from .identity import (accounting, events_after, fingerprint, identity_map,
                       seed_range)
from .inputs import integer, parameters
from .locations import Location
from .mapping import locate_range

CREDENTIAL_ID = re.compile(r'[0-9a-f]{32}\Z')
DEFAULT_TTL_SECONDS = 3600
MAX_TTL_SECONDS = 7 * 24 * 3600
CREDENTIAL_LIST_LIMIT = 100
# 消除浮点舍入对“剩余整秒”显示的影响。
_EPSILON = 1e-6


def now_seconds():
    return time.time()


def _clock(value):
    return round(float(value), 3)


def credential_descriptor(row, now=None):
    now = now_seconds() if now is None else now
    expires = float(row['expires_at'])
    remaining = max(0, math.ceil(expires - now - _EPSILON))
    return {
        'id': row['id'],
        'start': row['start'],
        'count': row['count'],
        'ttl_seconds': row['ttl_seconds'],
        'issued_at': _clock(row['issued_at']),
        'expires_at': _clock(expires),
        'server_time': _clock(now),
        'remaining_seconds': remaining,
        'expired': now >= expires,
        'evaluations': row['evaluations'],
        'last_used_at': _clock(row['last_used_at']) if row['last_used_at'] is not None else None,
    }


def _read_entries(conn, device, logical):
    blocks = locate_range(conn, device, logical)
    entries = []
    for index in logical:
        row = blocks.get(index)
        if row is None:
            entries.append({'logical': index, 'hex': None, 'location': None})
        else:
            location = Location(row['zone'], row['generation'], row['slot'])
            entries.append({'logical': index, 'hex': row['bytes'].hex(),
                            'location': location.describe(device.geometry)})
    return entries, blocks


def issue_credential(conn, device, raw):
    parameters(raw, ('start', 'count'), ('ttl',))
    ttl = (integer(raw['ttl'], '凭据有效期秒数', 1, MAX_TTL_SECONDS)
           if 'ttl' in raw else DEFAULT_TTL_SECONDS)
    logical = device.geometry.range(raw['start'], raw['count'])
    entries, blocks = _read_entries(conn, device, logical)
    seed_range(conn, device, logical)
    identities = identity_map(conn, device, list(logical))
    snapshot = {}
    for index in logical:
        row = identities[index]
        current = blocks.get(index)
        snapshot[str(index)] = {
            'version': row['version'],
            'events': row['event_count'],
            'seq': row['last_seq'] or 0,
            'fp': fingerprint(current['bytes']) if current is not None else None,
        }
    credential_id = uuid4().hex
    now = now_seconds()
    conn.execute(
        '''INSERT INTO read_credentials
           (id, device, start, count, snapshot, issued_at, expires_at, ttl_seconds)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (credential_id, device.id, logical.start, len(logical),
         json.dumps(snapshot, sort_keys=True, separators=(',', ':')),
         now, now + ttl, ttl))
    row = conn.execute('SELECT * FROM read_credentials WHERE id=?', (credential_id,)).fetchone()
    return {'credential': credential_descriptor(row, now), 'blocks': entries}, False


def _classify(snapshot_entry, trace, current_fp):
    """根据读后事件轨迹与当前指纹给出冲突归因码（可多码）。"""
    kinds = [event['kind'] for event in trace]
    has_write = 'write' in kinds
    has_release = 'release' in kinds
    read_fp = snapshot_entry['fp']
    reasons = []

    if has_write and read_fp is not None and current_fp == read_fp:
        # 客户覆写但写回了与读时完全相同的字节（物理落位通常也已变化）。
        reasons.append('rewrite_same_bytes')
    elif has_write and has_release and read_fp is None and current_fp is None:
        # 读时是空洞，中间被写入并释放，终态又回到空洞。
        reasons.append('hole_cycle')
    elif has_write and current_fp != read_fp:
        reasons.append('content_changed')
    elif has_write:
        reasons.append('customer_write')

    if has_release:
        if read_fp is not None and current_fp is None and not has_write:
            # 读时已有数据，读后被客户直接释放。
            reasons.append('released_after_read')
        elif has_write and 'hole_cycle' not in reasons:
            # 读后既有写入又有释放（例如覆写后又解除）。
            reasons.append('written_and_released')
        elif not has_write and not reasons:
            reasons.append('released')

    # 去重并保持稳定顺序。
    unique = []
    for code in reasons:
        if code not in unique:
            unique.append(code)
    return unique


def _merge_segments(conflicts):
    """把升序冲突地址合并为半开连续段，返回 [{'start','count','addresses','reasons'}]。"""
    segments = []
    for item in conflicts:
        logical = item['logical']
        if segments and logical == segments[-1]['end'] + 1:
            segment = segments[-1]
            segment['end'] = logical
            segment['count'] += 1
            segment['addresses'].append(logical)
            segment['reasons'][str(logical)] = item['reasons']
        else:
            segments.append({'start': logical, 'end': logical, 'count': 1,
                             'addresses': [logical],
                             'reasons': {str(logical): item['reasons']}})
    return segments


def conditional_release(conn, device, raw):
    parameters(raw, (), ('credential', 'token'))
    credential_id = raw.get('credential') or raw.get('token')
    if not isinstance(credential_id, str) or not CREDENTIAL_ID.fullmatch(credential_id):
        raise Rejected('argument', '须提供有效的读时凭据标识 credential', 400)
    row = conn.execute('SELECT * FROM read_credentials WHERE id=? AND device=?',
                       (credential_id, device.id)).fetchone()
    if row is None:
        raise Rejected('credential_missing', '读时凭据不存在或不属于当前工作区', 404)
    now = now_seconds()
    if now >= float(row['expires_at']):
        raise Rejected('credential_expired', '读时凭据已过期，请重新读取范围并签发凭据', 409)

    snapshot = json.loads(row['snapshot'])
    logical = device.geometry.range(row['start'], row['count'])
    blocks = locate_range(conn, device, logical)
    identities = identity_map(conn, device, list(logical))

    clean = []
    conflicts = []
    for index in logical:
        snapshot_entry = snapshot[str(index)]
        identity = identities[index]
        if identity['version'] == snapshot_entry['version']:
            clean.append(index)
            continue
        trace = events_after(conn, device, index, snapshot_entry['seq'])
        current = blocks.get(index)
        current_hex = current['bytes'].hex() if current is not None else None
        current_fp = fingerprint(current['bytes']) if current is not None else None
        reasons = _classify(snapshot_entry, trace, current_fp)
        conflicts.append({
            'logical': index,
            'state': 'mapped' if current is not None else 'hole',
            'hex': current_hex,
            'reasons': reasons,
            'events': [{'seq': event['seq'], 'kind': event['kind'],
                        'fingerprint': event['fingerprint']} for event in trace],
        })

    released = []
    if clean:
        placeholders = ','.join('?' for _ in clean)
        released = [value[0] for value in conn.execute(
            f'''DELETE FROM logical_map WHERE device=? AND logical IN ({placeholders})
                RETURNING logical''', (device.id, *clean))]
        released.sort()

    segments = _merge_segments(conflicts)
    summary = {'addresses': len(logical), 'clean': len(clean),
               'released': len(released), 'conflict_addresses': len(conflicts),
               'conflict_segments': len(segments)}
    result_summary = {'summary': summary, 'released': released,
                      'conflict_segments': [segment['start'] for segment in segments]}
    conn.execute(
        '''UPDATE read_credentials SET evaluations=evaluations+1, last_used_at=?, last_result=?
           WHERE id=?''',
        (float(now), json.dumps(result_summary, ensure_ascii=False, separators=(',', ':')),
         credential_id))

    fresh = conn.execute('SELECT * FROM read_credentials WHERE id=?', (credential_id,)).fetchone()
    result = {
        'credential': credential_descriptor(fresh, now),
        'range': {'start': logical.start, 'count': len(logical)},
        'released': released,
        'clean_addresses': clean,
        'conflicts': conflicts,
        'conflict_segments': segments,
        'summary': summary,
    }
    # 只有真正解除了映射才推进设备修订；全冲突或仅空洞时介质未变。
    return result, bool(released)


def release_state(conn, device, args=None):
    if args is not None:
        parameters(args, ())
    now = now_seconds()
    rows = conn.execute(
        'SELECT * FROM read_credentials WHERE device=? ORDER BY rowid DESC LIMIT ?',
        (device.id, CREDENTIAL_LIST_LIMIT)).fetchall()
    return {
        'revision': device.revision,
        'server_time': _clock(now),
        'credentials': [credential_descriptor(row, now) for row in rows],
        'state': accounting(conn, device),
    }
