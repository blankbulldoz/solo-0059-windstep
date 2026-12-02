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
