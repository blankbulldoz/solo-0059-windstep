from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Location:
    zone: int
    generation: int
    slot: int

    def describe(self, geometry):
        return {**asdict(self), 'physical': geometry.address(self.zone, self.slot)}
