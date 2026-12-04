import { request } from './client.js';
import { node } from './formatters.js';

function clock(epochSeconds) {
  return new Date(epochSeconds * 1000).toLocaleTimeString('zh-CN', { hour12: false });
}

function renderCredentialRows(statePanel, credentials) {
  const box = node('div', '', 'cred-list');
  if (!credentials.length) {
    box.append(node('p', '本工作区还没有读时凭据。'));
    return box;
  }
  for (const credential of credentials) {
    const row = node('div', '', `cred-row${credential.expired ? ' expired' : ''}`);
    row.append(
      node('code', `${credential.id.slice(0, 8)}…`),
      node('span', `范围 ${credential.start}–${credential.start + credential.count - 1}（${credential.count} 块）`),
      node('span', credential.expired
        ? `已过期（${clock(credential.expires_at)}）`
        : `剩余 ${credential.remaining_seconds} 秒 · ${clock(credential.expires_at)} 到期`),
      node('span', `条件释放评估 ${credential.evaluations} 次`),
    );
    box.append(row);
  }
  return box;
}

function renderWorkloadCards(workloadState) {
  const grid = node('div', '', 'workload-grid');
  for (const workload of workloadState.workloads) {
    const card = node('div', '', 'workload-card');
    card.append(
      node('strong', `${workload.addresses} 个地址 · ${workload.event_records} 条判定事件`),
      node('span', `${workload.class}：${workload.definition}`),
    );
    grid.append(card);
  }
  return grid;
}

export function bindHandover(run, device, refresh) {
  const form = document.querySelector('#handover-form');
  const credentialInput = document.querySelector('#credential-id');
  const resultPanel = document.querySelector('#handover-result');
  const statePanel = document.querySelector('#handover-state-view');
  const stateButton = document.querySelector('#handover-state-btn');

  function showResult(title, extras = []) {
    resultPanel.replaceChildren(node('strong', title), ...extras);
    resultPanel.hidden = false;
  }

  async function showState() {
    const state = await request(device(), 'release-state');
    const guard = state.state;
    statePanel.replaceChildren(
      node('h3', `冲突判定状态：身份行 ${guard.identity_rows} · 事件账本 ${guard.event_records}`
        + `（客户写入 ${guard.write_events} / 客户释放 ${guard.release_events}）`),
      renderCredentialRows(statePanel, state.credentials),
      renderWorkloadCards(guard),
      node('p', `凭据快照共 ${guard.credentials.snapshot_entries} 个地址条目、${guard.credentials.rows} 份凭据。`),
    );
    statePanel.hidden = false;
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const action = event.submitter?.value || 'issue';
    const data = new FormData(form);
    const start = Number(data.get('start'));
    const count = Number(data.get('count'));
    run(async () => {
      if (action === 'issue') {
        const ttl = Number(data.get('ttl'));
        const result = await request(device(), 'read-credential', { body: { start, count, ttl } });
        credentialInput.value = result.credential.id;
        const credential = result.credential;
        const list = node('ul');
        for (const block of result.blocks) {
          list.append(node('li', `${block.logical} → ${block.hex ?? '空洞'}`));
        }
        showResult(`读时凭据 ${credential.id.slice(0, 8)}… 已签发 · ${credential.remaining_seconds} 秒后过期（${clock(credential.expires_at)}）`,
          [list]);
        await showState();
      } else {
        const credential = credentialInput.value.trim();
        if (!credential) throw new Error('请先签发或填入读时凭据 ID');
        const result = await request(device(), 'conditional-release', { body: { credential } });
        const summary = result.summary;
        const segmentList = node('ul');
        for (const segment of result.conflict_segments) {
          const detail = segment.addresses
            .map(logical => `${logical}［${segment.reasons[String(logical)].join('、')}］`)
            .join(' ');
          segmentList.append(node('li', `连续冲突段 ${segment.start}–${segment.end}（${segment.count} 块）：${detail}`));
        }
        showResult(`条件释放：无变更 ${summary.clean} · 实际释放 ${summary.released} · 冲突地址 ${summary.conflict_addresses} 合并为 ${summary.conflict_segments} 段`,
          [
            node('p', `已释放地址：${result.released.join(', ') || '（无）'}`),
            segmentList,
            node('p', '请按冲突段重新读取，再用上方“释放范围”逐段处理。'),
          ]);
        await refresh();
        await showState();
      }
    });
  });

  stateButton.addEventListener('click', () => run(showState));
}
