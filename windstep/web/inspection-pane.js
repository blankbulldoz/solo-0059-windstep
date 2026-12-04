import { request } from './client.js';
import { node, phaseName } from './formatters.js';

const VIEWER_ID_KEY = 'windstep.viewer-id';
const VIEWER_NAME_KEY = 'windstep.viewer-name';
const VERDICT_ORDER = [
  'unchanged', 'reference_lost', 'reused_new_generation', 'reset_empty',
  'appended_same_generation', 'empty', 'reference_changed', 'content_changed',
  'grain_vanished', 'generation_regressed',
];
const STATUS_NAME = { active: '进行中', closed: '已结束', expired: '已过期' };

function stableViewerId() {
  let id = localStorage.getItem(VIEWER_ID_KEY);
  if (!id) {
    id = globalThis.crypto?.randomUUID?.().replace(/-/g, '')
      || Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join('');
    localStorage.setItem(VIEWER_ID_KEY, id);
  }
  return id;
}

function formatTime(epochSeconds) {
  return new Date(epochSeconds * 1000).toLocaleString('zh-CN', { hour12: false });
}

function formatTtl(seconds) {
  if (seconds >= 3600 && seconds % 3600 === 0) return `${seconds / 3600} 小时`;
  if (seconds >= 60 && seconds % 60 === 0) return `${seconds / 60} 分钟`;
  return `${seconds} 秒`;
}

function refCellValue(value, hasGrain) {
  if (value != null) return node('span', `逻辑 ${value}`, 'ref-live');
  if (hasGrain) return node('span', '陈旧 · 无引用', 'ref-stale');
  return node('span', '空槽', 'ref-empty');
}

