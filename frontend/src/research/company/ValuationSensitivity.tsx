import { useMemo, useState } from 'react';
import { delta, fmt, previous, Source, useBook } from './common';
import { useCompanyReference } from './CompanyPrice';
import type { Filing } from './contract';
import { annualInputs, annualOrigin, defaults } from './valuationInputs';
import type { Origin } from './valuationInputs';
import { assumptions, draftCases, implied, limits, priceDrivers, sensitivity } from './valuation';
import type { Assumptions } from './valuation';
import './valuation.css';

type Field = keyof Assumptions;

const labels: Record<Field, string> = {
  price: '参考价（美元）', eps: '基期 EPS（美元）', discount: '年折现率（%）',
  years: '预测年数', growth: 'EPS 年增速（%）', multiple: '期末市盈率（倍）',
};

function describe(source: Origin | null) {
  return source ? source.label + ' ' + source.date : '手动输入';
}

function History({ annual }: { annual: Filing[] }) {
  const latest = annual[0];
  const earlier = previous(annual, latest);
  if (!latest?.eps || !earlier?.eps || latest.eps <= 0 || earlier.eps <= 0 ||
    (latest.source === 'sec' && (!latest.url || latest.url !== earlier.url))) return null;
  return <p className="va-history">最近两个财年的稀释 EPS 从 ${fmt(earlier.eps)} 变为 ${fmt(latest.eps)}，
    同比 {delta((latest.eps / earlier.eps - 1) * 100)}（{earlier.end} 至 {latest.end}）。历史增速仅供对照。
    <Source url={latest.url} label="财报" /></p>;
}

function money(value: number) {
  return '$' + (value < .01 || value >= 1e9 ? Number(value.toPrecision(3)).toString() : fmt(value));
}

function cellText(value: number) {
  if (Math.abs(value) < .005) return '0%';
  if (value >= 1000) return '>999%';
  if (Math.abs(value) < .05) return value > 0 ? '+<0.1%' : '−<0.1%';
  return (value > 0 ? '+' : '') + fmt(value, '%', 1);
}

function signedMoney(value: number) {
  if (Math.abs(value) < 1e-10) return '$0';
  return (value < 0 ? '−' : '+') + money(Math.abs(value));
}

function OriginText({ origin }: { origin: Origin | null }) {
  return origin ? <>{origin.label} <time dateTime={origin.date}>{origin.date}</time></> : '手动输入';
}

function Matrix({ basis, selected, choose, onDraft, busy, keepMultiple }: {
  basis: Assumptions;
  selected: [number, number];
  choose: (cell: [number, number]) => void;
  keepMultiple: (growth: number, multiple: number) => void;
  onDraft: (cases: ReturnType<typeof draftCases>) => void;
  busy: boolean;
}) {
  const { rows, multiples } = sensitivity(basis);
  const [y, x] = selected;
  const point = rows[y].values[x]!;
  const base = implied(basis, point.multiple);
  const stress = implied(basis, point.multiple * .8);
  const cases = draftCases(point);
  const drivers = priceDrivers(basis, point);
  const flat = cases[0].growth === cases[1].growth && cases[0].multiple === cases[1].multiple ||
    cases[1].growth === cases[2].growth && cases[1].multiple === cases[2].multiple;
  return <div className="va-output">
    <div className="va-results" aria-live="polite" aria-atomic>
      <div className="va-summary">
        <span>匹配参考价所需 EPS 年增速</span>
        <strong>{delta(base.growth)}</strong>
        <p>期末市盈率 {fmt(point.multiple, '×', 4)}，按 {fmt(basis.discount, '%')} 折现，{basis.years} 年后每股收益需达到 {money(base.eps)}。</p>
      </div>
      <dl>
        <div><dt>所选 EPS 年增速</dt><dd>{delta(point.growth)}</dd></div>
        <div><dt>按此增速的期末 EPS</dt><dd>{money(point.eps)}</dd></div>
        <div><dt>假设期末股价</dt><dd>{money(point.terminal)}</dd></div>
        <div><dt>股价年化变化</dt><dd>{delta(drivers.annual)}</dd></div>
        <div><dt>每股折现值</dt><dd>{money(point.present)}</dd></div>
        <div><dt>较参考价</dt><dd data-side={Math.sign(point.gap)}>{delta(point.gap)}</dd></div>
      </dl>
      <div className="va-base">
        <span>基期市盈率 {fmt(drivers.initial, '×', 4)}</span>
        {drivers.comparable && drivers.initial !== point.multiple &&
          <button className="text-link" type="button" onClick={() => keepMultiple(point.growth, drivers.initial)}>
            按倍数不变试算</button>}
      </div>
      <details className="va-drivers">
        <summary>拆解期末股价变化 {signedMoney(drivers.change)}</summary>
        <p>先固定基期市盈率，按所选增速计算，股价为 {money(drivers.constant)}。盈利变化贡献
          {' '}<b>{signedMoney(drivers.earnings)}</b>，再按期末市盈率估算，倍数变化贡献
          {' '}<b>{signedMoney(drivers.rerating)}</b>。两项均为折现前的每股变化，未计股息。</p>
      </details>
      <p className="va-stress">若期末市盈率再降 20% 至 {fmt(point.multiple * .8, '×', 4)}，所需年增速升至 <b>{delta(stress.growth)}</b>。</p>
    </div>
    <div className="va-grid">
      <table aria-label="每股折现值相对参考价的差幅">
        <caption>情景敏感性 · 每股折现值相对参考价</caption>
        <thead><tr><th scope="col">年增速</th>
          {multiples.map(multiple => <th key={multiple} scope="col" aria-label={fmt(multiple, ' 倍', 4)}>
            <span>{fmt(multiple, '×', 3)}</span>
            <span className="va-tiny">{fmt(Number(multiple.toPrecision(3)), '×', 3)}</span>
          </th>)}
        </tr></thead>
        <tbody>{rows.map(({ growth, values }, i) => <tr key={growth}>
          <th scope="row">{fmt(growth, '%', 2)}</th>
          {values.map((item, j) => <td key={j}>
            {item ? <button type="button" aria-pressed={y === i && x === j}
              data-side={Math.sign(item.gap)} data-strong={Math.abs(item.gap) >= 20}
              title={money(item.present) + ' · ' + delta(item.gap)}
              aria-label={'年增速 ' + fmt(growth, '%') + '，市盈率 ' + fmt(item.multiple, ' 倍', 4) +
                '，折现值 ' + money(item.present) + '，差幅 ' + delta(item.gap)}
              onClick={() => choose([i, j])}>
              <span>{cellText(item.gap)}</span>
              <span className="va-tiny">{Math.abs(item.gap) < .5 && item.gap !== 0 ? (item.gap > 0 ? '+<1%' : '−<1%') :
                cellText(Math.round(item.gap))}</span>
            </button> : '—'}
          </td>)}
        </tr>)}</tbody>
      </table>
      <small>列为期末市盈率，行为 EPS 年增速。选择格子查看结果。横线表示超出可录入范围。</small>
    </div>
    <div className="va-draft">
      <button className="secondary-button" disabled={busy || flat} type="button" onClick={() => onDraft(cases)}>
        生成三档估值草稿</button>
      <small>{flat ? '所选值处于上下限，调整后再生成三档情景。' :
        '以所选格为基准，年增速上下浮动 5 个百分点，市盈率上下浮动 10%，超限时取边界。确认后才保存。'}</small>
    </div>
  </div>;
}

