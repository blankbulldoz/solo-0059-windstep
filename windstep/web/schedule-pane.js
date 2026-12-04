import { request } from './client.js';
import { node, tableRow } from './formatters.js';

const list = document.querySelector('#request-list');
const limit = document.querySelector('#search-limit');
const view = document.querySelector('#schedule-view');
const revision = document.querySelector('#schedule-revision');
const buttons = ['#schedule-run', '#schedule-example', '#schedule-replay']
  .map(selector => document.querySelector(selector));

const SAMPLE = [
  { id: 'long', blocks: 4, kind: 'critical', deadline: 2, zone: 3 },
  { id: 'small', blocks: 1, kind: 'background', deadline: 3 },
  { id: 'follow', blocks: 1, kind: 'background', deadline: 4, depends: ['small'] },
];

let latest = null;

export function bindSchedule(run, device, notice) {
  document.querySelector('#schedule-example').addEventListener('click', () => {
    list.value = JSON.stringify(SAMPLE, null, 2);
  });

  document.querySelector('#schedule-run').addEventListener('click', () => {
    run(async () => {
      const plan = await request(device(), 'schedule', { body: body() });
      latest = { request: body(), plan };
      render(plan, notice);
    });
  });

  document.querySelector('#schedule-replay').addEventListener('click', () => {
    if (!latest) {
      notice('先生成一份排程，再回放', true);
      return;
    }
    run(async () => {
      const body = { ...latest.request, token: latest.plan.token, schedule: latest.plan.schedule };
      const result = await request(device(), 'schedule-replay', { body });
      render(result, notice);
      notice(`回放通过：${result.schedule.length} 步，关键写 ${result.objective.critical_writes} 笔`);
    });
  });
}

function body() {
  let requests;
  try {
    requests = JSON.parse(list.value);
  } catch {
    throw new Error('待发清单不是有效 JSON');
  }
  return { requests, limit: Number(limit.value) };
}

function render(result, notice) {
  revision.textContent = `修订 ${result.revision}`;
  const title = node('strong',
    `关键写 ${result.objective.critical_writes} 笔 · 后台 ${result.objective.background_blocks} 块`);
  const parts = [title];
  if (result.potential) {
    const gap = node('p', `仍有改进空间：关键写 ${result.potential.critical_writes_gap} 笔，` +
      `后台 ${result.potential.background_blocks_gap} 块`, 'subtle');
    parts.push(gap);
    if (result.search.truncated) {
      parts.push(node('p', `搜索在 ${result.search.explored} 个节点提前停止，方案可回放；` +
        '放宽上限可继续比较。', 'subtle'));
    }
  }
  const table = node('table');
  const heading = node('tr');
  for (const label of ['步', '动作', '请求', '类别', '块数', '落址']) heading.append(node('th', label));
  const head = node('thead');
  head.append(heading);
  table.append(head);
  const replayed = node('tbody');
  for (const step of result.schedule) {
    const target = step.turn === 'close' ? `${step.zone} 区`
      : step.places.map(place => `${place.zone}:${place.slot}`).join(' ');
    replayed.append(tableRow([step.step, step.turn === 'close' ? '关闭' : '追加',
      step.request ?? '—', step.kind === 'critical' ? '关键写' : (step.kind ? '后台写' : '—'),
      step.blocks ?? '—', target]));
  }
  table.append(replayed);
  const wrap = node('div', undefined, 'table-wrap');
  wrap.append(table);
  parts.push(wrap);
  if (result.unmet?.length) {
    parts.push(node('strong', `未排入 ${result.unmet.length} 笔`));
    for (const item of result.unmet) {
      parts.push(node('p', `${item.id} · ${item.kind === 'critical' ? '关键写' : '后台写'} ` +
        `${item.blocks} 块 · 最迟第 ${item.deadline} 步`, 'subtle'));
    }
  }
  view.replaceChildren(...parts);
  view.hidden = false;
}

for (const button of buttons) button.type = 'button';
