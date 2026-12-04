import { request } from './client.js';
import { node } from './formatters.js';
import { bindGeometry } from './geometry-form.js';
import { renderOverview } from './media-map.js';
import { bindIO } from './block-io.js';
import { bindZone, renderZone } from './zone-tools.js';
import { CommandPane } from './log-pane.js';
import { createZonePages } from './zone-pages.js';
import { createInspectionPane } from './inspection-pane.js';

const workspace = document.querySelector('#workspace');
const setup = document.querySelector('#setup');
const picker = document.querySelector('#device');
const status = document.querySelector('#notice');
const logPane = new CommandPane();
let id = '';
let zone = 0;
let working = false;

function notice(message, error = false) {
  status.hidden = !message;
  status.classList.toggle('error', error);
  status.textContent = message;
}

async function run(action) {
  if (working) return;
  working = true;
  picker.disabled = true;
  notice('');
  try {
    await action();
  } catch (error) {
    notice(error.message, true);
    if (id) {
      try { await logPane.next(id); } catch { /* Retain the original message. */ }
    }
  } finally {
    working = false;
    picker.disabled = !picker.value;
  }
}

const zonePages = createZonePages({
  run,
  device: () => id,
  zone: () => zone,
});

const inspections = createInspectionPane({
  run,
  notice,
  device: () => id,
  zone: () => zone,
  pages: zonePages,
  onContinue: async (session) => {
    zonePages.setSize(session.page_size);
    await selectZone(session.zone);
    const firstPage = await zonePages.load(0);
    const viewed = new Set(session.pages.map(page => page.page_index));
    let next = 0;
    while (viewed.has(next) && next < firstPage.page_count) next += 1;
    const target = Math.min(next, firstPage.page_count - 1);
    await zonePages.load(target);
    inspections.setActive(session.id);
    notice(`已切到 ${session.zone} 区第 ${target + 1} 页；点“记入当前巡检页”即可续冻到该巡检单`);
  },
});

async function selectZone(next, keepFocus = false) {
  const overview = await request(id, 'layout', { query: { zone: next } });
  zone = next;
  renderOverview(overview, zone, value => run(() => selectZone(value, true)), overview.detail);
  renderZone(overview.detail);
  await zonePages.load();
  if (keepFocus) document.querySelector(`[data-zone-choice="${zone}"]`)?.focus();
}

async function refresh() {
  await selectZone(zone);
  logPane.reset();
  await logPane.next(id);
  inspections.refreshQuiet().catch(() => { /* 巡检台账失败不阻断介质刷新 */ });
}

async function pick(next) {
  id = next;
  zone = 0;
  document.querySelector('#io-result').hidden = true;
  workspace.hidden = !id;
  setup.hidden = Boolean(id);
  inspections.reset();
  if (id) await refresh();
}

async function devices(preferred) {
  const result = await request();
  picker.replaceChildren(...result.devices.map(item => {
    const option = node('option', item.name);
    option.value = item.id;
    return option;
  }));
  const next = preferred || result.devices[0]?.id || '';
  picker.value = next;
  await pick(next);
}

picker.addEventListener('change', () => run(() => pick(picker.value)));
document.querySelector('#new-device').addEventListener('click', () => { setup.hidden = !setup.hidden && Boolean(id); });
document.querySelector('#refresh').addEventListener('click', () => run(refresh));
document.querySelector('#log-more').addEventListener('click', () => run(() => logPane.next(id)));
bindGeometry(run, item => devices(item.id));
bindIO(run, () => id, refresh);
bindZone(run, () => id, () => zone, refresh, notice);
run(() => devices());
