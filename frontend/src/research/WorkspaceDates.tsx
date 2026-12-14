import { useState } from 'react';
import { CalendarDays, CornerUpLeft } from 'lucide-react';
import { DateInput, lastCompleteEasternDate } from '../shared/date-field';
import { Panel } from './ui';

const modes = [
  { id: 'cutoff', label: '截止日', hint: '回看当时已知的信息，最晚可选美东昨天。' },
  { id: 'end', label: '会计期末', hint: '按报告期末日期查找财务披露。请以公司实际财报日期为准。' },
  { id: 'period', label: '会计期间', hint: '使用财务披露中的起止日期，限定收入、利润等指标的统计期间。' },
] as const;
type Mode = typeof modes[number]['id'];

const day = String.raw`\d{4}(?:-\d{1,2}-\d{1,2}|\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)(?!\d)`;
const cutoff = new RegExp(String.raw`(?:截至|截止(?:到|至)?|\bas of\b)\s*:?\s*${day}`, 'i');
const accounting = new RegExp(String.raw`(?:会计|财务|报告)期间\s*:?\s*${day}\s*(?:至|到|–|—|~)\s*${day}|(?:会计|财务|财报|财季|财年|报告)期?末\s*:?\s*${day}`);

export function WorkspaceDates({ question, disabled, onApply }: {
  question: string; disabled: boolean; onApply: (value: string) => void;
}) {
  const yesterday = lastCompleteEasternDate();
  const [mode, setMode] = useState<Mode>('cutoff');
  const [asOf, setAsOf] = useState(yesterday);
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const isCutoff = mode === 'cutoff';
  const period = mode === 'period';
  const invalid = period && start && end && start > end;
  const date = isCutoff ? asOf : end;
  const dateText = isCutoff ? `截至 ${asOf}` : period ? `会计期间 ${start} 至 ${end}` : `会计期末 ${end}`;
  const pattern = isCutoff ? cutoff : accounting;
  const replace = pattern.test(question);
  const next = replace ? question.replace(pattern, dateText) : `${dateText}，${question}`;
  const ready = date && (!period || start) && !invalid && (!isCutoff || asOf <= yesterday);
  const tooLong = ready && next.length > 240;
  return <Panel title="指定研究时间" action={<CalendarDays size={18} aria-hidden="true" />}>
    <form className="workspace-date-picker" onSubmit={event => {
      event.preventDefault();
      if (ready && !tooLong && !disabled) onApply(next);
    }}>
      <div className="segmented-control" role="group" aria-label="日期用途">
        {modes.map(item => <button key={item.id} className="segmented-option" type="button" aria-pressed={mode === item.id}
          onClick={() => setMode(item.id)}>{item.label}</button>)}
      </div>
      <p className="research-note" id="workspace-date-help">{modes.find(item => item.id === mode)?.hint}</p>
      <div className="workspace-date-fields">
        {period && <label className="research-field"><span>会计期初</span>
          <DateInput value={start} onChange={event => setStart(event.target.value)} min="0001-01-01" max={end || '9999-12-31'} required />
        </label>}
        <label className="research-field"><span>{isCutoff ? '信息截止日' : '会计期末'}</span>
          <DateInput value={date} onChange={event => (isCutoff ? setAsOf : setEnd)(event.target.value)}
            min={period && start || '0001-01-01'} max={isCutoff ? yesterday : '9999-12-31'} required />
        </label>
      </div>
      <div className="workspace-date-preview" role="status">
        {invalid ? '会计期初不能晚于期末。' : isCutoff && asOf > yesterday ? '信息截止日最晚为美东昨天。'
          : tooLong ? '加入日期后将超过 240 个字符，请先缩短问题。'
          : ready ? <><span>{next === question ? '已加入' : replace ? '更新为' : '将插入'}</span><strong>{dateText}</strong></> : '请先选择完整日期。'}
      </div>
      <button type="submit" className="secondary-button" disabled={disabled || !ready || !!tooLong || next === question}>
        <CornerUpLeft size={15} aria-hidden="true" />{replace ? '更新问题日期' : '加入研究问题'}
      </button>
    </form>
  </Panel>;
}
