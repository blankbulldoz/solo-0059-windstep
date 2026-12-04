"""巡检旧视图的保留预算与回收。

值班机给旧视图（巡检页快照）的空间有限：每个设备有 ``max_pages`` 页的承诺
上限，每份巡检有 TTL。回收顺序固定且留痕：

1. 已过 ``expires_at`` 的巡检整单过期，其页按 TTL 回收；
2. 超过页数上限时，先回收未置顶（pinned）的已关闭巡检页；
3. 再按最旧查看时间回收未置顶的活跃巡检页；
4. 若剩余页全部置顶仍超上限，则本次接纳被拒绝（retention_full）。

每次回收都写 ``retention_events``，事件详情保留被回收页的快照摘要，
因此“哪些巡检和页还在承诺范围内、哪些页受影响”都可复核。
"""

from dataclasses import dataclass
import json
from uuid import uuid4


@dataclass(frozen=True)
class RetentionPolicy:
    max_pages: int = 240
    ttl_seconds: int = 7 * 24 * 3600

    @classmethod
    def parse(cls, max_pages, ttl_seconds):
        if type(max_pages) is not int or not 1 <= max_pages <= 100000:
            raise ValueError('保留页数上限须为 1 到 100000 的整数')
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 365 * 24 * 3600:
            raise ValueError('巡检有效期须为 1 到 31536000 秒的整数')
        return cls(max_pages=max_pages, ttl_seconds=ttl_seconds)

    def describe(self):
        return {'max_pages': self.max_pages, 'ttl_seconds': self.ttl_seconds}


