"""异源顺序介质接管的端到端走查。

在独立临时目录启动真实 HTTP 服务，使用 examples/takeover 下的样本演示：
- 传输暂存期间已有设备照常提交普通写，新设备要等整份样本验证完成才可见；
- 坏样本（末条引用指向几何空档）与中断放弃后，设备列表和持久介质均无残留；
- 采集端只能从头重传；
- 服务重启后读回旧位置、写指针、区态以及重启前对旧设备的写入；
- 接管设备继续追加，并按风阶规则整理一个旧区。
"""
import argparse
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from windstep.protocol import PREFIX
from windstep.server import make_server

SAMPLE_DIR = Path(__file__).resolve().parent / 'takeover'
GEOMETRY = {'zones': 4, 'span': 6, 'capacity': 4, 'block_bytes': 4,
            'logical_blocks': 48, 'open_limit': 1, 'active_limit': 2}


def ensure(condition, evidence):
    if not condition:
        raise AssertionError(evidence)


class Client:
    def __init__(self, url):
        self.url = f'{url}{PREFIX}'

    def call(self, path, body=None, status=200):
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.url + path, data=data,
                          headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            result = json.load(response)
            ensure(response.status == status, (response.status, status, path, result))
        return result

    def devices(self):
        return self.call('/devices')['devices']

    def provision(self, name):
        return self.call('/devices', {'name': name, 'geometry': GEOMETRY}, status=201)

    def write(self, device, start, encoded, zone=None, status=200):
        body = {'start': start, 'hex': encoded}
        if zone is not None:
            body['zone'] = zone
        return self.call(f'/devices/{device}/append', body, status)

    def read(self, device, start, count):
        return self.call(f'/devices/{device}/read?start={start}&count={count}')

    def layout(self, device):
        return self.call(f'/devices/{device}/layout')

    def command(self, device, action, body=None, status=200):
        return self.call(f'/devices/{device}/{action}', body or {'zone': 0}, status)

    def plan(self, device, zone):
        return self.call(f'/devices/{device}/plan?zone={zone}')


def load_frames(name):
    lines = (SAMPLE_DIR / name).read_text(encoding='utf-8').splitlines()
    return [json.loads(line) for line in lines if line.strip()]


class Streamer:
    """模拟采集端：按帧发送，断了只能 begin 重新来一遍。"""

    def __init__(self, client, frames):
        self.client = client
        self.frames = frames

    def begin(self):
        body = {key: value for key, value in self.frames[0].items() if key != 'frame'}
        token = self.client.call('/takeover/begin', body, status=201)['token']
        return token

    def send(self, token, frame):
        kind = frame['frame']
        body = {'token': token, **{key: value for key, value in frame.items() if key != 'frame'}}
        return self.client.call(f'/takeover/{kind}', body)

    def run(self, stop_before=None):
        token = self.begin()
        for index, frame in enumerate(self.frames[1:], start=1):
            if stop_before is not None and index == stop_before:
                return token, index
            self.send(token, frame)
        return token, len(self.frames)

    def finish(self, token, status=201):
        return self.client.call('/takeover/finish', {'token': token}, status)

    def abort(self, token):
        return self.client.call('/takeover/abort', {'token': token})


@contextmanager
def serve(path):
    with make_server(path, 0) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.03})
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            worker.join()


def assert_clean(client, before_ids):
    devices = client.devices()
    ensure([item['id'] for item in devices] == before_ids, devices)
    return devices


def good_takeover(client, before_ids):
    """好样本：暂存期不可见、传输中旧设备可写、验证完成才出现。"""
    resident = client.provision('在役设备')
    frames = load_frames('legacy-good.ndjson')
    stream = Streamer(client, frames)
    token = stream.begin()
    # 只发了区头和部分块：设备列表仍只有在役设备。
    for frame in frames[1:8]:
        stream.send(token, frame)
    ensure([item['id'] for item in client.devices()] == [resident['id']], client.devices())
    # 传输期间已有设备成功提交普通写（全零块与空洞后续要能区分）。
    receipt = client.write(resident['id'], 0, '5afef00d00000000')
    ensure([block['physical'] for block in receipt['blocks']] == [0, 1], receipt)
    # 采集端断线后只能从头重传：新 begin 立即覆盖旧会话，旧 token 失效。
    token2 = stream.begin()
    stale = client.call('/takeover/block',
                        {'token': token, 'physical': 8, 'hex': '33330009'}, status=404)
    ensure(stale['code'] == 'takeover_session', stale)
    for frame in frames[1:]:
        stream.send(token2, frame)
    ensure([item['id'] for item in client.devices()] == [resident['id']], client.devices())
    taken = stream.finish(token2)
    ensure(taken['blocks'] == 7 and taken['references'] == 4 and taken['zones'] == 4, taken)
    ids = [item['id'] for item in client.devices()]
    ensure(ids == [taken['id'], resident['id']], ids)
    return taken['id'], resident['id']


