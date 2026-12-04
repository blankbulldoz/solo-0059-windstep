"""巡检分页：页窗、冻结快照、重开复核与槽位变化判定。

页是区容量槽位坐标上的固定窗口（按 ``page_size`` 个槽分页），因此跨复位、
跨代次后同一页仍指向同一组物理槽位坐标。首次查看某页时把当时每个槽的
代次、字节与逻辑引用冻结为快照；之后重开同一页只做对照，不改写快照。
"""

import hashlib
import json
import time
from uuid import uuid4

from .devices import get_device
from .errors import Rejected
from .inputs import integer, label, parameters
from .retention import ledger, reclaim


VERDICT_LABELS = {
    'unchanged': '未变化',
    'reference_lost': '仅丢引用',
    'reused_new_generation': '复位并同址写入新一代',
    'reset_empty': '已复位·同址尚空',
    'appended_same_generation': '同代新写入',
    'empty': '空槽',
    'reference_changed': '引用变更',
    'content_changed': '同代字节变化',
    'grain_vanished': '槽位块消失',
    'generation_regressed': '代次回退',
}


def now_ts():
    return time.time()


def page_windows(geometry, page_size):
    """返回 (页号, 起槽, 止槽 exclusive)，页覆盖可写容量槽。"""
    count = (geometry.capacity + page_size - 1) // page_size
    return [(index, index * page_size, min((index + 1) * page_size, geometry.capacity))
            for index in range(count)]


def optional_text(value, name, max_length):
    if value is None:
        return ''
    if not isinstance(value, str) or len(value.strip()) > max_length or not value.strip().isprintable():
        raise Rejected('argument', f'{name}须为不超过 {max_length} 个可见字符的文本', 400)
    return value.strip()


def current_zone_row(conn, device_id, zone_index):
    row = conn.execute('SELECT * FROM zones WHERE device=? AND zone=?',
                       (device_id, zone_index)).fetchone()
    if row is None:
        raise Rejected('zone_missing', '区不存在', 404)
    return row


def slot_state(conn, device_id, zone_index, generation, slot):
    """某槽在指定代次下的当前物理块与逻辑引用。"""
    grain = conn.execute('''SELECT bytes, first_logical FROM grains
                            WHERE device=? AND zone=? AND generation=? AND slot=?''',
                         (device_id, zone_index, generation, slot)).fetchone()
    ref = conn.execute('''SELECT logical FROM logical_map
                          WHERE device=? AND zone=? AND generation=? AND slot=?''',
                       (device_id, zone_index, generation, slot)).fetchone()
    return {
        'generation': generation,
        'has_grain': grain is not None,
        'bytes': grain['bytes'].hex() if grain is not None else None,
        'first_logical': grain['first_logical'] if grain is not None else None,
        'ref': ref['logical'] if ref is not None else None,
    }


