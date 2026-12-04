import { request } from './client.js';
import { node } from './formatters.js';

export function bindSweep(run, device, refresh, notice) {
  const form = document.querySelector('#sweep-form');
  const panel = document.querySelector('#sweep-result');
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const zones = data.get('zones').split(',').map(part => part.trim()).filter(part => part !== '').map(Number);
    const budget = Number(data.get('budget'));
    const target = Number(data.get('target'));
    run(async () => {
      const plan = await request(device(), 'sweep', { query: { zones: zones.join(','), budget, target } });
      const title = plan.eligible
        ? `可达目标 · 次序 ${plan.order.join(' → ')} · 搬运 ${plan.moved} 块 · 净增 ${plan.net_tail} 槽`
        : `达不到目标 · ${plan.blocked.message}；可按次序 ${plan.order.join(' → ') || '（无）'} 净增 ${plan.net_tail} 槽`;
      const list = node('ol');
      for (const step of plan.steps) {
        for (const move of step.moves) {
          list.append(node('li', `整理 ${step.zone} 区：逻辑 ${move.logical} → 物理 ${move.to.physical}（${move.to.zone} 区，第 ${move.to.generation} 代）`));
        }
      }
      if (!plan.steps.length) list.append(node('li', '当前没有可安全整理的候选区'));
      const commit = node('button', plan.eligible ? '执行窗口整理' : `按可达部分执行（净增 ${plan.net_tail} 槽）`, 'primary');
      commit.type = 'button';
      commit.addEventListener('click', () => run(async () => {
        const result = await request(device(), 'sweep', { body: { zones, budget, target, token: plan.token } });
        await refresh();
        notice(`已整理 ${result.cleaned.length} 区，搬运 ${result.moved} 块，净可追加槽增加 ${result.net_tail}`);
      }));
      panel.replaceChildren(node('strong', title), list, commit);
      panel.hidden = false;
    });
  });
}
