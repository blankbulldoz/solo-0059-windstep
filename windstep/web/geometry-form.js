import { request } from './client.js';

export function bindGeometry(run, onCreate) {
  document.querySelector('#geometry-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const name = form.get('name');
    form.delete('name');
    const geometry = Object.fromEntries(Array.from(form, ([key, value]) => [key, Number(value)]));
    run(async () => onCreate(await request(null, null, { body: { name, geometry } })));
  });
}
