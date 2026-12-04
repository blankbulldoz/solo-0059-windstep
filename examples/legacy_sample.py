"""旧模拟器顺序介质样本构建器。

样本是按采集顺序排列的 JSON 行：begin 帧、逐区区头、按物理地址递增的块帧、
按逻辑地址递增的引用帧。好样本接管后仍可追加与整理；坏样本直到最后一条引用
才指向几何空档（span-capacity 区域）。
"""
import argparse
import json
from pathlib import Path

GEOMETRY = {'zones': 4, 'span': 6, 'capacity': 4, 'block_bytes': 4,
            'logical_blocks': 48, 'open_limit': 1, 'active_limit': 2}


def begin_frame(name):
    return {'frame': 'begin', 'name': name, 'geometry': GEOMETRY}


def header_frame(zone, generation, pointer, phase):
    return {'frame': 'header', 'zone': zone, 'generation': generation,
            'pointer': pointer, 'phase': phase}


def block_frame(zone, slot, payload):
    physical = zone * GEOMETRY['span'] + slot
    return {'frame': 'block', 'physical': physical, 'hex': payload.hex()}


def reference_frame(logical, physical):
    return {'frame': 'reference', 'logical': logical, 'physical': physical}


def good_frames(name='旧顺序介质-好样本'):
    """覆盖：提前结束尾部、覆盖留下的陈旧块、当前引用指向较早块、全零块。"""
    frames = [begin_frame(name)]
    # 区 0：提前结束，写指针 3（尾部 1 槽原样保留）；逻辑 3 有两份旧块，当前引用
    # 指向较早的槽 2；槽 1 是真实全零块。
    frames.append(header_frame(0, 0, 3, 'finished'))
    frames.append(block_frame(0, 0, bytes.fromhex('10000001')))
    frames.append(block_frame(0, 1, bytes.fromhex('00000000')))
    frames.append(block_frame(0, 2, bytes.fromhex('33330002')))
    # 区 1：关闭区，代次 1，写指针 3；槽 2 是逻辑 3 更晚的一份（陈旧）。
    frames.append(header_frame(1, 1, 3, 'closed'))
    frames.append(block_frame(1, 0, bytes.fromhex('21000001')))
    frames.append(block_frame(1, 1, bytes.fromhex('22000002')))
    frames.append(block_frame(1, 2, bytes.fromhex('33330009')))
    # 区 2：开放区，写指针 1，逻辑 0 的当前版本。
    frames.append(header_frame(2, 0, 1, 'open'))
    frames.append(block_frame(2, 0, bytes.fromhex('a0000000')))
    # 区 3：空区。
    frames.append(header_frame(3, 0, 0, 'empty'))
    # 当前逻辑引用；逻辑 3 指向区 0 的较早块（物理 2）而非区 1 的新块（物理 8）。
    frames.append(reference_frame(0, 2 * 6 + 0))
    frames.append(reference_frame(1, 1 * 6 + 0))
    frames.append(reference_frame(2, 1 * 6 + 1))
    frames.append(reference_frame(3, 0 * 6 + 2))
    return frames


def bad_frames(name='旧顺序介质-空档坏样本'):
    """前半段与好样本相同，最后一条引用改指区 3 的几何空档（物理 22）。"""
    frames = good_frames(name)
    frames[-1] = reference_frame(3, 3 * GEOMETRY['span'] + GEOMETRY['capacity'] + 1)
    return frames


def write_lines(path, frames):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        for frame in frames:
            handle.write(json.dumps(frame, ensure_ascii=False) + '\n')
    return path


def main():
    parser = argparse.ArgumentParser(description='生成旧模拟器顺序介质接管样本')
    parser.add_argument('out', nargs='?', default=Path(__file__).resolve().parent / 'takeover',
                        type=Path, help='样本输出目录')
    args = parser.parse_args()
    good = write_lines(args.out / 'legacy-good.ndjson', good_frames())
    bad = write_lines(args.out / 'legacy-bad.ndjson', bad_frames())
    print(json.dumps({'good': str(good), 'bad': str(bad),
                      'good_frames': len(good_frames()), 'bad_frames': len(bad_frames())},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