def verify_import(client, device_id):
    """核对旧位置、当前引用、全零块/空洞、写指针和提前结束尾部。"""
    read = client.read(device_id, 0, 6)['blocks']
    pairs = [(block['logical'], block['hex'], None if block['location'] is None
              else block['location']['physical']) for block in read]
    ensure(pairs == [(0, 'a0000000', 12), (1, '21000001', 6), (2, '22000002', 7),
                     (3, '33330002', 2), (4, None, None), (5, None, None)], pairs)
    layout = client.layout(device_id)
    zones = {zone['zone']: zone for zone in layout['zones']}
    ensure(zones[0]['phase'] == 'finished' and zones[0]['pointer'] == 3
           and zones[0]['stranded'] == 1 and zones[0]['generation'] == 0, zones[0])
    ensure(zones[1]['phase'] == 'closed' and zones[1]['pointer'] == 3
           and zones[1]['generation'] == 1, zones[1])
    ensure(zones[2]['phase'] == 'open' and zones[2]['pointer'] == 1, zones[2])
    ensure(zones[3]['phase'] == 'empty' and zones[3]['pointer'] == 0, zones[3])
    ensure(layout['totals']['live'] == 4 and layout['totals']['stale'] == 3
           and layout['totals']['gap'] == 8 and layout['totals']['stranded'] == 1,
           layout['totals'])
    zone0 = client.call(f'/devices/{device_id}/zone?zone=0')
    claims = [block['logical'] for block in zone0['blocks']]
    ensure(claims == [None, None, 3], claims)
    return layout


def continue_and_clean(client, device_id):
    """接管后继续写：开放区续写、写满自动结束、复位旧区后再追加。"""
    first = client.write(device_id, 4, 'babe0001')['blocks'][0]
    ensure((first['zone'], first['slot'], first['physical']) == (2, 1, 13), first)
    # 区 2 只剩两槽，两块写满后自动结束。
    client.write(device_id, 5, 'babe0002babe0003')
    state = client.layout(device_id)
    ensure(state['zones'][2]['phase'] == 'finished' and state['zones'][2]['pointer'] == 4, state)
    # 释放区 1 中已被覆盖的逻辑 1、2；槽 2 的逻辑 3 副本本就是陈旧块。
    client.call(f'/devices/{device_id}/trim', {'start': 1, 'count': 2})
    client.command(device_id, 'reset', {'zone': 1})
    # 复位后的旧区以新代次承接追加。
    reopened = client.write(device_id, 7, 'c0de0001', zone=1)['blocks'][0]
    ensure((reopened['zone'], reopened['slot'], reopened['generation']) == (1, 0, 2), reopened)
    fresh = client.write(device_id, 8, 'c0de0002', zone=1)['blocks'][0]
    ensure((fresh['zone'], fresh['slot'], fresh['physical']) == (1, 1, 7), fresh)
    # 整理旧区 0：提前结束留下 1 个废弃尾槽，两份陈旧块之外只搬走逻辑 3。
    plan = client.plan(device_id, 0)
    ensure(plan['eligible'] and plan['live'] == 1 and plan['net_tail'] == 3, plan)
    ensure(plan['moves'][0]['to']['physical'] == 1 * 6 + 2, plan)
    applied = client.command(device_id, 'clean', {'zone': 0, 'token': plan['token']})
    ensure(applied['moved'] == 1 and applied['generation'] == 1, applied)
    after = client.layout(device_id)
    ensure(after['zones'][0]['generation'] == 1 and after['zones'][0]['pointer'] == 0
           and after['zones'][0]['phase'] == 'empty', after)
    read = client.read(device_id, 3, 1)['blocks'][0]
    ensure(read['hex'] == '33330002' and read['location']['physical'] == 8, read)
    return {'moved': applied['moved'], 'new_physical': read['location']['physical'],
            'generation': applied['generation']}


