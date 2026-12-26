import { ArrowLeft, ChartNoAxesCombined } from 'lucide-react';
import { Link, Outlet, useLoaderData, useLocation, useMatches, useNavigate, useNavigation, useSearchParams } from 'react-router';
import { useMarketSession } from '../shared/SessionClock';
import { PageHeading } from '../shared/page-heading';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { readInstruments } from './api';
import type { loadInstruments } from './api';
import { chartParam, cryptoPath, stockPath, stocksPath } from './contract';
import { comparePair, comparisonUrl, directoryUrl } from './boardNavigation';
import { InstrumentPicker } from './InstrumentPicker';
import { StockShortcuts } from './StockShortcuts';
import './stock-layout.css';

export function StockLayout() {
  const initial = useLoaderData<typeof loadInstruments>();
  const matches = useMatches();
  const activeInstrument = matches.at(-1)?.params.instrumentId;
  const catalog = usePageRefresh(initial, (_, signal) => readInstruments(signal), activeInstrument ? 0 : 5 * 60_000);
  const instruments = catalog.data;
  const crypto = matches.some(({ pathname }) => pathname === cryptoPath);
  const navigation = useNavigation();
  const navigate = useNavigate();
  const [query] = useSearchParams();
  const { state, search } = useLocation();
  const directory = crypto ? cryptoPath : stocksPath;
  const filters = !activeInstrument ? search : state?.directory === directory && typeof state.filters === 'string' ? state.filters : '';
  const post = useMarketSession()?.extended === 'afterhours' && query.get('period') === 'post' && !crypto;
  const comparing = !activeInstrument && query.has('compare');
  const pair = !activeInstrument && !comparing && comparePair(instruments, crypto, undefined, query);
  const backLabel = crypto ? '返回加密货币行情' : '返回美股行情';
  const pickerInstruments = crypto ? instruments.filter(({ assetClass }) => assetClass === 'crypto') : instruments;
  const selected = pickerInstruments.find(({ id }) => stockPath(id) === navigation.location?.pathname)
    ?? pickerInstruments.find(({ id }) => id === activeInstrument);

  return (
    <>
      <PageHeading title={comparing ? crypto ? '加密货币对比' : '美股对比' : crypto ? '加密货币' : activeInstrument ? '行情研究' : '美股行情'}
        leading={activeInstrument && <Link to={{ pathname: directory, search: filters }} className="icon-control stock-page-back"
          aria-label={backLabel} title={backLabel} onClick={event => {
            if (!state?.fromDirectory || state.directory !== directory || event.button !== 0 ||
                event.shiftKey || event.metaKey || event.ctrlKey || event.altKey) return;
            event.preventDefault();
            void navigate(-1);
          }}><ArrowLeft size={18} aria-hidden="true" /></Link>}>
        {selected && selected.id === activeInstrument && <StockShortcuts key={selected.id} instrument={selected} />}
        {comparing && <Link className="secondary-button stock-list-return" to={directoryUrl(directory, query)}>
          <ArrowLeft size={16} aria-hidden />{query.get('view') === 'heat' ? '返回热力图' :
            !crypto && query.get('view') === 'research' ? '返回研究对照' : '返回列表'}
        </Link>}
        {pair && <Link to={comparisonUrl(pair, post ? 'afterhours' : undefined, query)}
          className="secondary-button stock-compare" aria-label="对比走势" title="对比走势">
          <ChartNoAxesCombined size={16} aria-hidden /><span>对比走势</span></Link>}
        {!comparing && pickerInstruments.length > 0 && (
          <InstrumentPicker instruments={pickerInstruments} discovery={!crypto} selected={selected}
            onSelect={({ id }) => void navigate(stockPath(id, chartParam(query)), {
              state: { directory, filters, fromDirectory: !activeInstrument },
            })} />
        )}
      </PageHeading>
      <RefreshNotice subject="标的目录" refresh={catalog} />
      <Outlet context={instruments} />
    </>
  );
}
