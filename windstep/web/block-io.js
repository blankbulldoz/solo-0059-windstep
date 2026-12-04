import { request } from './client.js';
import { node } from './formatters.js';

export function bindIO(run, device, refresh) {
  const form = document.querySelector('#io-form');
  const panel = document.querySelector('#io-result');
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const action = event.submitter?.value || 'append';
    const start = Number(data.get('start'));
    const count = Number(data.get('count'));
    run(async () => {
      let result;
      let entries = [];
      let title;
      if (action === 'read') {
        result = await request(device(), action, { query: { start, count } });
        title = `修订 ${result.revision} · 读取 ${result.blocks.length} 块`;
        entries = result.blocks.map(block => `${block.logical} → ${block.hex ?? '空洞'}${block.location ? `（物理 ${block.location.physical}）` : ''}`);
      } else if (action === 'trim') {
        result = await request(device(), action, { body: { start, count } });
        title = `已释放 ${result.released.length} 个逻辑块`;
        entries = result.released.map(logical => `逻辑 ${logical}`);
      } else if (action === 'copy') {
        const destinations = (data.get('destinations') || '')
          .split(/[\s,，;；]+/).map(value => Number(value)).filter(Number.isInteger);
        if (!destinations.length) throw new Error('请填写至少一个复制目的起始块');
        result = await request(device(), action, { body: { start, count, destinations } });
        title = `已复制 ${result.copies} 段 / ${result.blocks} 块 · 共享物理块 ${result.physical_grains} 个 · 修订 ${result.revision}`;
        entries = result.items.map(item =>
          `目的 ${item.dest}（来源 ${item.source}）：共享 ${item.shared} 块，空洞 ${item.holes} 块，清除原目的 ${item.cleared} 块`);
      } else {
        const body = { start, hex: data.get('hex').replace(/\s+/g, '') };
        if (data.get('zone') !== '') body.zone = Number(data.get('zone'));
        result = await request(device(), action, { body });
        title = `已写入 ${result.blocks.length} 块 · 修订 ${result.revision}`;
        entries = result.blocks.map(block => `逻辑 ${block.logical} → 物理 ${block.physical}（${block.zone} 区，第 ${block.generation} 代）`);
      }
      const list = node('ul');
      list.append(...entries.map(text => node('li', text)));
      panel.replaceChildren(node('strong', title), list);
      panel.hidden = false;
      if (action !== 'read') await refresh();
    });
  });
}
