import { Link } from 'react-router';
import { delta, number, pct, rate } from '../model';
import { blocks, boundText, factors, range, route } from './model';
import type { Factor, Interval, Report } from './model';

const rules: Record<Factor, string> = {
  cover: '越长越偏空 · 25%', accrual: '越高越偏空 · 8⅓%', investment: '越高越偏空 · 8⅓%',
  profit: '越低越偏空 · 8⅓%', margin: '越低越偏空 · 12.5%', yield: '越低越偏空 · 12.5%',
  drift: '越低越偏空 · 16⅔%', reversal: '越高越偏空 · 8⅓%',
};

function verdict(ci: Interval, center: number) {
  if (ci.low == null || ci.high == null) return '证据不足';
  if (ci.low > center) return '正向';
  if (ci.high < center) return '反向';
  return '未确认';
}

export default function Factors({ report: r }: { report: Report }) {
  const e = r.evidence;
  if (!e || !r.overall) return <p>完整样本不足，无法检验因子。</p>;
  const count = r.factors.filter(k => verdict(e.factors[k], 50) === '正向').length;
  const groups = r.blocks.filter(k => verdict(e.leaveOut[k], 0) === '正向').length;
  return <>
    <section className="oos-card">
      <div className="oos-title"><h2>新增信息能否识别下跌</h2>
        <span>{r.overall.summary.days} 个完整日期 · 组内比较 · 按日等权</span>
      </div>
      <div className="oos-takeaway">
        <b>{count} / {r.factors.length} 个单因子、{groups} / {r.blocks.length} 个因子组通过正向检验。</b>
        {' '}统一校正 {e.family} 项比较后，单项区间为 {pct(e.confidencePct, 3)}。只用于诊断，没有按结果反转或重配权重。
      </div>
      <div className="oos-scroll"><table aria-label="单因子排序能力">
        <thead><tr><th>判断日因子</th><th>假设与总权重</th><th>字段可用率</th><th>下跌排序 AUC</th><th>校正区间</th><th>方向</th></tr></thead>
        <tbody>{r.factors.map(k => {
          const entry = e.factors[k];
          return <tr key={k}><th scope="row">{factors[k]}</th><td>{rules[k]}</td>
            <td>{rate(entry.n, r.overall!.summary.eligible)}</td><td><b>{pct(entry.point, 2)}</b></td>
            <td>{pct(entry.low, 2)} 至 {pct(entry.high, 2)}</td><td>{verdict(entry, 50)}</td></tr>;
        })}</tbody>
      </table></div>
      <p>在同组同日随机取一只下跌股票和一只未下跌股票，AUC 表示下跌股排在更偏空一侧的比例，并列算半次。50% 相当于随机排序。
        当日只有一种结果的组不参与 AUC。字段缺失按中间分处理，仍保留原判断名额。</p>
    </section>
    <section className="oos-card">
      <div className="oos-title"><h2>逐组去掉因子后重排</h2><span>各组各占 25% · 仍保持逐日看空与看多数</span></div>
      <div className="oos-scroll"><table aria-label="去掉因子组的增量检验">
        <thead><tr><th>保留该组的贡献</th><th>多命中几次</th><th>看空命中率差</th><th>校正区间</th><th>方向</th></tr></thead>
        <tbody>{r.blocks.map(k => {
          const item = e.leaveOut[k];
          return <tr key={k}><th scope="row">{blocks[k]}</th><td>{delta(item.changedHits, ' 次', 0)}</td>
            <td>{delta(item.point)}</td><td>{range(item)}</td><td>{verdict(item, 0)}</td></tr>;
        })}</tbody>
      </table></div>
      <p>完整规则减去删除该组后的结果，正值表示保留它有帮助。对全体股票排序有用，也可能无法提高最偏空一组的命中率。
        区间包括零时，实际增量仍不明确。</p>
    </section>
    <section className="oos-card">
      <div className="oos-title"><h2>判断时能知道什么</h2><Link to={route + '&panel=forward'}>查看新一期因子 →</Link></div>
      <div className="br-cols">
        <div><h3>空头持仓</h3><p>
          <a href="https://www.finra.org/filing-reporting/regulatory-filing-systems/short-interest" target="_blank" rel="noreferrer">FINRA 半月空头持仓</a>
          除以同期日均成交量，得到回补天数。只用至少过去 15 个自然日且至少 10 个交易日的批次。
          {number(r.cover.interest.ok ?? 0)} 个历史窗口可用，重名、拆股或无有效成交量均不补值。持仓并不能证明个股可借。</p></div>
        <div><h3>财务质量</h3><p>
          <a href="https://www.sec.gov/search-filings/edgar-application-programming-interfaces" target="_blank" rel="noreferrer">SEC 年报</a>
          披露次日才纳入。用同一份年报的净利润减经营现金流，再除以资产，另算资产同比和营业利润占资产比重。报告期末超过 550 天即停用。</p></div>
        <div><h3>盈利与估值</h3><p>比较近四季经营利润率的同比变动与盈利收益率。盈利收益率为滚动市盈率的倒数。原规则要求正盈利和足够的估值历史，因此没有覆盖所有亏损公司。</p></div>
        <div><h3>价格路径</h3><p>使用 253 个连续收盘价，跳过最近 21 个交易日，度量剔除 SPY 敏感度后的 231 日残差动量。另计 5 日相对表现，避免将短期暴跌直接视为继续下跌的理由。</p></div>
      </div>
      <p>冷启动核查使用旧公司、早于小盘股检验的 {r.pilot.allDays} 期。按全部窗口算，原规则看空命中 {boundText(r.pilot.bounds.original.bear)}，
        候选 {boundText(r.pilot.bounds.candidate.bear)}。这部分只核对程序，未并入新结果。</p>
    </section>
  </>;
}
