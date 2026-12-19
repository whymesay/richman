export const usd = (value: number | null) => value == null ? '未返回' : '$' + value.toFixed(6).replace(/0{1,4}$/, '');
