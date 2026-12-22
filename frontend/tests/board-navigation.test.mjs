import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { marketShortcut, comparePair } = await loadModule('/src/stocks/boardNavigation.ts');
const stocks = ['NVDA', 'AAPL', 'SPY', 'QQQ', 'MSFT', 'BRK.B'].map(symbol => ({
  assetClass: 'equity', symbol, id: (symbol === 'SPY' ? 'ARCX:' : 'XNAS:') + symbol, name: symbol, currency: 'USD',
}));
const catalog = stocks.concat(['BTC/USD', 'BTC/USDT', 'ETH/USDT', 'ETH/USD'].map(symbol => ({
  assetClass: 'crypto', symbol, id: 'CRYPTO:' + symbol.replace('/', '-'), name: symbol,
  base: symbol.split('/')[0], currency: symbol.split('/')[1], quote: symbol.split('/')[1],
})));

test('exact tickers and names can jump to a session or a comparison in the requested order', () => {
  assert.equal(marketShortcut(catalog, '英伟达盘前', true).path, '/stocks/XNAS%3ANVDA?chart=premarket');
  assert.equal(marketShortcut(catalog, '盘中 BRK-B', true).path, '/stocks/XNAS%3ABRK.B?chart=regular');
  assert.equal(marketShortcut(catalog, 'BTC USD 分时', true).path, '/crypto/CRYPTO%3ABTC-USD?chart=intraday');
  assert.equal(marketShortcut(catalog, 'btc_usdt vs ETH/USDT', false).path,
    '/crypto?compare=CRYPTO%3ABTC-USDT%2CCRYPTO%3AETH-USDT');
  assert.equal(marketShortcut(catalog, '盘后 AAPL, 苹果', true), undefined);
  assert.equal(marketShortcut(catalog, 'QQQ SPY', false).path, '/stocks?compare=XNAS%3AQQQ%2CARCX%3ASPY');
  assert.equal(marketShortcut(catalog, '盘后 苹果、英伟达，qqq SPY', true).path,
    '/stocks?compare=XNAS%3AAAPL%2CXNAS%3ANVDA%2CXNAS%3AQQQ%2CARCX%3ASPY&chart=afterhours');
});

test('shortcuts reject missing, duplicate, ambiguous and unsupported combinations instead of guessing', () => {
  for (const text of ['', 'BTC USD', 'AAPL', 'NVDA NVDA', 'NV SPY', 'QQQ、UNKNOWN、AAPL', 'AAPL,,SPY',
    'AAPL BTCUSD', 'AAPL NVDA SPY QQQ MSFT', '盘后 BTCUSD', '盘前 BTCUSD ETHUSD', '比特币 以太坊', '盘中']) {
    assert.equal(marketShortcut(catalog, text, true), undefined, text);
  }
  assert.equal(marketShortcut(catalog, 'AAPL 盘中', false), undefined);
  assert.equal(marketShortcut(catalog, 'QQQ SPY 分时', false), undefined);
  assert.equal(marketShortcut([...catalog, { ...stocks[0], id: 'XNYS:NVDA' }], 'NVDA 盘中', true), undefined);
});

test('compare with a different same-currency peer even when the quote catalog is reordered', () => {
  for (const [base, peer] of [['NVDA', 'SPY'], ['SPY', 'QQQ'], ['BTC/USDT', 'ETH/USDT'], ['ETH/USD', 'BTC/USD']]) {
    const item = catalog.find(row => row.symbol === base);
    assert.equal(comparePair([...catalog].reverse(), item.assetClass === 'crypto', item)[1].symbol, peer);
  }
  assert.equal(comparePair([catalog[6], catalog[7]], true), undefined);
});
