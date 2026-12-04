export const phaseName = { empty: '空区', open: '开放', closed: '关闭', finished: '已结束' };
export const commandName = {
  provision: '创建设备', append: '追加写入', trim: '释放范围', close: '关闭区',
  finish: '结束区', reset: '复位区', clean: '执行整理',
  'read-credential': '签发读时凭据', 'read-lease': '签发读时凭据',
  'conditional-release': '条件释放', 'conditional-trim': '条件释放', 'guarded-trim': '条件释放',
};

export function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

export function tableRow(values) {
  const row = node('tr');
  for (const value of values) row.append(node('td', value));
  return row;
}
