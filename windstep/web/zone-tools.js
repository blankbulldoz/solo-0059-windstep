import { request } from './client.js';
import { commandName, node, phaseName, tableRow } from './formatters.js';

const actions = document.querySelector('#zone-actions');
const planView = document.querySelector('#plan-view');

export function renderZone({ zone, blocks } = {}) {
  const title = document.querySelector('#zone-title');
  const summary = document.querySelector('#zone-summary');
  const table = document.querySelector('#zone-rows');
  planView.hidden = true;
  const retireView = document.querySelector('#retire-view');
  retireView.hidden = true;
  actions.hidden = !zone;
  title.textContent = zone ? `${zone.zone} 区 · ${phaseName[zone.phase]}${zone.retiring ? ' · 退役中' : ''}` : '区明细';
  summary.textContent = zone ? `第 ${zone.generation} 代 · 起址 ${zone.base} · 写指针 ${zone.pointer}` : '';
  const job = zone?.retirement;
  if (job) summary.textContent += ` · 退役游标 ${job.cursor}/${job.pointer} · 还要搬 ${job.remaining} · 已搬且已陈旧 ${job.stale_copies}${job.safe_to_reset ? ' · 已可安全复位' : ''}`;
  table.replaceChildren();
  if (!zone) return;
  actions.querySelector('[data-action="close"]').disabled = zone.phase !== 'open';
  actions.querySelector('[data-action="finish"]').disabled = !['open', 'closed'].includes(zone.phase);
  actions.querySelector('[data-action="reset"]').disabled = zone.phase === 'empty' || zone.live > 0;
  actions.querySelector('[data-action="plan"]').disabled = zone.phase === 'empty' || zone.retiring;
  actions.querySelector('[data-action="retire"]').disabled = zone.phase === 'empty';
  actions.querySelector('[data-action="release"]').disabled = !zone.retiring;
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
      } else if (action === 'retire') {
        const budget = Number(document.querySelector('#retire-budget').value);
        const result = await request(id, 'retire', { body: { zone, budget } });
        await refresh();
        retireView.hidden = false;
        retireView.replaceChildren(node('strong', result.completed
          ? `已搬 ${result.copied} 块 · 区已可安全复位并复位到第 ${result.generation} 代`
          : `本次搬 ${result.moved} 块 · 还要搬 ${result.remaining} · 已搬且已陈旧 ${result.stale_copies}${result.stopped ? ` · 已停下（${result.stopped}）` : ''}`));
        notice('推进退役完成');
      } else if (action === 'release') {
        await request(id, action, { body: { zone } });
        await refresh();
        notice('已退出退役');
      } else {
        await request(id, action, { body: { zone } });
        await refresh();
        notice(`${commandName[action]}完成`);
      }
    });
  });
}
