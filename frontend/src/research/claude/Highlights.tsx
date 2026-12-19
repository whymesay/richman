import type { Packet, PublicFact } from './contract';

type Highlight = [label: string, fact: PublicFact | undefined];
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
export const highlightAmount = (fact: PublicFact) => {
  const sign = fact.value > 0 && /变化|调整幅度|净买入|净持仓占比|同比增减|利差/.test(fact.label) ? '+' : '';
  if (fact.unit === 'USD') return number.format(fact.value / 1e8) + ' 亿美元';
  if (fact.unit === '百万美元') return sign + number.format(fact.value / 100) + ' 亿美元';
  return sign + number.format(fact.value) + (fact.unit === '%' ? '' : ' ') + fact.unit;
};

export function selectHighlights({ focus, facts }: Packet): Highlight[] {
  const find = (label: string, items = facts) => items.find(fact => fact.label === label);
  if (focus === 'reserves') return [
    ['准备金余额', find('银行准备金')], ['准备金周变化', find('银行准备金变化')],
    ['财政部账户周变化', find('财政部一般账户变化')],
  ];
  if (focus === 'curve') return [
    ['2 年期', find('美国2 年期国债收益率')], ['10 年期', find('美国10 年期国债收益率')], ['10 年减 2 年', find('美债期限利差')],
  ];
  if (focus === 'policyPath') return [
    ['随后名义变化', facts[9]], ['随后实际变化', facts[10]], ['随后补偿变化', facts[11]],
  ];
  if (focus === 'realRates') return [
    ['名义收益率', find('10 年期名义收益率')], ['实际收益率', find('10 年期实际收益率')],
    ['通胀补偿代理', find('10 年期通胀补偿代理')],
  ];
  if (focus === 'macroBrief') return [
    ['CPI 季调环比', find('美国 CPI 环比变化')], ['失业率环比', find('美国失业率环比变化')],
    ['实际利率变化', find('10 年期实际收益率变化')],
  ];
  if (focus === 'inflation') return [
    ['CPI 季调环比', find('美国 CPI 环比变化')], ['CPI 季调同比', find('美国 CPI 同比变化')], ['失业率', find('美国失业率')],
  ];
  if (focus === 'etf') return [
    ['净发行 · 季调年率', find('ETF 份额净发行')], ['股票净取得 · 季调年率', find('公司股票净取得')],
    ['债务证券净取得 · 季调年率', find('债务证券净取得')],
  ];
  if (focus === 'flows') return [
    ['长期证券净买入', find('美国长期证券合计 · 境外净买入')], ['国债净买入', find('美国中长期国债 · 境外净买入')],
    ['股票净买入', find('美国股票 · 境外净买入')],
  ];
  if (focus === 'positions') return [
    ['标普 · 资管净仓占比', find('标普 500 E-mini · 资管机构净持仓占比')],
    ['美债 · 资管净仓占比', find('美国 10 年期国债 · 资管机构净持仓占比')],
    ['比特币 · 资管净仓占比', find('比特币 · 资管机构净持仓占比')],
  ];
  if (focus === 'positionRates') return [
    ['10 年利率变化', find('10 年期收益率变化')], ['资管净仓变化', find('资管机构净持仓变化')],
    ['杠杆净仓变化', find('杠杆资金净持仓变化')],
  ];
  if (focus === 'policy') {
    const day = facts.find(f => f.source === 'treasury_fomc')?.filed;
    if (!day) return [];
    const current = facts.filter(f => f.date === day);
    return [
      ['目标区间调整', find('联邦基金目标区间调整幅度', current)],
      ['2 年期当日', find('2 年期收益率变化', current)], ['10 年期当日', find('10 年期收益率变化', current)],
    ];
  }
  if (focus === 'workingCapital') return facts.flatMap((row, i) => i % 14 === 6
    ? [[row.label.split(' · ')[0] + ' · 剔除两项', row] as Highlight] : []);
  if (focus === 'balance') return [
    ['营运资金', find('营运资金')], ['流动比率', find('流动比率')], ['负债占资产比重', find('负债占资产比重')],
  ];
  if (focus !== 'quality' && focus !== 'cash') return [];
  const latest = facts.reduce((day, f) => f.date > day ? f.date : day, '');
  const anchors = facts.filter(f => f.date === latest && f.label === (focus === 'quality' ? '营业收入' : '经营现金流'));
  const anchor = anchors.find(f => f.basis.includes('单季')) ?? anchors[0];
  if (!anchor) return [];
  const rows = facts.filter(f => f.date === latest && f.start === anchor.start && f.source === anchor.source &&
    f.filed === anchor.filed && f.url === anchor.url && f.basis === anchor.basis);
  const term = anchor.basis.includes('单季') ? '单季' : anchor.basis.includes('全年') ? '全年' : '累计';
  if (focus === 'quality') return [
    [term + '收入', anchor], [term + '毛利率', find('毛利率', rows)], [term + '净利润', find('净利润', rows)],
  ];
  if (anchor.source === 'nvidia_ir') return [
    ['单季经营现金流', anchor], ['购置含无形资产', find('购置固定资产和无形资产支出', rows)],
    ['公司口径自由现金流', facts.find(f => f.date === latest && f.label === '公司披露自由现金流' && f.url === anchor.url)],
  ];
  return [
    [term + '经营现金流', anchor], [term + '固定资产购置', find('购置固定资产支出', rows)],
    [term + '自由现金流', find('自由现金流（经营现金流减购置固定资产支出）', rows)],
  ];
}

export function Highlights({ packet }: { packet: Packet }) {
  const items = selectHighlights(packet);
  if (!items.some(([, f]) => !!f)) return null;
  return <div className="claude-highlights" role="group" aria-label="关键公开数据">
    {items.map(([title, value]) => {
      if (!value) return <div key={title}>{title}<strong>—</strong><small>无对应证据</small></div>;
      const ref = 'E' + (packet.facts.indexOf(value) + 1);
      const month = packet.focus === 'inflation' || packet.focus === 'flows' ||
        (packet.focus === 'macroBrief' && value.source.startsWith('fred:'));
      const stamp = month ? value.date.slice(0, 7) : value.date;
      return <a key={title} href={'#fact-' + ref}>
        {title}<strong>{highlightAmount(value)}</strong><small>{stamp} · {ref}</small>
      </a>;
    })}
  </div>;
}
