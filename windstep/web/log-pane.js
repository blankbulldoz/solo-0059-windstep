import { request } from './client.js';
import { commandName, node } from './formatters.js';

export class CommandPane {
  constructor() {
    this.rows = document.querySelector('#log-rows');
    this.more = document.querySelector('#log-more');
    this.reset();
  }

  reset() {
    this.after = 0;
    this.rows.replaceChildren();
  }

  async next(device) {
    const page = await request(device, 'journal', { query: { after: this.after, limit: 20 } });
    this.after = page.next;
    for (const entry of page.entries) {
      const item = node('li');
      item.append(node('strong', `${entry.seq} · ${commandName[entry.command] || entry.command}`),
        node('span', ` · 修订 ${entry.revision} · ${entry.outcome === 'refused' ? entry.details.message : '已接受'}`));
      this.rows.append(item);
    }
    this.more.disabled = !page.more;
  }
}
