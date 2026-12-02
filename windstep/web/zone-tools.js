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
  for (const block of blocks) table.append(tableRow([block.physical, block.first_logical, block.logical ?? '陈旧', block.bytes]));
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
        for (const move of plan.moves) list.append(node('li', `逻辑 ${move.logical} → 物理 ${move.to.physical}`));
        const commit = node('button', '执行整理', 'primary');
        commit.type = 'button';
        commit.addEventListener('click', () => run(async () => {
          const result = await request(id, 'clean', { body: { zone, token: plan.token } });
          await refresh();
          notice(`已搬运 ${result.moved} 块，净可追加槽变化 ${result.net_tail}`);
        }));
        planView.replaceChildren(node('strong', `搬运 ${plan.live} 块 · 净可追加槽变化 ${plan.net_tail}`), list, commit);
      } else {
        await request(id, action, { body: { zone } });
        await refresh();
        notice(`${commandName[action]}完成`);
      }
    });
  });
}
