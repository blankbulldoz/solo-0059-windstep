from dataclasses import dataclass
from enum import StrEnum
from .errors import Rejected


class Phase(StrEnum):
    EMPTY = 'empty'
    OPEN = 'open'
    CLOSED = 'closed'
    FINISHED = 'finished'


@dataclass
class Zone:
    index: int
    generation: int = 0
    pointer: int = 0
    phase: Phase = Phase.EMPTY
    retiring: bool = False

    @property
    def active(self):
        return self.phase in (Phase.OPEN, Phase.CLOSED)

    @property
    def retired(self):
        return self.generation > 0

    def tail(self, geometry):
        return 0 if self.phase == Phase.FINISHED else geometry.capacity - self.pointer

    def take(self, geometry):
        self.phase = Phase.OPEN
        slot = self.pointer
        self.pointer += 1
        if self.pointer == geometry.capacity:
            self.phase = Phase.FINISHED
        return slot

    def close(self):
        if self.phase != Phase.OPEN:
            raise Rejected('zone_phase', '仅开放区可关闭')
        self.phase = Phase.CLOSED

    def finish(self):
        if not self.active:
            raise Rejected('zone_phase', '仅开放或关闭的区可结束')
        self.phase = Phase.FINISHED

    def reset(self):
        if self.phase == Phase.EMPTY:
            raise Rejected('zone_phase', '空区无需复位')
        self.generation += 1
        self.pointer = 0
        self.phase = Phase.EMPTY
        self.retiring = False
