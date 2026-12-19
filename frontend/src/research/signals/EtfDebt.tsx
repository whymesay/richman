import type { RadarEvent } from './contract';

const signed = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 1 });

export function EtfDebt({ mix }: { mix: NonNullable<RadarEvent['etfDebt']> }) {
  return <section className="signal-capital" aria-label="债务证券净取得拆分">
    <h3>{mix.reversal ? '剔除美国国债后，债务证券净取得变化反向' : '债务证券净取得拆分'}</h3>
    <p>{mix.previous} 至 {mix.current} · 季调年率环比差额（十亿美元）</p>
    <p>债务证券合计 {signed.format(mix.debtChange)}，其中美国国债 {signed.format(mix.treasuryChange)}。
      剔除国债后 <b>{signed.format(mix.exTreasuryChange)}</b>。</p>
    <details>
      <summary>核对其余分项与计算口径</summary>
      <p>市政债 {signed.format(mix.municipalChange)}，公司债和外国债 {signed.format(mix.corporateForeignChange)}。
        两项相加与合计扣除国债可能有舍入差。分项已包含在债务证券内。</p>
      <p>美联储于 {mix.filed} 发布。分项变化不能代表整个债券市场的需求，也不能直接当作季度资金流量。</p>
      {mix.reversal && <p>总量与扣除国债后的变动方向相反，两项变化幅度均达到各自上季绝对值的 5%，并通过分项方向核对。</p>}
    </details>
  </section>;
}