def snapshot_digest(snapshot):
    canonical = json.dumps(snapshot, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def capture_snapshot(conn, device, zone_row, start, end):
    entries = []
    for slot in range(start, end):
        state = slot_state(conn, device.id, zone_row['zone'], zone_row['generation'], slot)
        entries.append({
            'slot': slot,
            'physical': device.geometry.address(zone_row['zone'], slot),
            **state,
        })
    return entries


def classify_slot(snap, current):
    """对照冻结快照与当前介质，给出槽位变化判定。"""
    snap_gen = snap['generation']
    cur_gen = current['generation']
    if cur_gen == snap_gen:
        if snap['has_grain'] and current['has_grain']:
            if current['bytes'] == snap['bytes']:
                if current['ref'] == snap['ref']:
                    return 'unchanged'
                if snap['ref'] is not None and current['ref'] is None:
                    return 'reference_lost'
                return 'reference_changed'
            return 'content_changed'
        if not snap['has_grain'] and not current['has_grain']:
            return 'empty'
        if not snap['has_grain'] and current['has_grain']:
            return 'appended_same_generation'
        return 'grain_vanished'
    if cur_gen > snap_gen:
        return 'reused_new_generation' if current['has_grain'] else 'reset_empty'
    return 'generation_regressed'


def session_view(conn, session, now=None):
    now = now if now is not None else now_ts()
    pages = conn.execute('''SELECT page_index, slot_start, slot_end, viewed_at, revision,
                                   zone_generation, hash
                            FROM inspection_pages WHERE inspection=? ORDER BY page_index''',
                         (session['id'],)).fetchall()
    return {
        'id': session['id'], 'device': session['device'], 'viewer': session['viewer'],
        'title': session['title'], 'zone': session['zone'], 'page_size': session['page_size'],
        'status': session['status'], 'pinned': bool(session['pinned']),
        'created_at': session['created_at'], 'expires_at': session['expires_at'],
        'last_seen_at': session['last_seen_at'],
        'ttl_seconds': int(session['expires_at'] - session['created_at']),
        'expired': now >= session['expires_at'],
        'pages': [dict(page) for page in pages], 'page_count': len(pages),
    }


def get_session_row(conn, device_id, inspection_id):
    row = conn.execute('SELECT * FROM inspection_sessions WHERE id=? AND device=?',
                       (inspection_id, device_id)).fetchone()
    if row is None:
        raise Rejected('inspection_missing', '巡检单不存在', 404)
    return row


def active_session(conn, device_id, inspection_id, policy, now):
    """入口回收后取单；到期单按 410 拒绝，其快照已由回收删除。"""
    reclaim(conn, device_id, policy, now)
    session = get_session_row(conn, device_id, inspection_id)
    if session['status'] == 'expired' or now >= session['expires_at']:
        raise Rejected('inspection_expired',
                       '巡检已过期，当时的页快照已回收；可开始新的实时查看或新建巡检', 410)
    return session


def build_review(conn, device, session, page_row, now=None):
    now = now if now is not None else now_ts()
    snapshot = json.loads(page_row['snapshot'])
    integrity = 'intact' if snapshot_digest(snapshot) == page_row['hash'] else 'mismatch'
    zone_row = current_zone_row(conn, device.id, session['zone'])
    slots = []
    summary = {}
    for snap in snapshot:
        current = slot_state(conn, device.id, session['zone'], zone_row['generation'], snap['slot'])
        verdict = classify_slot(snap, current)
        summary[verdict] = summary.get(verdict, 0) + 1
        slots.append({
            'slot': snap['slot'], 'physical': snap['physical'], 'verdict': verdict,
            'verdict_label': VERDICT_LABELS[verdict],
            'snapshot': {key: snap[key] for key in
                         ('generation', 'has_grain', 'bytes', 'first_logical', 'ref')},
            'current': current,
        })
    return {
        'inspection_id': session['id'], 'viewer': session['viewer'], 'title': session['title'],
        'zone': session['zone'], 'page_size': session['page_size'],
        'page_index': page_row['page_index'], 'slot_start': page_row['slot_start'],
        'slot_end': page_row['slot_end'], 'captured_at': page_row['viewed_at'],
        'captured_revision': page_row['revision'], 'captured_generation': page_row['zone_generation'],
        'hash': page_row['hash'], 'integrity': integrity,
        'reviewed_at': now, 'revision': device.revision,
        'current_generation': zone_row['generation'], 'zone_phase': zone_row['phase'],
        'summary': summary, 'slots': slots,
    }


def live_zone_page(conn, device, args):
    """现有单区物理明细的实时分页：固定槽窗，不冻结。"""
    geometry = device.geometry
    zone_index = integer(args.get('zone', 0), '区号', 0, geometry.zones - 1)
    size = integer(args.get('size', 8), '每页槽位数', 1, 64)
    windows = page_windows(geometry, size)
    page_count = len(windows)
    index = integer(args.get('page', 0), '页号', 0, page_count - 1)
    start, end = windows[index][1], windows[index][2]
    zone_row = current_zone_row(conn, device.id, zone_index)
    blocks = []
    for slot in range(start, end):
        blocks.append({
            'slot': slot, 'physical': geometry.address(zone_index, slot),
            **slot_state(conn, device.id, zone_index, zone_row['generation'], slot),
        })
    return {
        'revision': device.revision,
        'zone': {'zone': zone_index, 'phase': zone_row['phase'],
                 'generation': zone_row['generation'], 'pointer': zone_row['pointer'],
                 'base': geometry.address(zone_index, 0), 'capacity': geometry.capacity,
                 'span': geometry.span},
        'page': index, 'page_size': size, 'page_count': page_count,
        'slot_start': start, 'slot_end': end, 'blocks': blocks,
    }


def create_inspection(conn, device, raw, policy, now):
    parameters(raw, ('viewer', 'zone'), ('title', 'page_size', 'ttl_seconds'))
    viewer = label(raw['viewer'])
    title = optional_text(raw.get('title'), '巡检标题', 32)
    zone_index = integer(raw['zone'], '区号', 0, device.geometry.zones - 1)
    page_size = integer(raw.get('page_size', 8), '每页槽位数', 1, 64)
    ttl = integer(raw['ttl_seconds'], '有效期秒数', 1, 365 * 24 * 3600) \
        if 'ttl_seconds' in raw else policy.ttl_seconds
    reclaim(conn, device.id, policy, now)
    inspection_id = uuid4().hex
    conn.execute('''INSERT INTO inspection_sessions
                    (id, device, viewer, title, zone, page_size, status, pinned,
                     created_at, expires_at, last_seen_at)
                    VALUES (?,?,?,?,?,?, 'active', 0, ?, ?, ?)''',
                 (inspection_id, device.id, viewer, title, zone_index, page_size,
                  now, now + ttl, now))
    session = get_session_row(conn, device.id, inspection_id)
    report = ledger(conn, device, policy, now)
    return {'inspection': session_view(conn, session, now),
            'retention': {key: report[key] for key in
                          ('policy', 'total_pages', 'limit_pages', 'remaining_pages',
                           'session_count')}}


def list_inspections(conn, device, args, policy, now):
    reclaim(conn, device.id, policy, now)
    report = ledger(conn, device, policy, now)
    sessions = report['committed']
    viewer = args.get('viewer')
    if viewer is not None:
        viewer = str(viewer)
        if not viewer.strip():
            raise Rejected('query', 'viewer 过滤须为非空文本', 400)
        sessions = [item for item in sessions if item['viewer'] == viewer]
    status = args.get('status')
    if status is not None:
        if status not in ('active', 'closed', 'expired'):
            raise Rejected('query', 'status 须为 active、closed 或 expired', 400)
        sessions = [item for item in sessions if item['status'] == status]
    limit = args.get('limit')
    if limit is not None:
        sessions = sessions[:integer(limit, '条数', 1, 200)]
    return {
        'inspections': sessions,
        'retention': {key: report[key] for key in
                      ('policy', 'total_pages', 'limit_pages', 'remaining_pages', 'session_count')},
        'events': report['events'],
    }


def retention_report(conn, device, policy, now):
    reclaim(conn, device.id, policy, now)
    return ledger(conn, device, policy, now)


def get_inspection(conn, device, inspection_id, policy, now):
    session = active_session(conn, device.id, inspection_id, policy, now)
    return {'inspection': session_view(conn, session, now)}


def get_page_review(conn, device, inspection_id, args, policy, now):
    session = active_session(conn, device.id, inspection_id, policy, now)
    windows = page_windows(device.geometry, session['page_size'])
    max_index = len(windows) - 1
    index = integer(args.get('index'), '页号', 0, max_index)
    page_row = conn.execute('''SELECT * FROM inspection_pages
                               WHERE inspection=? AND page_index=?''',
                            (inspection_id, index)).fetchone()
    if page_row is None:
        raise Rejected('page_reclaimed',
                       '该页没有已冻结快照：可能尚未查看，或已被保留上限/过期回收', 410,
                       extra={'inspection_id': inspection_id, 'page_index': index})
    conn.execute('UPDATE inspection_sessions SET last_seen_at=? WHERE id=?',
                 (now, inspection_id))
    return {'page': build_review(conn, device, session, page_row, now)}


def record_page(conn, device, inspection_id, raw, policy, now):
    parameters(raw, ('index',))
    session = active_session(conn, device.id, inspection_id, policy, now)
    if session['status'] == 'closed':
        raise Rejected('inspection_closed', '巡检已结束，不能再冻结新页；可重开旧页复核或新建巡检', 409)
    windows = page_windows(device.geometry, session['page_size'])
    index = integer(raw['index'], '页号', 0, len(windows) - 1)
    existing = conn.execute('''SELECT * FROM inspection_pages
                               WHERE inspection=? AND page_index=?''',
                            (inspection_id, index)).fetchone()
    if existing is not None:
        conn.execute('UPDATE inspection_sessions SET last_seen_at=? WHERE id=?',
                     (now, inspection_id))
        return {'recorded': False, 'created': False,
                'inspection': session_view(conn, session, now),
                'page': build_review(conn, device, session, existing, now), 'reclaimed': []}
    start, end = windows[index][1], windows[index][2]
    zone_row = current_zone_row(conn, device.id, session['zone'])
    snapshot = capture_snapshot(conn, device, zone_row, start, end)
    page_id = uuid4().hex
    conn.execute('''INSERT INTO inspection_pages
                    (id, inspection, device, page_index, slot_start, slot_end, viewed_at,
                     revision, zone_generation, snapshot, hash)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                 (page_id, inspection_id, device.id, index, start, end, now,
                  device.revision, zone_row['generation'],
                  json.dumps(snapshot, ensure_ascii=False), snapshot_digest(snapshot)))
    reclamation = reclaim(conn, device.id, policy, now)
    if reclamation['saturated']:
        # 事务由 HTTP 层回滚；此处给出明确的承诺范围提示。
        raise Rejected('retention_full',
                       '保留页数上限已被置顶巡检占满，本次页接纳被拒绝；'
                       '请结束旧巡检、取消置顶或调大保留上限', 409)
    conn.execute('UPDATE inspection_sessions SET last_seen_at=? WHERE id=?',
                 (now, inspection_id))
    page_row = conn.execute('SELECT * FROM inspection_pages WHERE id=?', (page_id,)).fetchone()
    return {'recorded': True, 'created': True,
            'inspection': session_view(conn, conn.execute(
                'SELECT * FROM inspection_sessions WHERE id=?', (inspection_id,)).fetchone(), now),
            'page': build_review(conn, device, session, page_row, now),
            'reclaimed': reclamation['cap_events'],
            'retention': {key: ledger(conn, device, policy, now)[key] for key in
                          ('total_pages', 'limit_pages', 'remaining_pages')}}


def close_inspection(conn, device, inspection_id, raw, policy, now):
    parameters(raw, ())
    session = active_session(conn, device.id, inspection_id, policy, now)
    conn.execute("UPDATE inspection_sessions SET status='closed', last_seen_at=? WHERE id=?",
                 (now, inspection_id))
    row = get_session_row(conn, device.id, inspection_id)
    return {'inspection': session_view(conn, row, now)}


def set_pinned(conn, device, inspection_id, raw, policy, now):
    parameters(raw, ('pinned',))
    if type(raw['pinned']) is not bool:
        raise Rejected('argument', 'pinned 须为布尔值', 400)
    session = active_session(conn, device.id, inspection_id, policy, now)
    conn.execute('UPDATE inspection_sessions SET pinned=?, last_seen_at=? WHERE id=?',
                 (1 if raw['pinned'] else 0, now, inspection_id))
    row = get_session_row(conn, device.id, inspection_id)
    return {'inspection': session_view(conn, row, now)}


def handle_get(db, device_id, segments, args, policy):
    now = now_ts()
    with db.session(True) as conn:
        device = get_device(conn, device_id)
        if not segments:
            return 200, list_inspections(conn, device, args, policy, now)
        if segments[0] == 'retention' and len(segments) == 1:
            return 200, retention_report(conn, device, policy, now)
        inspection_id = segments[0]
        if len(segments) == 1:
            return 200, get_inspection(conn, device, inspection_id, policy, now)
        if segments[1] == 'page' and len(segments) == 2:
            return 200, get_page_review(conn, device, inspection_id, args, policy, now)
        raise Rejected('route', '巡检观察入口不存在', 404)


def handle_post(db, device_id, segments, payload, policy):
    now = now_ts()
    with db.session(True) as conn:
        device = get_device(conn, device_id)
        if not segments:
            return 201, create_inspection(conn, device, payload, policy, now)
        inspection_id = segments[0]
        if segments[1:] == ('page',):
            return 200, record_page(conn, device, inspection_id, payload, policy, now)
        if segments[1:] == ('close',):
            return 200, close_inspection(conn, device, inspection_id, payload, policy, now)
        if segments[1:] == ('pin',):
            return 200, set_pinned(conn, device, inspection_id, payload, policy, now)
        raise Rejected('route', '巡检操作入口不存在', 404)
