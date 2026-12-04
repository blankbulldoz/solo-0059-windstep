import { request } from './client.js';
import { node } from './formatters.js';
import { bindGeometry } from './geometry-form.js';
import { renderOverview } from './media-map.js';
import { bindIO } from './block-io.js';
import { bindZone, renderZone } from './zone-tools.js';
import { CommandPane } from './log-pane.js';
import { bindSchedule } from './schedule-pane.js';

const workspace = document.querySelector('#workspace');
const setup = document.querySelector('#setup');
const picker = document.querySelector('#device');
const status = document.querySelector('#notice');
const pane = new CommandPane();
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
      try { await pane.next(id); } catch { /* Retain the original message. */ }
    }
  } finally {
    working = false;
    picker.disabled = !picker.value;
  }
}

async function selectZone(next, keepFocus = false) {
  const overview = await request(id, 'layout', { query: { zone: next } });
  zone = next;
  renderOverview(overview, zone, value => run(() => selectZone(value, true)), overview.detail);
  renderZone(overview.detail);
  if (keepFocus) document.querySelector(`[data-zone-choice="${zone}"]`)?.focus();
}

async function refresh() {
  await selectZone(zone);
  pane.reset();
  await pane.next(id);
}

async function pick(next) {
  id = next;
  zone = 0;
  document.querySelector('#io-result').hidden = true;
  workspace.hidden = !id;
  setup.hidden = Boolean(id);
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
pane.more.addEventListener('click', () => run(() => pane.next(id)));
bindGeometry(run, item => devices(item.id));
bindIO(run, () => id, refresh);
bindZone(run, () => id, () => zone, refresh, notice);
bindSchedule(run, () => id, notice);
run(() => devices());
