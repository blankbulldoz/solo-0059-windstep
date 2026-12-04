import { node, phaseName } from './formatters.js';

export function renderOverview(view, selected, onSelect, selectedView) {
  const { device, totals, zones } = view;
  const { geometry } = device;
  document.querySelector('#device-name').textContent = device.name;
  document.querySelector('#geometry-summary').textContent = `${geometry.zones} 区 · ${geometry.span} 槽跨度 · 每块 ${geometry.block_bytes} 字节`;
  document.querySelector('#revision').textContent = `介质修订 ${device.revision}`;
  const metrics = [
    ['有效物理块', totals.live], ['陈旧物理块', totals.stale], ['逻辑引用', totals.references],
    ['共享物理块', totals.shared], ['可追加槽', totals.tail],
    ['封闭尾部', totals.stranded], ['开放 / 活跃区', `${totals.open}/${geometry.open_limit} · ${totals.active}/${geometry.active_limit}`],
  ];
  const cards = metrics.map(([label, value]) => {
    const metric = node('div');
    metric.append(node('dt', label), node('dd', value));
    return metric;
  });
  document.querySelector('#counts').replaceChildren(...cards);
  const exact = selectedView?.revision === device.revision
    ? new Map(selectedView.blocks.map(block => [block.slot,
      (block.ref_count ?? (block.logical == null ? 0 : 1)) > 0]))
    : null;
  const rows = zones.map((zone) => {
    const row = node('button', undefined, 'zone-choice');
    row.type = 'button';
    row.dataset.zoneChoice = zone.zone;
    row.setAttribute('aria-pressed', String(zone.zone === selected));
    row.setAttribute('aria-label', `${zone.zone} 区，${phaseName[zone.phase]}，${zone.live} 有效，${zone.stale} 陈旧，可追加 ${zone.tail}`);
    const track = node('span', undefined, 'track');
    track.setAttribute('aria-hidden', 'true');
    track.title = zone.zone === selected && exact ? '按物理偏移排列' : '按类别显示槽位数量';
    for (let slot = 0; slot < geometry.span; slot++) {
      let category;
      if (slot >= geometry.capacity) category = 'gap';
      else if (slot >= zone.pointer) category = zone.tail ? 'tail' : 'stranded';
      else if (zone.zone === selected && exact) category = exact.get(slot) ? 'live' : 'stale';
      else category = slot < zone.live ? 'live' : 'stale';
      const pointer = slot === zone.pointer && zone.tail ? ' pointer' : '';
      track.append(node('i', undefined, category + pointer));
    }
    row.append(node('span', `${zone.zone} 区`, 'zone-label'), track, node('span', phaseName[zone.phase], 'zone-phase'));
    row.addEventListener('click', () => onSelect(zone.zone));
    return row;
  });
  document.querySelector('#zone-map').replaceChildren(...rows);
  const pinned = document.querySelector('#pinned-zone');
  const selection = pinned.value;
  pinned.replaceChildren(node('option', '自动选区'), ...zones.map(({ zone }) => {
    const option = node('option', `${zone} 区`);
    option.value = zone;
    return option;
  }));
  pinned.firstChild.value = '';
  if (zones.some(({ zone }) => String(zone) === selection)) pinned.value = selection;
}
