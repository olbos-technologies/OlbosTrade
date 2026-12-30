import { test, expect, type Page } from '@playwright/test';
import { SIGNED_IN, expectNoHorizontalOverflow } from './helpers';
import { bars } from './workspaceMocks';

// Synthetic fixtures only. Refuse every unmatched API call and all off-origin requests.
async function open(page: Page, route: string, width: number) {
  const writes: string[] = [];
  const positions = [
    {id:'demo-msft',symbol:'MSFT',asset_type:'equity',spread_type:'equity_long',strategy:'momentum',tracked:true,quantity:36,avg_cost:516.18,unrealized_pnl:300},
    {id:'demo-qqq',symbol:'QQQ',asset_type:'equity',spread_type:'equity_long',strategy:'trend',tracked:true,quantity:8,avg_cost:436.80,unrealized_pnl:-30},
  ];
  const data: Record<string, unknown> = {
    '/api/auth/status':SIGNED_IN,
    '/api/trade-desk/execution-mode':{mode:'manual',persistence:'confirmed'},
    '/api/trade-desk/kill-switch':{engaged:false},
    '/api/risk/kill-switch/status':{engaged:false},
    '/api/market/broker':{broker:'ibkr',paper_mode:true,status:'connected'},
    '/api/trade-desk/pending':{pending:[]},
    '/api/dashboard/summary':{total_equity:124532.88,total_pnl:225,day_pnl:40},
    '/api/paper-trade/portfolio':{portfolio:{account_value:124532.88,buying_power:45210.12}},
    '/api/paper-trade/positions':{positions},
    '/api/paper-trade/history':{trades:[]},
    '/api/guardrails/status':{trading_allowed:true},
    '/api/risk/portfolio-state':{state:{daily_loss_pct:.005,max_daily_loss_pct:.02}},
    '/api/portfolio/open-orders':{available:true,source:'refreshed',unprotected_is_reliable:true,positions_without_stop:[{ticker:'QQQ'}],orders:[]},
    '/api/equity/signals':{signals:[{id:'demo-idea',ticker:'MSFT',action:'BUY',confidence:.81,orderflow_score:.3,iv_overlay_boost:.1,earnings_gated:false,reasons:['Demo momentum'],generated_at:'2026-10-27T15:00:00Z',trade_plan:{entry_price:524.51,stop_price:518,target_price:535,shares:10,risk_dollars:65.1}}]},
    '/api/mode/current':{mode:'aggressive',max_concurrent:3},
    '/api/mode/all':{aggressive:{min_confidence:.7,is_active:true}},
    '/api/trade-desk/capacity':{effective_cap:3,open_positions:2},
  };
  await page.route('**/*', r => {
    const url = new URL(r.request().url());
    if (url.origin !== 'http://127.0.0.1:4173') return r.abort();
    if (!url.pathname.startsWith('/api/')) return r.continue();
    if (r.request().method() !== 'GET') { writes.push(url.pathname); return r.fulfill({status:503,json:{}}); }
    const value = url.pathname.startsWith('/api/market/snapshot/') ? {last_close:524.51,change_pct:1.24}
      : url.pathname.startsWith('/api/equity/chart/') ? {bars:bars('MSFT')} : data[url.pathname];
    return r.fulfill({status:value===undefined?503:200,json:value??{}});
  });
  await page.setViewportSize({width,height:1000});
  await page.goto('/terminal/'+route);
  await expect(page.locator('.app-shell')).toBeVisible();
  await expect(page.locator('main').first()).toBeVisible();
  if(route==='dashboard' && width>768) await expect(page.locator('.dc-positions tbody')).toContainText('MSFT');
  if(route==='trade/positions') await expect(page.locator('.positions-workspace')).toContainText('MSFT');
  if(route==='equity') await expect(page.locator('main')).toContainText('MSFT');
  if(route.startsWith('markets/chart')) await expect(page.locator('.candlestick-chart canvas').first()).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  return writes;
}

const surfaces = ['dashboard','trade/overview','trade/positions','risk/heat','equity','markets/chart?symbol=MSFT'];
for (const width of [390,768,1440,1920]) for (const route of surfaces) {
  test(`visual evidence ${route} ${width}`, async ({page}) => {
    const writes = await open(page,route,width);
    await expectNoHorizontalOverflow(page,width);
    if(width===390 || width===1440) await page.screenshot({path:`ui-audit-artifacts/typeface/${route.split('?')[0].split('/').join('-')}-${width}.png`,fullPage:true,animations:'disabled'});
    expect(writes).toEqual([]);
  });
}

test('terminal uses downloaded Inter with tabular numbers and Plex only for symbols', async ({page}) => {
  const interResponses: number[] = [];
  page.on('response', r => {if (/\/fonts\/inter-\d+\.woff$/.test(r.url())) interResponses.push(r.status());});
  const writes = await open(page,'dashboard',1440);
  const heading = page.getByRole('heading',{name:'Command Center',exact:true});
  const row = page.locator('.dc-positions tbody tr').filter({hasText:'MSFT'});
  const number = row.getByRole('cell',{name:'36',exact:true});
  const ticker = row.getByText('MSFT',{exact:true});
  const button = page.getByRole('button',{name:'View all →',exact:true});
  for (const el of [heading,number,button]) await expect(el).toHaveCSS('font-family',/^Inter,/);
  await expect(ticker).toHaveCSS('font-family',/^"IBM Plex Mono",/);
  await expect(number).toHaveCSS('font-variant-numeric','tabular-nums');
  const fonts = await page.evaluate(async () => {
    await document.fonts.ready;
    return [...document.fonts].filter(f=>f.family==='Inter' && f.status==='loaded').length;
  });
  expect(fonts).toBeGreaterThan(0);
  expect(interResponses.some(s=>s===200)).toBe(true);
  await page.getByRole('button',{name:'Account: operator@example.test'}).click();
  const menu = page.getByRole('menu');
  await expect(menu).toHaveCSS('font-family',/^Inter,/);
  await page.keyboard.press('Escape');
  await page.goto('/terminal/markets/chart?symbol=MSFT');
  await page.getByRole('button',{name:'Indicators',exact:true}).click();
  await expect(page.getByRole('dialog',{name:'Chart indicators'})).toHaveCSS('font-family',/^Inter,/);
  expect(writes).toEqual([]);
});
