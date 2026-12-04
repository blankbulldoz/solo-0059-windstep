from pathlib import Path
from urllib.parse import urlsplit
from .errors import Rejected


WEB = Path(__file__).resolve().parent / 'web'
ASSETS = {'/': ('index.html', 'text/html'), '/windstep.css': ('windstep.css', 'text/css')}
for stem in ('main', 'client', 'formatters', 'geometry-form', 'media-map', 'block-io', 'zone-tools',
             'log-pane', 'zone-pages', 'inspection-pane'):
    ASSETS[f'/{stem}.js'] = (f'{stem}.js', 'text/javascript')


def static_resource(target):
    asset = ASSETS.get(urlsplit(target).path)
    if asset is None:
        raise Rejected('route', '路径不存在', 404)
    name, mime = asset
    return mime + '; charset=utf-8', (WEB / name).read_bytes()
