"""成批逻辑范围复制。

复制采用“物理块共享 + 写时复制”：

* 来源块已映射时，目的逻辑地址直接指向同一个物理 grain，不分配新槽、不写数据，
  因此盘面没有可追加槽时仍可复制，同一来源也能复制几十份；
* 来源块是空洞时，删除目的段对应地址的现有映射（复制来的空洞清掉原目的块）；
* 真正的全零块本身是有字节负载的 grain，共享后读回的仍是原始零字节，
  与 ``hex: null`` 的空洞保持可区分。

整批在设备级写事务内先快照全部来源的落点，再应用目的段；目的段彼此不得重叠，
但允许与来源段交叉覆盖，所以交叉覆盖时读到的是这批操作开始时的内容。
提交后每个逻辑地址仍可独立覆盖（追加写新 grain）或释放（删一条映射）。
"""
from .errors import Rejected
from .locations import Location
from .mapping import current_location, delete_logicals, locate_range, point_to

MAX_ITEMS = 256
MAX_TOTAL_BLOCKS = 4096

DEST_LIST_KEYS = ('destinations', 'dest_starts', 'targets', 'dests')
JOB_LIST_KEYS = ('copies', 'items', 'jobs')
DEST_ENTRY_KEYS = ('dest', 'destination', 'to')


class CopyItem:
    def __init__(self, src_start, count, dst_start):
        self.src_start = src_start
        self.count = count
        self.dst_start = dst_start

    @property
    def source_range(self):
        return range(self.src_start, self.src_start + self.count)

    @property
    def dest_range(self):
        return range(self.dst_start, self.dst_start + self.count)

    def describe(self):
        return {'source': self.src_start, 'dest': self.dst_start, 'count': self.count}


def _int(value, name):
    if type(value) is not int:
        raise Rejected('argument', f'{name}须为整数', 400)
    return value


def _interval(start, count, geometry, label):
    start = _int(start, f'{label}起始逻辑块')
    count = _int(count, f'{label}块数')
    scanned = geometry.range(start, count)
    return scanned.start, len(scanned)


def _dest_start(entry, source_count, geometry):
    if type(entry) is int:
        start, count = entry, source_count
    elif isinstance(entry, dict):
        if 'start' in entry:
            start = entry['start']
            count = entry.get('count', source_count)
        elif 'dest_start' in entry:
            start = entry['dest_start']
            count = entry.get('dest_count', source_count)
        else:
            raise Rejected('argument', '目的段须提供 start', 400)
        count = _int(count, '目的段块数')
        if count != source_count:
            raise Rejected('argument', '目的段长度须与来源段一致', 400)
    else:
        raise Rejected('argument', '目的起始块须为整数或 {start,count} 对象', 400)
    geometry.range(_int(start, '目的起始逻辑块'), count)
    return start


def _parse_job(job, geometry):
    if isinstance(job, (list, tuple)):
        if len(job) not in (3, 4):
            raise Rejected('argument', '复制任务数组须为 [来源起, 块数, 目的起]', 400)
        src_start = _int(job[0], '来源起始逻辑块')
        count = _int(job[1], '复制块数')
        dst_start = _int(job[2], '目的起始逻辑块')
        geometry.range(src_start, count)
        geometry.range(dst_start, count)
        return CopyItem(src_start, count, dst_start)
    if not isinstance(job, dict):
        raise Rejected('argument', '复制任务须为对象', 400)
    if 'source' in job:
        source = job['source']
        if not isinstance(source, dict):
            raise Rejected('argument', 'source 须为 {start,count} 对象', 400)
        src_start, count = _interval(source.get('start'), source.get('count'), geometry, '来源')
    elif 'source_start' in job or 'source_count' in job:
        src_start, count = _interval(job.get('source_start'), job.get('source_count'), geometry, '来源')
    else:
        src_start, count = _interval(job.get('start'), job.get('count'), geometry, '来源')
    dest_key = next((key for key in DEST_ENTRY_KEYS if key in job), None)
    if dest_key is not None:
        dest = job[dest_key]
        if isinstance(dest, dict):
            dst_start = _dest_start({'start': dest.get('start', dest.get('dest_start')),
                                     'count': dest.get('count', dest.get('dest_count', count))},
                                    count, geometry)
        else:
            dst_start = _dest_start(dest, count, geometry)
    elif 'dest_start' in job:
        dst_start = _dest_start({'start': job['dest_start'], 'count': job.get('dest_count', count)},
                                count, geometry)
    else:
        raise Rejected('argument', '复制任务缺少目的段（dest）', 400)
    return CopyItem(src_start, count, dst_start)


