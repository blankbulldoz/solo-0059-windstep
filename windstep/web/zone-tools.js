import { request } from './client.js';
import { commandName, node, phaseName, tableRow } from './formatters.js';

const actions = document.querySelector('#zone-actions');
const planView = document.querySelector('#plan-view');

export function renderZone({ zone, blocks } = {}) {
  const title = document.querySelector('#zone-title');
  const summary = document.querySelector('#zone-summary');
  const table = document.querySelector('#zone-rows');
  planView.hidden = true;
  actions.hidden = !zone;
  title.textContent = zone ? `${zone.zone} 区 · ${phaseName[zone.phase]}` : '区明细';
  summary.textContent = zone ? `第 ${zone.generation} 代 · 起址 ${zone.base} · 写指针 ${zone.pointer}` : '';
  table.replaceChildren();
  if (!zone) return;
  actions.querySelector('[data-action="close"]').disabled = zone.phase !== 'open';
  actions.querySelector('[data-action="finish"]').disabled = !['open', 'closed'].includes(zone.phase);
  actions.querySelector('[data-action="reset"]').disabled = zone.phase === 'empty' || zone.live > 0;
  actions.querySelector('[data-action="plan"]').disabled = zone.phase === 'empty';
  if (!blocks.length) table.append(tableRow(['—', '—', '—', '区内尚无写入']));
  else {
    // 复制共享后同一个物理槽会被多个逻辑地址引用；按槽聚合成一行，引用列列出全部地址。
    const bySlot = new Map();
    for (const block of blocks) {
      if (!bySlot.has(block.slot)) bySlot.set(block.slot, block);
    }
    for (const block of [...bySlot.values()].sort((a, b) => a.slot - b.slot)) {
      const refs = block.references ?? (block.logical == null ? [] : [block.logical]);
      const refText = refs.length
        ? (refs.length > 1 ? `${refs.join(', ')}（${refs.length} 个地址）` : String(refs[0]))
        : '陈旧';
      table.append(tableRow([block.physical, block.first_logical, refText, block.bytes]));
    }
  }
}

export function bindZone(run, device, selected, refresh, notice) {
  actions.addEventListener('click', (event) => {
    const action = event.target.closest('button')?.dataset.action;
    if (!action) return;
    run(async () => {
      const id = device();
      const zone = selected();
      if (action === 'plan') {
        const plan = await request(id, 'plan', { query: { zone } });
        planView.hidden = false;
        if (!plan.eligible) {
          planView.replaceChildren(node('strong', '当前无法整理'), node('p', plan.blocked.message));
          return;
        }
        const list = node('ol');
        for (const move of plan.moves) {
          const logicals = move.logicals ?? [move.logical];
          list.append(node('li', `槽 ${move.from_slot} → 物理 ${move.to.physical}：`
            + `实际写 1 个物理块，改指 ${move.references ?? logicals.length} 个地址（逻辑 ${logicals.join(', ')}）`));
        }
        const commit = node('button', '执行整理', 'primary');
        commit.type = 'button';
        commit.addEventListener('click', () => run(async () => {
          const result = await request(id, 'clean', { body: { zone, token: plan.token } });
          await refresh();
          notice(`已写 ${result.physical_written ?? result.moved} 个物理块、改指 ${result.references ?? result.moved} 个引用，净可追加槽变化 ${result.net_tail}`);
        }));
        planView.replaceChildren(node('strong', `搬运 ${plan.live} 个物理块（${plan.references ?? plan.live} 个逻辑引用）· 净可追加槽变化 ${plan.net_tail}`), list, commit);
      } else {
        await request(id, action, { body: { zone } });
        await refresh();
        notice(`${commandName[action]}完成`);
      }
    });
  });
}
