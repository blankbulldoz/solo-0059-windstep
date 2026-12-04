"""风阶 HTTP 客户端：封装既有命令并原样保留回执。"""
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import json

from windstep.protocol import PREFIX
from windstep.server import make_server


@contextmanager
def windstep_server(state_path: Path):
    """在临时介质上启动真实风阶服务，结束后关闭。"""
    with make_server(state_path, 0) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.03})
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            worker.join()


class WindClient:
    """薄封装：每个方法对应风阶手册中的一个既有入口。"""

    def __init__(self, base_url: str, device_id: str | None = None):
        self.base_url = base_url
        self.device_id = device_id

    def _request(self, action: str = '', *, query: str = '', body=None):
        url = f'{self.base_url}{PREFIX}/devices'
        if self.device_id:
            url = f'{url}/{self.device_id}/{action}{query}'
        data = None if body is None else json.dumps(body).encode()
        request = Request(url, data=data, headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def provision(self, name: str, geometry: dict):
        status, payload = self._request(body={'name': name, 'geometry': geometry})
        assert status == 201, payload
        self.device_id = payload['id']
        return payload

    def append(self, start: int, hex_payload: str, zone: int | None = None):
        body = {'start': start, 'hex': hex_payload}
        if zone is not None:
            body['zone'] = zone
        return self._request('append', body=body)

    def trim(self, start: int, count: int):
        return self._request('trim', body={'start': start, 'count': count})

    def close(self, zone: int):
        return self._request('close', body={'zone': zone})

    def finish(self, zone: int):
        return self._request('finish', body={'zone': zone})

    def reset(self, zone: int):
        return self._request('reset', body={'zone': zone})

    def plan(self, zone: int):
        return self._request('plan', query=f'?zone={zone}')

    def clean(self, zone: int, token: str):
        return self._request('clean', body={'zone': zone, 'token': token})

    def layout(self, zone: int | None = None):
        query = f'?zone={zone}' if zone is not None else ''
        status, payload = self._request('layout', query=query)
        assert status == 200, payload
        return payload

    def journal(self, after: int = 0, limit: int = 100):
        status, payload = self._request('journal', query=f'?after={after}&limit={limit}')
        assert status == 200, payload
        return payload
