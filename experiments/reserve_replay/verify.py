"""把回放轨迹对账为机器可校验的不变量。

任何一条不成立都抛 AssertionError，runner 以非零码退出，
保证“可复跑依据”不会在回执与结论脱节时静默通过。
"""


def _check_replay(evidence, tag):
    replay = evidence['replay']
    # 1) 被挡 item 的拒绝码都必须有真实 409 append 回执；接受的 append 全为 200。
    refused_by_item = {}
    refused_append_count = 0
    for step in replay['steps']:
        if step['action'] != 'append':
            continue
        if step['status'] == 200:
            assert step['item_id'] in replay['accepted'], (tag, step['item_id'], '200 未登记放行')
        else:
            assert step['status'] == 409, (tag, step['item_id'], step['status'])
            refused_by_item.setdefault(step['item_id'], set()).add(step['receipt']['code'])
            refused_append_count += 1
    for blocked in replay['blocked']:
        if blocked['code'] == 'reserve_guarded':
            # 策略级挡停：没有 append 发出，但必须有 plan 观察回执取证。
            assert blocked['item'] not in refused_by_item, (tag, blocked['item'])
            assert any(step['item_id'] == blocked['item'] and step['action'] == 'plan'
                       for step in replay['steps']), (tag, blocked['item'], '缺 plan 取证')
        else:
            seen = refused_by_item.get(blocked['item'], set())
            assert blocked['code'] in seen, (tag, blocked, seen)
    # 2) 命令日志拒绝条数 == 所有写类命令（plan 是 GET 观察入口，除外）的实际拒绝数。
    #    reserve_guarded 取证只发 plan，不产生写命令拒令。
    write_actions = {'append', 'close', 'clean', 'trim', 'finish', 'reset'}
    refused_other = sum(1 for step in replay['steps']
                        if step['action'] in write_actions - {'append'} and step['status'] != 200)
    refused_writes = refused_append_count + refused_other
    assert evidence['journal_refused'] == refused_writes, (
        tag, evidence['journal_refused'], refused_writes)
    # 3) 搬运量 = clean 回执 moved 之和；净增尾 = 各次 clean 回执 net_tail 之和。
    assert replay['moved_total'] == sum(clean['moved'] for clean in replay['cleans']), tag
    assert replay['net_tail_total'] == sum(clean['net_tail'] for clean in replay['cleans']), tag
    # 4) 尾部账：结束 tail - 起始 tail = 整理净增尾 - 接受写入块数。
    written = sum(len(step['receipt']['blocks']) for step in replay['steps']
                  if step['action'] == 'append' and step['status'] == 200)
    tail_delta = evidence['end_totals']['tail'] - evidence['start_totals']['tail']
    assert tail_delta == replay['net_tail_total'] - written, (tag, tail_delta)
    return {
        'tag': tag,
        'accepted': len(replay['accepted']),
        'blocked': len(replay['blocked']),
        'cleans': len(replay['cleans']),
        'moved': replay['moved_total'],
        'net_tail': replay['net_tail_total'],
        'closes': replay['closes'],
        'written': written,
        'journal_refused': evidence['journal_refused'],
        'blocked_detail': [(b['item'], b['code']) for b in replay['blocked']],
        'cleans_detail': replay['cleans'],
    }


def reconcile(report):
    summaries = {'baseline': [], 'gates': []}
    for scenario in report['scenarios']:
        for rule in ('fixed', 'dynamic'):
            summaries['baseline'].append(_check_replay(
                scenario['rules'][rule], f"{scenario['board']}/{scenario['load']}/{rule}"))
    for gate in report['gate_checks']:
        for rule in ('fixed', 'dynamic'):
            summaries['gates'].append(_check_replay(
                gate['rules'][rule],
                f"swap {gate['board']}/{gate['load']}@{gate['point']}/{rule}"))
    _check_global_invariants(report)
    _check_gate_prefix_invariance(report)
    return summaries


def _step_sig(evidence):
    return [(step['item_id'], step['action'], step['status'], step['receipt'].get('code'))
            for step in evidence['replay']['steps']]


def _all_evidence(report):
    for scenario in report['scenarios']:
        for rule in ('fixed', 'dynamic'):
            yield f"{scenario['board']}/{scenario['load']}/{rule}", scenario['rules'][rule]
    for gate in report['gate_checks']:
        for rule in ('fixed', 'dynamic'):
            yield (f"swap {gate['board']}/{gate['load']}@{gate['point']}/{rule}",
                   gate['rules'][rule])


def _check_global_invariants(report):
    """跨全部回放的手册级断言：无 finish 脱困、close 恒成功、净尾公式、L1 恒挡。"""
    for tag, evidence in _all_evidence(report):
        for step in evidence['replay']['steps']:
            if step['action'] == 'finish':
                raise AssertionError(f'{tag}: 出现 finish，违反“不终止仍要写的区”约束')
            if step['action'] == 'close':
                assert step['status'] == 200 and '归还开放额度' in step['note'], (tag, step)
        for clean in evidence['replay']['cleans']:
            # 演练中被整理源区都是写满区（tail_before=0），net_tail = capacity - live。
            assert clean['net_tail'] == report['geometry']['capacity'] - clean['moved'], (tag, clean)
        if '/long/' in tag:
            l1 = [b['code'] for b in evidence['replay']['blocked'] if b['item'] == 'L1']
            assert l1 == ['no_tail'], (tag, l1, 'L1 的 pin 区连续尾约束应恒为 no_tail')


def _check_gate_prefix_invariance(report):
    """换写只允许改变被换那一笔及其后续：换写点之前的回执序列必须与基线逐拍一致。"""
    for gate in report['gate_checks']:
        base = next(s for s in report['scenarios']
                    if s['board'] == gate['board'] and s['load'] == gate['load'])
        point = gate['point']
        prefix_ids = {f'S{i + 1}' for i in range(point)} | {f'L{i + 1}' for i in range(point)}
        for rule in ('fixed', 'dynamic'):
            base_before = [sig for sig in _step_sig(base['rules'][rule]) if sig[0] in prefix_ids]
            swap_before = [sig for sig in _step_sig(gate['rules'][rule]) if sig[0] in prefix_ids]
            assert base_before == swap_before, (gate['board'], gate['load'], point, rule)