def parse_batch(raw, geometry):
    if not isinstance(raw, dict):
        raise Rejected('argument', '请求体须为 JSON 对象', 400)
    list_key = next((key for key in JOB_LIST_KEYS if key in raw), None)
    if list_key is not None:
        jobs = raw[list_key]
        if not isinstance(jobs, list) or not jobs:
            raise Rejected('argument', '复制任务列表须为非空数组', 400)
        if len(jobs) > MAX_ITEMS:
            raise Rejected('argument', f'单批最多 {MAX_ITEMS} 个目的段', 400)
        items = [_parse_job(job, geometry) for job in jobs]
    else:
        if 'source' in raw:
            source = raw['source']
            if not isinstance(source, dict):
                raise Rejected('argument', 'source 须为 {start,count} 对象', 400)
            src_start, count = _interval(source.get('start'), source.get('count'), geometry, '来源')
        elif 'source_start' in raw or 'source_count' in raw:
            src_start, count = _interval(raw.get('source_start'), raw.get('source_count'), geometry, '来源')
        else:
            src_start, count = _interval(raw.get('start'), raw.get('count'), geometry, '来源')
        dest_key = next((key for key in DEST_LIST_KEYS if key in raw), None)
        if dest_key is None:
            raise Rejected('argument', '缺少目的起始块列表（destinations）', 400)
        destinations = raw[dest_key]
        if not isinstance(destinations, list) or not destinations:
            raise Rejected('argument', '目的起始块列表须为非空数组', 400)
        if len(destinations) > MAX_ITEMS:
            raise Rejected('argument', f'单批最多 {MAX_ITEMS} 个目的段', 400)
        items = [CopyItem(src_start, count, _dest_start(entry, count, geometry))
                 for entry in destinations]
    total_blocks = sum(item.count for item in items)
    if total_blocks > MAX_TOTAL_BLOCKS:
        raise Rejected('argument', f'单批复制定逻辑块总数上限 {MAX_TOTAL_BLOCKS}', 400)
    _ensure_destinations_disjoint(items)
    return items


def _ensure_destinations_disjoint(items):
    intervals = sorted((item.dst_start, item.dst_start + item.count, index)
                       for index, item in enumerate(items))
    for previous, current in zip(intervals, intervals[1:]):
        if current[0] < previous[1]:
            raise Rejected('overlap',
                           f'目的段彼此重叠：目的起始 {previous[0]} 段与 {current[0]} 段', 400)


def _snapshot(conn, device, item):
    """按本批开始时的事务视图读取来源落点，物化为不可变元组。"""
    rows = locate_range(conn, device, item.source_range)
    snapshot = []
    for logical in item.source_range:
        row = rows.get(logical)
        snapshot.append(None if row is None
                        else (row['zone'], row['generation'], row['slot']))
    return snapshot


def copy_ranges(conn, device, raw):
    items = parse_batch(raw, device.geometry)
    # 先快照全部来源；之后即使目的段交叉覆盖来源，也不会读到本批中途的改写。
    snapshots = [_snapshot(conn, device, item) for item in items]

    receipts = []
    totals = {'copies': len(items), 'blocks': 0, 'linked': 0, 'same': 0,
              'holes': 0, 'cleared': 0, 'changed_blocks': 0}
    shared_grains = set()
    changed = False

    for item, snapshot in zip(items, snapshots, strict=True):
        hole_destinations = []
        block_entries = []
        item_shared = item_holes = item_cleared = 0
        for offset, source_location in enumerate(snapshot):
            source_logical = item.src_start + offset
            destination_logical = item.dst_start + offset
            if source_location is None:
                item_holes += 1
                totals['holes'] += 1
                hole_destinations.append(destination_logical)
                block_entries.append({'logical': destination_logical,
                                      'source_logical': source_logical,
                                      'kind': 'hole', 'physical': None})
                continue
            zone, generation, slot = source_location
            location = Location(zone, generation, slot)
            shared_grains.add(source_location)
            current = current_location(conn, device, destination_logical)
            if current == source_location:
                totals['same'] += 1
                kind = 'same'
            else:
                point_to(conn, device, destination_logical, location)
                totals['linked'] += 1
                totals['changed_blocks'] += 1
                changed = True
                kind = 'linked'
            item_shared += 1
            block_entries.append({'logical': destination_logical,
                                  'source_logical': source_logical,
                                  'kind': kind,
                                  'physical': location.describe(device.geometry)['physical'],
                                  'location': location.describe(device.geometry)})
        cleared = delete_logicals(conn, device, hole_destinations)
        if cleared:
            totals['cleared'] += len(cleared)
            item_cleared += len(cleared)
            changed = True
        for entry in block_entries:
            if entry['kind'] == 'hole':
                entry['cleared'] = entry['logical'] in cleared
        totals['blocks'] += item.count
        receipts.append({'source': item.src_start, 'dest': item.dst_start,
                         'count': item.count, 'shared': item_shared,
                         'holes': item_holes, 'cleared': item_cleared,
                         'blocks': block_entries})

    result = {
        'copies': totals['copies'],
        'blocks': totals['blocks'],
        'linked': totals['linked'],
        'same': totals['same'],
        'holes': totals['holes'],
        'cleared': totals['cleared'],
        'changed_blocks': totals['changed_blocks'],
        'physical_grains': len(shared_grains),
        'items': receipts,
    }
    return result, changed
