import { Bitcoin, ChartCandlestick, CircleDollarSign, CircleDot, FileChartColumn, Landmark, Newspaper } from 'lucide-react';
import type { CredentialProvider } from './contract';

export const markets = [
  ['equity', '美股日线', ChartCandlestick],
  ['cryptoUsd', '加密 · USD', Bitcoin],
  ['cryptoUsdt', '加密 · USDT', Bitcoin],
  ['news', '标的新闻', Newspaper],
  ['fx', '美元汇率', CircleDollarSign],
  ['macro', '宏观指标', Landmark],
  ['filings', '公司披露', FileChartColumn],
  ['prediction', '预测市场', CircleDot],
] as const;

interface Provider {
  name: string;
  purpose: string;
  access: string;
  description: string;
  url?: string;
}

export const providers: Record<CredentialProvider, Provider> = {
  alpaca: {
    name: 'Alpaca', purpose: '美股行情与 IEX 推送', access: '有免费档',
    description: 'Basic 的美股实时成交只覆盖 IEX。日线与盘中报告使用延迟的 SIP 数据。需要同时填写两项凭据。',
    url: 'https://docs.alpaca.markets/docs/about-market-data-api',
  },
  massive: {
    name: 'Massive', purpose: '美股、加密行情与新闻', access: '分产品授权',
    description: '美股、加密行情和新闻的权限可能不同。财报模块还需 Benzinga Earnings 权限。',
    url: 'https://massive.com/pricing',
  },
  alpha_vantage: {
    name: 'Alpha Vantage', purpose: '日线、新闻与汇率备选', access: '部分需付费',
    description: '可申请免费密钥。汇率只返回一个时点，美股复权日线需 Premium 权限。保存密钥后也可能用于财报日历。',
    url: 'https://www.alphavantage.co/documentation/#dailyadj',
  },
  finnhub: {
    name: 'Finnhub', purpose: '美股报价、新闻与财报', access: '部分需付费',
    description: '免费档可用于北美公司新闻，美股历史日线需 Premium 权限。保存密钥后也可能用于财报日历。',
    url: 'https://finnhub.io/docs/api/stock-candles',
  },
  fred: {
    name: 'FRED / ALFRED', purpose: '宏观历史版本与发布日历', access: '密钥可选',
    description: '默认使用公开的 ALFRED 历史数据。启用 FRED 后，保存密钥可改用官方 API 获取观测值和发布日历。',
    url: 'https://fred.stlouisfed.org/docs/api/api_key.html',
  },
  gdelt_cloud: {
    name: 'GDELT Cloud', purpose: '宏观指标与公司披露', access: '分模块授权',
    description: '在数据源优先级中加入 GDELT Cloud，并确认对应模块的访问权限。公司披露与宏观指标的顺序可独立设置。',
    url: 'https://docs.gdeltcloud.com/API_DOCUMENTATION_GUIDE',
  },
  skewtape: {
    name: 'SkewTape', purpose: '预测市场备选数据', access: '需供应商授权',
    description: '默认使用 Polymarket 公开接口。在预测市场的数据源优先级中加入 SkewTape 后，重启后端生效。交易和盘口覆盖范围取决于套餐。',
  },
  openai: {
    name: 'OpenAI', purpose: '单标的云端解读', access: '按用量计费',
    description: '仅用于符合条件的合成证据解读。不会把账户余额、持仓和收支明细发送给这个接口。',
    url: 'https://developers.openai.com/api/docs/pricing',
  },
  local_model: {
    name: '自部署模型', purpose: '研究报告与工作台解读', access: '按部署设置',
    description: '在研究模型中填写服务地址与模型名称。仅当该服务要求鉴权时才需要填写密钥。',
  },
};

export const providerIds = Object.keys(providers) as CredentialProvider[];
