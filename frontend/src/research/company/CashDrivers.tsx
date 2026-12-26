import { delta } from './common';

function driver(operating: number, purchases: number, change: number, label: string) {
  if (operating > 0 && change < 0) return '新增' + label + '超过新增经营现金流。';
  if (operating < 0 && change > 0) return label + '降幅更大，抵消了经营现金流的减少。';
  if (operating < 0 && purchases > 0) return '经营现金流减少和' + label + '增加同时压低了自由现金流。';
  if (operating > 0 && purchases < 0) return '经营现金流增加和' + label + '减少同时推高了自由现金流。';
  return '';
}

export function CashDrivers({ operating, purchases, change, productive }: {
  operating: number | null; purchases: number | null; change: number | null; productive: boolean;
}) {
  if (operating == null || purchases == null || change == null) return null;
  const label = productive ? '生产性资产购置支出' : '资本开支';
  return <p className="op-split">
    经营现金流同比 <b>{delta(operating, '')}</b>，{label}同比 <b>{delta(purchases, '')}</b>。
    {driver(operating, purchases, change, label)}
  </p>;
}
