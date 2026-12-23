export function downloadText(name: string, lines: string[]) {
  const url = URL.createObjectURL(new Blob(['\ufeff', lines.join('\r\n')], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'richman-' + name.replace(/[^\w.-]+/g, '-') + '.txt';
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
}