def bad_sample(client, before_ids):
    """坏样本直到最后一条引用才指到几何空档，finish 拒绝且无残留。"""
    frames = load_frames('legacy-bad.ndjson')
    stream = Streamer(client, frames)
    token, sent = stream.run()
    ensure(sent == len(frames), sent)
    refused = stream.finish(token, status=400)
    ensure(refused['code'] == 'sample_reference' and '空档' in refused['message'], refused)
    assert_clean(client, before_ids)
    # 会话已随失败丢弃，旧 token 不能重试，也不能补帧。
    ghost = client.call('/takeover/finish', {'token': token}, status=404)
    ensure(ghost['code'] == 'takeover_session', ghost)
    return refused


def interrupted_stream(client, before_ids):
    """中断传输：abort 放弃暂存，再从头完整重传一份好样本。"""
    frames = load_frames('legacy-good.ndjson')
    stream = Streamer(client, frames)
    token, index = stream.run(stop_before=10)
    ensure(index == 10, index)
    stream.abort(token)
    assert_clean(client, before_ids)
    ghost = client.call('/takeover/reference',
                        {'token': token, 'logical': 0, 'physical': 12}, status=404)
    ensure(ghost['code'] == 'takeover_session', ghost)
    token2, sent = stream.run()
    taken = stream.finish(token2)
    ensure(sent == len(frames) and taken['references'] == 4, taken)
    return taken['id']


def restart_check(state_path, taken_id, resident_id, cleaned):
    """重启服务：接管设备、旧设备写入、指针与区态全部读回。"""
    with serve(state_path) as url:
        client = Client(url)
        ids = [item['id'] for item in client.devices()]
        ensure(ids == [taken_id, resident_id], ids)
        read = client.read(taken_id, 0, 6)['blocks']
        expected_physical = 8 if cleaned else 2
        expected_generation = 1 if cleaned else 0
        ensure(read[3]['hex'] == '33330002'
               and read[3]['location']['physical'] == expected_physical, read)
        layout = client.layout(taken_id)
        ensure(layout['zones'][0]['generation'] == expected_generation
               and layout['zones'][2]['phase'] == ('finished' if cleaned else 'open')
               and layout['zones'][0]['phase'] == ('empty' if cleaned else 'finished'),
               layout)
        resident_read = client.read(resident_id, 0, 2)['blocks']
        expected_hex = ['5afef00d', '00000000'] if cleaned else [None, None]
        ensure([block['hex'] for block in resident_read] == expected_hex, resident_read)
        # 重启后仍可继续追加：好路径在役设备已有两块，坏路径从空设备首块开始。
        spot = client.write(resident_id, 2, '01020304')['blocks'][0]
        ensure(spot['physical'] == (2 if cleaned else 0), spot)
        journal = client.call(f'/devices/{taken_id}/journal?after=0&limit=5')
        ensure(journal['entries'][0]['command'] == 'takeover'
               and journal['entries'][0]['outcome'] == 'accepted', journal)


def run(workflow):
    with TemporaryDirectory(prefix='windstep-takeover-') as temp:
        state_path = Path(temp) / 'media.sqlite3'
        with serve(state_path) as url:
            client = Client(url)
            baseline = [item['id'] for item in client.devices()]
            ensure(baseline == [], baseline)
            if workflow == 'good':
                taken_id, resident_id = good_takeover(client, baseline)
                verify_import(client, taken_id)
                evidence = continue_and_clean(client, taken_id)
                restart_info = (taken_id, resident_id, True)
            elif workflow == 'bad':
                resident = client.provision('在役设备')
                bad_sample(client, [resident['id']])
                interrupted_id = interrupted_stream(client, [resident['id']])
                verify_import(client, interrupted_id)
                evidence = {'retried': True, 'device': interrupted_id}
                restart_info = (interrupted_id, resident['id'], False)
            else:
                raise ValueError(workflow)
        restart_check(state_path, *restart_info)
        # 介质文件里也不能残留失败/放弃会话对应的半成品设备。
        import sqlite3
        with sqlite3.connect(state_path) as conn:
            names = [row[0] for row in conn.execute('SELECT name FROM devices ORDER BY rowid')]
            ensure(all('坏样本' not in name for name in names), names)
        print(json.dumps({'workflow': workflow, 'reopened': True,
                          'observed': evidence, 'devices': names}, ensure_ascii=False))


WORKFLOWS = {'good': run, 'bad': run}


def main():
    parser = argparse.ArgumentParser(description='走查异源顺序介质接管流程')
    parser.add_argument('workflow', nargs='?', choices=WORKFLOWS, default='good')
    args = parser.parse_args()
    if args.workflow:
        run(args.workflow)


if __name__ == '__main__':
    main()