def _event(conn, device_id, at, reason, session, page_row, snapshot=None):
    detail = {
        'reason': reason,
        'inspection': session['id'] if session else page_row['inspection'],
        'viewer': session['viewer'] if session else None,
        'title': session.get('title') if session else None,
        'zone': session['zone'] if session else _zone_of(conn, page_row),
        'page_index': page_row['page_index'] if page_row else None,
        'slot_start': page_row['slot_start'] if page_row else None,
        'slot_end': page_row['slot_end'] if page_row else None,
    }
    if snapshot is not None:
        detail['snapshot'] = snapshot
    conn.execute('''INSERT INTO retention_events
                    (id, device, at, reason, inspection, viewer, zone, page_index,
                     slot_start, slot_end, detail)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                 (uuid4().hex, device_id, at, reason, detail['inspection'], detail['viewer'],
                  detail['zone'], detail['page_index'], detail['slot_start'], detail['slot_end'],
                  json.dumps(detail, ensure_ascii=False)))


def _zone_of(conn, page_row):
    row = conn.execute('SELECT zone FROM inspection_sessions WHERE id=?',
                       (page_row['inspection'],)).fetchone()
    return row['zone'] if row else None


def _page_snapshot(conn, page_id):
    row = conn.execute('SELECT snapshot FROM inspection_pages WHERE id=?', (page_id,)).fetchone()
    return json.loads(row['snapshot']) if row else None


def purge_expired(conn, device_id, now):
    """把到期巡检标记 expired 并回收其全部页，逐页留痕。返回回收页数。"""
    sessions = conn.execute('''SELECT * FROM inspection_sessions
                               WHERE device=? AND status!='expired' AND expires_at<=?
                               ORDER BY expires_at, rowid''', (device_id, now)).fetchall()
    reclaimed = 0
    for session in sessions:
        pages = conn.execute('''SELECT * FROM inspection_pages WHERE inspection=?
                                ORDER BY page_index''', (session['id'],)).fetchall()
        for page in pages:
            snapshot = _page_snapshot(conn, page['id'])
            _event(conn, device_id, now, 'ttl', dict(session), dict(page), snapshot)
            conn.execute('DELETE FROM inspection_pages WHERE id=?', (page['id'],))
            reclaimed += 1
        conn.execute("UPDATE inspection_sessions SET status='expired', last_seen_at=? WHERE id=?",
                     (now, session['id']))
    return reclaimed


def page_count(conn, device_id):
    return conn.execute('SELECT count(*) FROM inspection_pages WHERE device=?',
                         (device_id,)).fetchone()[0]


def enforce_cap(conn, device_id, policy, now):
    """回收直到页数不超过上限。返回 (回收事件列表, 是否仍超上限)。"""
    events = []
    while page_count(conn, device_id) > policy.max_pages:
        victim = conn.execute('''SELECT p.*, s.status AS session_status, s.pinned AS pinned,
                                        s.viewer AS viewer, s.title AS title, s.zone AS zone,
                                        s.id AS session_id
                                 FROM inspection_pages p
                                 JOIN inspection_sessions s ON s.id=p.inspection
                                 WHERE p.device=? AND s.pinned=0
                                 ORDER BY CASE WHEN s.status='closed' THEN 0 ELSE 1 END,
                                          p.viewed_at ASC, p.rowid ASC
                                 LIMIT 1''', (device_id,)).fetchone()
        if victim is None:
            return events, True
        snapshot = _page_snapshot(conn, victim['id'])
        session_like = {'id': victim['session_id'], 'viewer': victim['viewer'],
                        'title': victim['title'], 'zone': victim['zone']}
        _event(conn, device_id, now, 'cap', session_like, dict(victim), snapshot)
        conn.execute('DELETE FROM inspection_pages WHERE id=?', (victim['id'],))
        events.append({
            'reason': 'cap', 'inspection': victim['session_id'], 'viewer': victim['viewer'],
            'zone': victim['zone'], 'page_index': victim['page_index'],
            'slot_start': victim['slot_start'], 'slot_end': victim['slot_end'],
        })
    return events, False


def reclaim(conn, device_id, policy, now):
    """请求入口的统一回收：先 TTL，再上限。返回本次回收摘要。"""
    ttl_pages = purge_expired(conn, device_id, now)
    cap_events, saturated = enforce_cap(conn, device_id, policy, now)
    return {'ttl_reclaimed': ttl_pages, 'cap_reclaimed': len(cap_events),
            'cap_events': cap_events, 'saturated': saturated}


def ledger(conn, device, policy, now, event_limit=20):
    device_id = getattr(device, 'id', device)
    sessions = conn.execute('''SELECT * FROM inspection_sessions WHERE device=?
                                ORDER BY created_at DESC, rowid DESC''', (device_id,)).fetchall()
    committed = []
    for session in sessions:
        pages = conn.execute('''SELECT page_index, slot_start, slot_end, viewed_at,
                                       revision, zone_generation, hash
                                FROM inspection_pages WHERE inspection=?
                                ORDER BY page_index''', (session['id'],)).fetchall()
        committed.append({
            'id': session['id'], 'device': device_id, 'viewer': session['viewer'],
            'title': session['title'], 'zone': session['zone'], 'page_size': session['page_size'], 'status': session['status'],
            'pinned': bool(session['pinned']), 'created_at': session['created_at'],
            'expires_at': session['expires_at'], 'last_seen_at': session['last_seen_at'],
            'expired': now >= session['expires_at'],
            'pages': [dict(page) for page in pages],
            'page_count': len(pages),
        })
    events = conn.execute('''SELECT id, at, reason, inspection, viewer, zone, page_index,
                                    slot_start, slot_end, detail
                             FROM retention_events WHERE device=? ORDER BY rowid DESC LIMIT ?''',
                          (device_id, event_limit)).fetchall()
    total = page_count(conn, device_id)
    return {
        'policy': policy.describe(),
        'total_pages': total,
        'limit_pages': policy.max_pages,
        'remaining_pages': max(0, policy.max_pages - total),
        'session_count': len(committed),
        'committed': committed,
        'events': [dict(event, detail=json.loads(event['detail'])) for event in events],
    }
