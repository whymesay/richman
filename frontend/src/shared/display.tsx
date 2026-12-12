export function FixtureBadge() {
  return <span className="fixture-badge">本地样例</span>;
}

export function UtcTime({ value, seconds = false }: { value: string | null; seconds?: boolean }) {
  const date = value ? new Date(value) : null;
  if (!date || !Number.isFinite(date.getTime())) {
    return <span>暂无</span>;
  }

  const iso = date.toISOString();
  return <time className="market-time" dateTime={iso}>{iso.slice(0, 10)} <span className="market-time-clock">{iso.slice(11, seconds ? 19 : 16)} UTC</span></time>;
}

export function safeSourceUrl(value: string | null | undefined) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : null;
  } catch {
    return null;
  }
}