export function ValuationSensitivity() {
  const { page, busy, edit } = useBook();
  const [input, set] = useState(() => defaults(page));
  const [selected, choose] = useState<[number, number]>([2, 2]);
  const { rows, eligible } = useMemo(() => annualInputs(page), [page]);
  const { fields, price, eps } = input;
  const reference = useCompanyReference(page.today);
  const basis = assumptions(fields);
  function update(field: Field, value: string, origin: Origin | null = null) {
    choose([2, 2]);
    set(old => ({
      ...old, fields: { ...old.fields, [field]: value }, ...((field === 'price' || field === 'eps') && { [field]: origin }),
    }));
  }
  function keepMultiple(growth: number, multiple: number) {
    choose([2, 2]);
    set(old => ({ ...old, fields: { ...old.fields, multiple: String(multiple), growth: String(growth) } }));
  }
  function draft(cases: ReturnType<typeof draftCases>) {
    const values: Record<string, string> = {
      title: page.instrument.symbol + ' · 盈利增速与市盈率敏感性',
      price: fields.price, eps: fields.eps, years: fields.years, discount: fields.discount,
      asOf: price?.date ?? page.today, url: eps?.url ?? price?.url ?? '',
      note: '初始参考价 ' + fields.price + ' 美元取自' + describe(price) + '，初始基期 EPS ' + fields.eps + ' 美元取自' + describe(eps) +
        '。基准情景由估值反推页选取。保守与乐观情景分别调整年增速和期末市盈率，未计股息。',
    };
    cases.forEach((item, index) => {
      values['growth' + index] = String(item.growth);
      values['multiple' + index] = String(item.multiple);
    });
    edit('valuation', undefined, values);
  }
  return <section className="va-lab" aria-label="估值反推">
    <div className="co-flex">
      <h3>参考价需要多高的盈利增速？</h3>
      <button type="button" className="text-link" onClick={() => { set(defaults(page)); choose([2, 2]); }}>恢复初始假设</button>
    </div>
    <div className="va-fields">
      {(Object.keys(labels) as Field[]).map(field => <label className="research-field" key={field}>
        {labels[field]}
        <input type="number" min={limits[field][0]} max={limits[field][1]} step={field === 'years' ? 1 : 'any'}
          value={fields[field]} onChange={e => update(field, e.target.value)} placeholder="待输入" />
      </label>)}
    </div>
    <div className="va-origins">
      <span>价格 · {fields.price ? <OriginText origin={price} /> : '待输入'} <Source url={price?.url} /></span>
      <span>EPS · {fields.eps ? <OriginText origin={eps} /> : '缺少近期正值'} <Source url={eps?.url} /></span>
      {!page.demo && eligible?.eps != null && (!eps || eps.date !== eligible.end) && (!price || price.date >= eligible.filed) &&
        <button type="button" className="text-link" onClick={() => update('eps', String(eligible.eps), annualOrigin(eligible))}>
          采用 {eligible.end} 年度 EPS {money(eligible.eps)}</button>}
      {reference && !page.demo && <button type="button" className="text-link"
        onClick={() => update('price', String(reference.price), { label: reference.source + ' ' + reference.label, date: reference.day })}>
        采用{reference.label} {money(reference.price)} · {reference.day}</button>}
    </div>
    {basis ? <Matrix basis={basis} busy={busy} onDraft={draft}
      selected={selected} choose={choose} keepMultiple={keepMultiple} /> :
      <p className="va-invalid" role="status">需输入正股价和正 EPS。预测期 1 至 10 整年，折现率 0% 至 100%，
        增速 −95% 至 200%，市盈率 0.01 至 500 倍。亏损时不适用。</p>}
    <History annual={rows} />
    <small>默认增速、倍数和折现率仅用于试算。反推假设期末价格等于期末 EPS 乘以市盈率，期间无分红，不代表市场预测。</small>
  </section>;
}
