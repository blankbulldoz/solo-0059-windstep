from .errors import Rejected
from .inputs import integer, parameters
from .mapping import live_grains
from .zone_table import discard_slots, load_zones, save_zones


def select_zone(conn, device, raw):
    index = integer(raw['zone'], '区号', 0, device.geometry.zones - 1)
    return load_zones(conn, device)[index]


def close_zone(conn, device, raw):
    parameters(raw, ('zone',))
    zone = select_zone(conn, device, raw)
    zone.close()
    save_zones(conn, device, [zone])
    return {'zone': zone.index}, True


def finish_zone(conn, device, raw):
    parameters(raw, ('zone',))
    zone = select_zone(conn, device, raw)
    zone.finish()
    save_zones(conn, device, [zone])
    return {'zone': zone.index}, True


def reset_zone(conn, device, raw):
    parameters(raw, ('zone',))
    zone = select_zone(conn, device, raw)
    if live_grains(conn, device, zone):
        raise Rejected('live_data', '区仍有逻辑块引用，请先搬迁或释放')
    reset_media(conn, device, zone)
    return {'zone': zone.index, 'generation': zone.generation}, True


def reset_media(conn, device, zone):
    discard_slots(conn, device, zone)
    zone.reset()
    save_zones(conn, device, [zone])
