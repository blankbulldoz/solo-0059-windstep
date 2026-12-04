"""旧模拟器顺序介质的流式接管。

采集端按顺序发送帧：begin 声明设备名与几何，随后逐区发送区态头，再按物理
地址递增发送已落盘块，最后发送逻辑地址到物理地址的当前引用。接管机只保留
一份暂存会话；整份样本验证通过前设备不可见，任一失败或放弃都不留残迹。
"""
from dataclasses import dataclass, field
import json
from threading import Lock
from uuid import uuid4

from .devices import Device
from .errors import Rejected
from .geometry import Geometry
from .inputs import integer, label, parameters
from .journal import record
from .transfer import HEX
from .zones import Phase


PHASE_VALUES = tuple(phase.value for phase in Phase)
ZONE_HEADER_KEYS = frozenset(('zone', 'generation', 'pointer', 'phase'))


@dataclass
class TakeoverSession:
    name: str
    geometry: Geometry
    headers: dict = field(default_factory=dict)
    blocks: dict = field(default_factory=dict)          # (zone, slot) -> bytes
    order: list = field(default_factory=list)           # 物理地址严格递增
    references: dict = field(default_factory=dict)      # logical -> physical
    frames: int = 0

    def summary(self):
        return {'name': self.name, 'geometry': self.geometry.describe(),
                'received': {'zones': len(self.headers), 'blocks': len(self.blocks),
                             'references': len(self.references), 'frames': self.frames}}

    def header(self, raw):
        parameters(raw, tuple(ZONE_HEADER_KEYS), ('token',))
        geometry = self.geometry
        zone = integer(raw['zone'], '区号', 0, geometry.zones - 1)
        generation = integer(raw['generation'], '区代次', 0, 2**63 - 1)
        pointer = integer(raw['pointer'], '写指针', 0, geometry.capacity)
        phase = raw['phase']
        if not isinstance(phase, str) or phase not in PHASE_VALUES:
            raise Rejected('sample_zone', f"区态须为 {','.join(PHASE_VALUES)}", 400)
        if phase == Phase.EMPTY and pointer != 0:
            raise Rejected('sample_zone', '空区写指针必须为零', 400)
        if zone in self.headers:
            raise Rejected('sample_zone', '同一区头重复发送', 400)
        self.headers[zone] = {'zone': zone, 'generation': generation,
                              'pointer': pointer, 'phase': phase}
        self._step()
        return self.summary()

    def block(self, raw):
        parameters(raw, ('token', 'physical', 'hex'))
        geometry = self.geometry
        physical = integer(raw['physical'], '物理地址', 0, geometry.zones * geometry.span - 1)
        unit = 2 * geometry.block_bytes
        encoded = raw['hex']
        if not isinstance(encoded, str) or not HEX.fullmatch(encoded) or len(encoded) != unit:
            raise Rejected('payload', f'块须为恰好 {unit} 位十六进制', 400)
        if self.order and physical <= self.order[-1]:
            raise Rejected('sample_order', '物理块须按地址严格递增发送', 400)
        zone, slot = divmod(physical, geometry.span)
        if slot >= geometry.capacity:
            raise Rejected('sample_block', f'物理地址 {physical} 落在几何空档', 400)
        key = (zone, slot)
        if key in self.blocks:
            raise Rejected('sample_order', '同一物理块重复发送', 400)
        self.blocks[key] = bytes.fromhex(encoded)
        self.order.append(physical)
        self._step()
        return self.summary()

    def reference(self, raw):
        parameters(raw, ('token', 'logical', 'physical'))
        geometry = self.geometry
        logical = integer(raw['logical'], '逻辑地址', 0, geometry.logical_blocks - 1)
        physical = integer(raw['physical'], '物理地址', 0, 2**63 - 1)
        if logical in self.references:
            raise Rejected('sample_reference', '同一逻辑地址只能给出一条当前引用', 400)
        self.references[logical] = physical
        self._step()
        return self.summary()

    def _step(self):
        self.frames += 1

    def _validate(self):
        geometry = self.geometry
        if set(self.headers) != set(range(geometry.zones)):
            raise Rejected('sample_zone', '区头未覆盖几何声明的全部区', 400)
        for zone, header in sorted(self.headers.items()):
            slots = {slot for (owner, slot) in self.blocks if owner == zone}
            if slots != set(range(header['pointer'])):
                raise Rejected('sample_block',
                               f"区 {zone} 的块须恰好填满槽位 0 到写指针 {header['pointer'] - 1}", 400)
        for logical, physical in sorted(self.references.items()):
            zone, slot = divmod(physical, geometry.span)
            if zone >= geometry.zones:
                raise Rejected('sample_reference', f'逻辑块 {logical} 引用越界物理地址 {physical}', 400)
            if slot >= geometry.capacity:
                raise Rejected('sample_reference',
                               f'逻辑块 {logical} 的引用 {physical} 落在几何空档', 400)
            if (zone, slot) not in self.blocks:
                raise Rejected('sample_reference',
                               f'逻辑块 {logical} 引用了未发送的物理块 {physical}', 400)

    def commit(self, conn):
        """在调用方的写事务内完成整体校验与落盘。"""
        self._validate()
        geometry = self.geometry
        device_id = uuid4().hex
        conn.execute('INSERT INTO devices(id, name, geometry) VALUES (?, ?, ?)',
                     (device_id, self.name, json.dumps(geometry.describe())))
        conn.executemany(
            'INSERT INTO zones VALUES (?, ?, ?, ?, ?)',
            ((device_id, zone, header['generation'], header['pointer'], header['phase'])
             for zone, header in sorted(self.headers.items())))
        current = {}
        for logical, physical in self.references.items():
            zone, slot = divmod(physical, geometry.span)
            current[(zone, slot)] = logical
        for (zone, slot), data in sorted(self.blocks.items()):
            generation = self.headers[zone]['generation']
            conn.execute('INSERT INTO grains VALUES (?, ?, ?, ?, ?, ?)',
                         (device_id, zone, generation, slot, current.get((zone, slot), -1), data))
        for logical, physical in sorted(self.references.items()):
            zone, slot = divmod(physical, geometry.span)
            conn.execute('INSERT INTO logical_map VALUES (?, ?, ?, ?, ?)',
                         (device_id, logical, zone, self.headers[zone]['generation'], slot))
        record(conn, Device(device_id, self.name, geometry, 0), 0, 'takeover', 'accepted',
               {'blocks': len(self.blocks), 'references': len(self.references),
                'zones': len(self.headers), 'frames': self.frames})
        return {'id': device_id, 'name': self.name, 'geometry': geometry.describe(),
                'revision': 0, 'blocks': len(self.blocks), 'references': len(self.references),
                'zones': len(self.headers)}


