const root = '/api/windstep/devices';

export async function request(device, action, { query, body } = {}) {
  const path = device ? `${root}/${device}/${action}` : root;
  const url = query ? `${path}?${new URLSearchParams(query)}` : path;
  const options = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error('无法连接设备服务');
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.message || '命令未完成');
  return result;
}
