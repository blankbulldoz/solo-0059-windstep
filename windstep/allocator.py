from dataclasses import replace
from .errors import Rejected
from .locations import Location
from .zones import Phase


class Allocator:
    def __init__(self, geometry, zones, excluded=(), pinned=None, allow_retiring=False):
        self.geometry = geometry
        self.zones = [replace(zone) for zone in zones]
        self.excluded = set(excluded)
        self.pinned = pinned
        self.allow_retiring = allow_retiring

    def reserve(self, count):
        locations = []
        while len(locations) < count:
            zone = self._next_zone()
            locations.append(Location(zone.index, zone.generation, zone.take(self.geometry)))
        return locations

    def _next_zone(self):
        candidates = [zone for zone in self.zones if zone.index not in self.excluded
                      and (self.allow_retiring or not zone.retiring)
                      and (self.pinned is None or zone.index == self.pinned)
                      and zone.tail(self.geometry)]
        if not candidates:
            raise Rejected('no_tail', '选区内没有可追加尾部')
        for phase in (Phase.OPEN, Phase.CLOSED, Phase.EMPTY):
            group = [zone for zone in candidates if zone.phase == phase]
            if not group:
                continue
            if phase != Phase.OPEN and sum(zone.phase == Phase.OPEN for zone in self.zones) >= self.geometry.open_limit:
                raise Rejected('open_limit', '开放区额度已用尽，可先关闭开放区')
            if phase == Phase.EMPTY and sum(zone.active for zone in self.zones) >= self.geometry.active_limit:
                raise Rejected('active_limit', '活跃区额度已用尽，关闭区仍占活跃额度')
            return group[0]
        raise RuntimeError('unreachable zone phase')