class TakeoverRegistry:
    """接管机只够容纳一份完整介质：全局至多一个暂存会话。"""

    def __init__(self):
        self._lock = Lock()
        self._token = None
        self._session = None

    def begin(self, raw):
        parameters(raw, ('name', 'geometry'))
        session = TakeoverSession(label(raw['name']), Geometry.parse(raw['geometry']))
        token = uuid4().hex
        with self._lock:
            self._token, self._session = token, session
        return {'token': token, **session.summary()}

    def header(self, raw):
        return self._use(raw, TakeoverSession.header)

    def block(self, raw):
        return self._use(raw, TakeoverSession.block)

    def reference(self, raw):
        return self._use(raw, TakeoverSession.reference)

    def finish(self, db, raw):
        parameters(raw, ('token',))
        session = self._take(raw['token'])
        try:
            with db.session(True) as conn:
                result = session.commit(conn)
        except BaseException:
            self._discard(raw['token'])
            raise
        self._discard(raw['token'])
        return result

    def abort(self, raw):
        parameters(raw, ('token',))
        self._take(raw['token'])
        self._discard(raw['token'])
        return {'aborted': True}

    def _use(self, raw, action):
        token = raw.get('token')
        with self._lock:
            if not isinstance(token, str) or self._token != token or self._session is None:
                raise Rejected('takeover_session', '接管会话不存在或已结束', 404)
            return action(self._session, raw)

    def _take(self, token):
        with self._lock:
            if not isinstance(token, str) or self._token != token or self._session is None:
                raise Rejected('takeover_session', '接管会话不存在或已结束', 404)
            return self._session

    def _discard(self, token):
        with self._lock:
            if self._token == token:
                self._token, self._session = None, None