export function createInspectionPane({ run, notice, device, zone, pages, onContinue }) {
  const list = document.querySelector('#inspection-list');
  const count = document.querySelector('#inspection-count');
  const retentionStatus = document.querySelector('#retention-status');
  const eventsBox = document.querySelector('#retention-events');
  const viewerInput = document.querySelector('#viewer-name');
  const startButton = document.querySelector('#start-inspection');
  const pagerStartButton = document.querySelector('#page-inspect');
  const refreshButton = document.querySelector('#inspection-refresh');
  const reviewTitle = document.querySelector('#review-title');
  const reviewMeta = document.querySelector('#review-meta');
  const reviewSummary = document.querySelector('#review-summary');
  const reviewRows = document.querySelector('#review-rows');
  const reviewActions = document.querySelector('#review-actions');
  const reviewBack = document.querySelector('#review-back');
  const reviewRefresh = document.querySelector('#review-refresh');

  const viewerId = stableViewerId();
  viewerInput.value = localStorage.getItem(VIEWER_NAME_KEY) || `值班员-${viewerId.slice(0, 4)}`;
  viewerInput.addEventListener('change', () => {
    localStorage.setItem(VIEWER_NAME_KEY, viewerInput.value.trim());
  });

  let selected = null; // { id, index } being reviewed
  let activeId = null; // 续查时向这张巡检单追加页
  const sessionsById = new Map();
  let inflight = false;

  function viewerName() {
    return viewerInput.value.trim() || `值班员-${viewerId.slice(0, 4)}`;
  }

  function setActive(id) {
    activeId = id;
  }

  function renderEvents(events) {
    eventsBox.replaceChildren(...events.map((event) => {
      const item = node('li');
      const where = event.page_index == null ? '整单' : `第 ${event.page_index + 1} 页`;
      const reason = event.reason === 'cap' ? '上限回收' : '过期回收';
      item.textContent = `${formatTime(event.at)} · ${reason} · ${event.viewer || '—'} · ` +
        `${event.zone == null ? '—' : `${event.zone} 区`} · ${where}`;
      return item;
    }));
  }

  function markChips() {
    for (const chip of list.querySelectorAll('.page-chip')) {
      const card = chip.closest('.insp-card');
      chip.setAttribute('aria-current',
        String((selected && card?.dataset.id === selected.id && Number(chip.dataset.page) === selected.index)
          || (activeId && card?.dataset.id === activeId && chip.classList.contains('active-target'))));
    }
  }

  function renderCard(session) {
    sessionsById.set(session.id, session);
    const card = node('li', undefined, `insp-card status-${session.status}`);
    card.dataset.id = session.id;
    if (session.id === activeId) card.classList.add('active-inspection');

    const head = node('div', undefined, 'insp-card-head');
    const titleButton = node('button', session.title || `巡检单 ${session.id.slice(0, 8)}`, 'insp-title');
    titleButton.type = 'button';
    titleButton.title = session.id;
    titleButton.addEventListener('click', () => {
      activeId = session.id;
      const last = session.pages[session.pages.length - 1];
      if (last) run(() => openPage(session.id, last.page_index));
      else reviewTitle.textContent = `${session.title || '巡检单'} · ${session.viewer} · ${session.zone} 区`;
      markChips();
    });
    const badge = node('span', STATUS_NAME[session.status] || session.status,
      `badge status-${session.status}`);
    const pin = node('button', session.pinned ? '★' : '☆', `pin-btn${session.pinned ? ' pinned' : ''}`);
    pin.type = 'button';
    pin.title = session.pinned ? '已置顶：不参与保留上限回收' : '置顶：保留上限回收时跳过此巡检';
    pin.setAttribute('aria-pressed', String(session.pinned));
    pin.disabled = session.status === 'expired';
    pin.addEventListener('click', () => run(async () => {
      await request(device(), `inspections/${session.id}/pin`,
        { body: { pinned: !session.pinned } });
      await refreshList();
      notice(`巡检 ${session.id.slice(0, 8)} 已${session.pinned ? '取消置顶' : '置顶承诺'}`);
    }));
    head.append(titleButton, badge, pin);

    const meta = node('div', undefined, 'insp-meta');
    meta.textContent = `${session.viewer} · ${session.zone} 区 · 每页 ${session.page_size} 槽 · ` +
      `到期 ${formatTime(session.expires_at)}${session.pinned ? ' · 已置顶' : ''}`;

    const chips = node('div', undefined, 'page-chips');
    if (!session.pages.length) {
      chips.append(node('span', session.status === 'expired' ? '快照已随过期回收' : '尚未冻结页', 'subtle'));
    }
    for (const page of session.pages) {
      const chip = node('button', `P${page.page_index + 1}`, 'page-chip');
      chip.type = 'button';
      chip.dataset.page = String(page.page_index);
      chip.title = `槽 ${page.slot_start}–${page.slot_end - 1} · 冻结于 ${formatTime(page.viewed_at)} · 修订 ${page.revision}`;
      chip.addEventListener('click', () => {
        activeId = session.id;
        run(() => openPage(session.id, page.page_index));
      });
      chips.append(chip);
    }

    const actions = node('div', undefined, 'insp-card-actions');
    if (session.status === 'active') {
      const continueButton = node('button', '继续续查（跳到下一页）', 'small-btn');
      continueButton.type = 'button';
      continueButton.addEventListener('click', () => run(() => onContinue?.(session)));
      const close = node('button', '结束巡检', 'small-btn');
      close.type = 'button';
      close.addEventListener('click', () => run(async () => {
        await request(device(), `inspections/${session.id}/close`, { body: {} });
        if (activeId === session.id) activeId = null;
        if (selected?.id === session.id) clearReview();
        await refreshList();
        notice(`巡检 ${session.id.slice(0, 8)} 已结束，已冻结页仍在保留期内可复核`);
      }));
      actions.append(continueButton, close);
    }
    card.append(head, meta, chips, actions);
    return card;
  }

  function renderReview(page) {
    selected = { id: page.inspection_id, index: page.page_index };
    reviewActions.hidden = false;
    reviewTitle.textContent = `${page.zone} 区 · ${page.viewer} 的巡检 · 第 ${page.page_index + 1} 页` +
      `（槽 ${page.slot_start}–${page.slot_end - 1}）`;
    reviewMeta.textContent = `冻结于 ${formatTime(page.captured_at)} · 当时介质修订 ${page.captured_revision} · ` +
      `快照第 ${page.captured_generation} 代 · 哈希 ${page.hash.slice(0, 12)} · 完整性${page.integrity === 'intact' ? '完好' : '异常'}　｜　` +
      `对照修订 ${page.revision} · 当前第 ${page.current_generation} 代（${phaseName[page.zone_phase]}）`;
    reviewSummary.replaceChildren(...VERDICT_ORDER
      .filter(code => page.summary[code])
      .map(code => node('span', `${page.slots.find(s => s.verdict === code)?.verdict_label || code} × ${page.summary[code]}`,
        `verdict-chip v-${code}`)));
    reviewRows.replaceChildren(...page.slots.map((slot) => {
      const row = node('tr', undefined, `verdict-row v-${slot.verdict}`);
      const address = node('td');
      address.append(node('span', `槽 ${slot.slot}`, 'slot-no'),
        node('span', `物理 ${slot.physical}`, 'physical-no'));
      const verdictCell = node('td');
      verdictCell.append(node('span', slot.verdict_label, `verdict-badge v-${slot.verdict}`));
      const snapGen = node('td', `第 ${slot.snapshot.generation} 代${slot.snapshot.has_grain ? '' : ' · 无块'}`);
      const snapBytes = node('td');
      snapBytes.append(node('code', slot.snapshot.bytes ?? '—'));
      const snapRef = node('td');
      snapRef.append(refCellValue(slot.snapshot.ref, slot.snapshot.has_grain));
      const curGen = node('td', `第 ${slot.current.generation} 代`);
      const curBytes = node('td');
      curBytes.append(node('code', slot.current.bytes ?? '—'));
      const curRef = node('td');
      curRef.append(refCellValue(slot.current.ref, slot.current.has_grain));
      row.append(address, verdictCell, snapGen, snapBytes, snapRef, curGen, curBytes, curRef);
      return row;
    }));
    markChips();
  }

  function clearReview() {
    selected = null;
    reviewActions.hidden = true;
    reviewTitle.textContent = '页复核';
    reviewMeta.textContent = '从左侧巡检单选择任一已冻结页，即可对照当时字节/引用与当前槽位状态。';
    reviewSummary.replaceChildren();
    reviewRows.replaceChildren();
    markChips();
  }

  async function openPage(id, index) {
    const result = await request(device(), `inspections/${id}/page`, { query: { index } });
    renderReview(result.page);
  }

  async function refreshList() {
    if (inflight) return;
    inflight = true;
    try {
      const data = await request(device(), 'inspections');
      const ret = data.retention;
      retentionStatus.textContent = `承诺页 ${ret.total_pages}/${ret.limit_pages}（尚余 ${ret.remaining_pages}）` +
        ` · 巡检单 ${ret.session_count} · 有效期 ${formatTtl(ret.policy.ttl_seconds)}`;
      count.textContent = `${data.inspections.length} 单`;
      sessionsById.clear();
      list.replaceChildren(...data.inspections.map(renderCard));
      renderEvents(data.events);
      if (selected) {
        try {
          const result = await request(device(), `inspections/${selected.id}/page`,
            { query: { index: selected.index } });
          renderReview(result.page);
        } catch {
          clearReview();
        }
      }
    } finally {
      inflight = false;
    }
  }

  async function createAndCapture() {
    const id = device();
    if (!id) return null;
    const created = await request(id, 'inspections', {
      body: { viewer: viewerName(), zone: zone(), page_size: pages.currentSize() },
    });
    const inspectionId = created.inspection.id;
    activeId = inspectionId;
    const recorded = await request(id, `inspections/${inspectionId}/page`,
      { body: { index: pages.currentPage() } });
    renderReview(recorded.page);
    await refreshList();
    notice(`新巡检 ${inspectionId.slice(0, 8)} 已冻结第 ${pages.currentPage() + 1} 页`);
    return inspectionId;
  }

  async function captureIntoActive() {
    const id = device();
    if (!id) return;
    const target = sessionsById.get(activeId);
    if (!target || target.status !== 'active' || target.device !== id || target.zone !== zone()) {
      return createAndCapture();
    }
    const index = pages.currentPage();
    const recorded = await request(id, `inspections/${activeId}/page`, { body: { index } });
    renderReview(recorded.page);
    await refreshList();
    notice(recorded.created
      ? `第 ${index + 1} 页已冻结进巡检 ${activeId.slice(0, 8)}（${target.viewer}）`
      : `第 ${index + 1} 页此前已冻结，已重开原快照对照`);
  }

  startButton.addEventListener('click', () => run(createAndCapture));
  pagerStartButton.addEventListener('click', () => run(captureIntoActive));
  refreshButton.addEventListener('click', () => run(refreshList));
  reviewBack.addEventListener('click', clearReview);
  reviewRefresh.addEventListener('click', () => run(async () => {
    if (selected) await openPage(selected.id, selected.index);
  }));

  // 后台持续覆盖/复位/重用时，静默轮询让复核结论与承诺台账保持新鲜。
  setInterval(() => {
    if (document.hidden || inflight || !device()) return;
    refreshList().catch(() => { /* 轮询失败保留上一次视图 */ });
  }, 8000);

  return {
    refresh: () => run(refreshList),
    reset() { activeId = null; sessionsById.clear(); clearReview(); },
    refreshQuiet: refreshList,
    setActive,
  };
}
