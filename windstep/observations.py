from .media_usage import usage
from .cleaning import preview
from .devices import get_device
from .errors import Rejected
from .inspection import inspect
from .inspection_api import live_zone_page
from .journal import page
from .logical_io import fetch
from .inputs import parameters


def observe(db, device_id, action, args):
    with db.session() as conn:
        device = get_device(conn, device_id)
        if action == 'layout':
            parameters(args, (), ('zone',))
            layout = usage(conn, device)
            if 'zone' in args:
                layout['detail'] = inspect(conn, device, args['zone'], layout)
            return layout
        if action == 'read':
            parameters(args, ('start', 'count'))
            return fetch(conn, device, args['start'], args['count'])
        if action == 'zone':
            parameters(args, ('zone',))
            return inspect(conn, device, args['zone'])
        if action == 'zone-page':
            parameters(args, (), ('zone', 'page', 'size'))
            return live_zone_page(conn, device, args)
        if action == 'plan':
            return preview(conn, device, args)
        if action == 'journal':
            parameters(args, (), ('after', 'limit'))
            return page(conn, device, args.get('after', 0), args.get('limit', 40))
        raise Rejected('route', '观察入口不存在', 404)
