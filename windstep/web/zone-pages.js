import { request } from './client.js';
import { node, phaseName } from './formatters.js';

/**
 * 单区物理明细的实时分页。
 * 页是容量槽位上的固定窗口；位置按 设备+区 记忆，切区再回来仍停在原页。
 */
export function createZonePages({ run, device, zone }) {
  const tbody = document.querySelector('#zone-rows');
  const label = document.querySelector('#page-label');
  const prev = document.querySelector('#page-prev');
  const next = document.querySelector('#page-next');
  const sizeSelect = document.querySelector('#page-size');
  const inspectButton = document.querySelector('#page-inspect');

  let page = 0;
  let pageCount = 1;
  let size = Number(sizeSelect.value) || 8;
  const positions = new Map();

  function currentPage() {
    return page;
  }

  function currentSize() {
    return size;
  }

  function renderRow(block) {
    const row = node('tr');
    const address = node('td');
    address.append(node('span', `槽 ${block.slot}`, 'slot-no'),
      node('span', `物理 ${block.physical}`, 'physical-no'));
    const generation = node('td', `第 ${block.generation} 代`);
    const firstLogical = node('td', block.first_logical == null ? '—' : String(block.first_logical));
    let refCell;
    if (block.ref != null) {
      refCell = node('td', `逻辑 ${block.ref}`, 'ref-live');
    } else if (block.has_grain) {
      refCell = node('td', '陈旧 · 无引用', 'ref-stale');
    } else {
      refCell = node('td', '空槽', 'ref-empty');
    }
    const data = node('td');
    data.append(node('code', block.bytes ?? '—'));
    if (block.bytes && block.bytes.length > 32) data.firstChild.title = block.bytes;
    row.append(address, generation, firstLogical, refCell, data);
    return row;
  }

  async function load(target) {
    const id = device();
    const zoneIndex = zone();
    if (!id) return;
    const key = `${id}:${zoneIndex}`;
    if (Number.isInteger(target)) page = target;
    else page = positions.get(key) ?? 0;
    const data = await request(id, 'zone-page',
      { query: { zone: zoneIndex, page, size } });
    size = data.page_size;
    pageCount = data.page_count;
    page = data.page;
    positions.set(key, page);
    label.textContent = `第 ${page + 1} / ${pageCount} 页 · 槽 ${data.slot_start}–${data.slot_end - 1}` +
      ` · ${phaseName[data.zone.phase]} · 第 ${data.zone.generation} 代 · 指针 ${data.zone.pointer}`;
    prev.disabled = page <= 0;
    next.disabled = page >= pageCount - 1;
    inspectButton.disabled = false;
    tbody.replaceChildren(...data.blocks.map(renderRow));
    return data;
  }

  prev.addEventListener('click', () => {
    if (page > 0) run(() => load(page - 1));
  });
  next.addEventListener('click', () => {
    if (page < pageCount - 1) run(() => load(page + 1));
  });
  sizeSelect.addEventListener('change', () => {
    size = Number(sizeSelect.value);
    positions.delete(`${device()}:${zone()}`);
    run(() => load(0));
  });

  function setSize(value) {
    const next = Number(value);
    if (Number.isInteger(next) && next >= 1 && next <= 64) {
      size = next;
      if ([...sizeSelect.options].some(option => Number(option.value) === next)) {
        sizeSelect.value = String(next);
      }
      positions.delete(`${device()}:${zone()}`);
    }
  }

  return { load, currentPage, currentSize, setSize };
}
