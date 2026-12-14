import { ChartCandlestick, ChartNoAxesCombined, Cpu, HardDrive, Landmark, Layers, PieChart } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import './asset-icon.css';

const logos = new Set('AAPL MSFT NVDA AMZN GOOGL META TSLA IBM JPM KO MU MRVL ARM ALAB AMD BTC ETH'.split(' '));
const symbols: Record<string, LucideIcon> = {
  QQQ: ChartNoAxesCombined, SPY: Layers, SOXX: Cpu, WDC: HardDrive, TLT: Landmark, DGS10: Landmark,
  DGS2: Landmark, probability: PieChart,
};

export const instrumentNames: Record<string, string> = {
  QQQ: '纳斯达克 100 ETF', SPY: '标普 500 ETF', SOXX: '半导体 ETF', TLT: '长期美债 ETF',
  'BTC/USD': '比特币', 'ETH/USD': '以太坊', 'BTC/USDT': '比特币', 'ETH/USDT': '以太坊',
  AAPL: '苹果', NVDA: '英伟达', MSFT: '微软', AMZN: '亚马逊', TSLA: '特斯拉', MU: '美光科技',
  AMD: '超微半导体', ARM: '安谋', IBM: '国际商业机器', ALAB: 'Astera Labs', MRVL: '迈威尔科技',
  WDC: '西部数据', META: 'Meta 脸书', GOOGL: '谷歌 Alphabet', KO: '可口可乐', JPM: '摩根大通',
  'BRK.B': '伯克希尔 B', TSM: '台积电', AVGO: '博通', ORCL: '甲骨文', COST: '开市客', LLY: '礼来',
  NFLX: '奈飞', NKE: '耐克', PLTR: '帕兰提尔', V: '维萨', MA: '万事达', WMT: '沃尔玛',
  INTC: '英特尔', QCOM: '高通', ASML: '阿斯麦', DIS: '迪士尼', MCD: '麦当劳', UNH: '联合健康',
  BABA: '阿里巴巴', PDD: '拼多多', JD: '京东', BIDU: '百度', NIO: '蔚来', LI: '理想汽车', XPEV: '小鹏汽车',
  GLD: '黄金 ETF', SLV: '白银 ETF', VOO: '先锋标普 500 ETF', VTI: '美国全市场 ETF', DIA: '道琼斯 ETF',
  IWM: '罗素 2000 ETF', SCHD: '美国红利 ETF', SMH: '半导体行业 ETF', IBIT: '比特币现货 ETF',
};

const monogramColors = ['#4264ba', '#89702f', '#8553bc', '#2a8089', '#ba5074', '#7961a4', '#366e93', '#4d7952'];

// Only the local catalog can supply image paths. Viewing a portfolio never calls a logo service.
export function AssetIcon({ symbol, size = 28 }: { symbol: string; size?: number }) {
  const ticker = symbol.split('/')[0];
  const coin = symbol.includes('/') && (ticker === 'BTC' || ticker === 'ETH');
  const hasLogo = logos.has(ticker) && (coin || !['BTC', 'ETH'].includes(ticker));
  const Icon = Object.hasOwn(symbols, ticker) ? symbols[ticker] : ChartCandlestick;
  const monogram = !hasLogo && !Object.hasOwn(symbols, ticker) && /^[A-Z]{1,5}(\.[A-Z])?$/.test(ticker);
  const letters = ticker.length > 3 ? ticker[0] + ticker.at(-1) : ticker;
  const shade = Array.from(ticker).reduce((sum, c) => sum * 7 + c.charCodeAt(0), 0) % monogramColors.length;
  return <span className="asset-icon" aria-hidden="true" data-symbol={ticker}
    style={{ width: size, height: size, ...(monogram && {
      background: monogramColors[shade], fontSize: Math.round(size * (letters.length === 3 ? .34 : .42)),
    }) }}>
    {hasLogo
      ? <img src={`${import.meta.env.BASE_URL}instruments/${coin ? ticker.toLowerCase() : ticker}.svg`} alt="" />
      : monogram ? <b>{letters}</b> : <Icon size={Math.round(size * 0.58)} strokeWidth={2.1} />}
  </span>;
}
