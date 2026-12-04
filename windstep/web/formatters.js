export const phaseName = { empty: '空区', open: '开放', closed: '关闭', finished: '已结束' };
export const commandName = {
  provision: '创建设备', append: '追加写入', trim: '释放范围', close: '关闭区',
  finish: '结束区', reset: '复位区', clean: '执行整理', copy: '批量复制',
  clone: '批量复制', replicate: '批量复制',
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
