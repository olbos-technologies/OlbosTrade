import React from 'react';
import {afterEach,beforeEach,describe,it,expect,vi} from 'vitest';
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import DesktopCommandCenter,{closedPnlPoints} from '../DesktopCommandCenter';
import {api} from '../../api/client';
vi.mock('../../api/client',()=>({api:{getExecutionMode:vi.fn(),getTradeDeskKillSwitch:vi.fn(),getPositions:vi.fn(),getPendingApprovals:vi.fn(),getTradeHistory:vi.fn()}}));
beforeEach(()=>{
 vi.clearAllMocks();
 vi.mocked(api.getExecutionMode).mockResolvedValue({mode:'manual',persistence:'confirmed'});
 vi.mocked(api.getTradeDeskKillSwitch).mockResolvedValue({engaged:false});
 vi.mocked(api.getPositions).mockResolvedValue({positions:[]});
 vi.mocked(api.getPendingApprovals).mockResolvedValue({pending:[]});
 vi.mocked(api.getTradeHistory).mockResolvedValue({trades:[]});
 vi.stubGlobal('fetch',vi.fn(async(path:string)=>({ok:true,json:async()=>path.includes('dashboard')?{total_equity:124532.88,day_pnl:-25,total_pnl:225}:path.includes('broker')?{broker:'ibkr',paper_mode:true,status:'connected'}:{}})));
});
afterEach(()=>{cleanup();vi.unstubAllGlobals();});
describe('Desktop performance truth',()=>{
 it('sorts actual closes, retains losses and leaves the input unchanged',()=>{
  const rows=[{status:'closed',exit_date:'2026-10-02',pnl:-80},{status:'closed',exit_date:'2026-10-01',pnl:50}];
  expect(closedPnlPoints(rows).map(p=>p.value)).toEqual([50,-30]);
  expect(rows[0].pnl).toBe(-80);
 });
 it('rejects incomplete or non-finite history instead of inventing a curve',()=>{
  expect(()=>closedPnlPoints([{status:'closed',exit_date:'bad',pnl:1}])).toThrow();
  expect(()=>closedPnlPoints([{status:'closed',exit_date:'2026-10-01',pnl:NaN}])).toThrow();
  expect(()=>closedPnlPoints([{status:'open',exit_date:'2026-10-01',pnl:0}])).toThrow();
  expect(closedPnlPoints([])).toEqual([]);
 });
 it('draws the chart without a closed trade whose result was never recorded, and says so',async()=>{
  vi.stubGlobal('ResizeObserver',class{observe(){}unobserve(){}disconnect(){}});     // the chart needs it and jsdom has none
  const closed=(exit_date:string,pnl:number|null)=>({status:'closed',exit_date,pnl});
  expect(closedPnlPoints([closed('2026-10-01',50),closed('2026-10-02',null),closed('2026-10-03',-80)]).map(p=>p.value)).toEqual([50,-30]);
  vi.mocked(api.getTradeHistory).mockResolvedValue({trades:[closed('2026-10-01',50),closed('2026-10-02',null),closed('2026-10-03',-80)]});
  render(<DesktopCommandCenter/>);
  expect(await screen.findByText(/1 closed trade has no recorded P&L and is left out/)).toBeInTheDocument();
  expect(screen.queryByText('Trade performance unavailable. Refresh to retry.')).not.toBeInTheDocument();
  expect(screen.getByText('−$30.00')).toBeInTheDocument();
 });
 it('does not say there were no closed trades when none has a recorded result',async()=>{
  vi.mocked(api.getTradeHistory).mockResolvedValue({trades:[{status:'closed',exit_date:'2026-10-01',pnl:null},{status:'closed',exit_date:'2026-10-02',pnl:null}]});
  render(<DesktopCommandCenter/>);
  expect(await screen.findByText('No closed trades with a recorded P&L in this range.')).toBeInTheDocument();
  expect(screen.getByText(/2 closed trades have no recorded P&L and are left out/)).toBeInTheDocument();
 });
 it('shows unavailable coverage and risk budget without a false zero meter',async()=>{
  const {container}=render(<DesktopCommandCenter/>);
  expect(await screen.findByText('$124,532.88')).toBeInTheDocument();
  expect(screen.getByText('−$25.00')).toBeInTheDocument();
  expect(container.querySelector('progress')).toBeNull();
  expect(screen.getByText('No closed trades in this range.')).toBeInTheDocument();
  expect(screen.getAllByText('Unverified',{exact:false}).length).toBeGreaterThan(0);
 });
 it('removes a previously successful balance on refresh failure',async()=>{
  render(<DesktopCommandCenter/>);
  await screen.findByText('$124,532.88');
  vi.stubGlobal('fetch',vi.fn().mockRejectedValue(new Error('offline')));
  vi.mocked(api.getTradeHistory).mockRejectedValue(new Error('offline'));
  fireEvent.click(screen.getByRole('button',{name:'Refresh command center'}));
  await waitFor(()=>expect(screen.queryByText('$124,532.88')).not.toBeInTheDocument());
  expect(await screen.findByText('Trade performance unavailable. Refresh to retry.')).toBeInTheDocument();
  expect(screen.queryByText('$0.00')).not.toBeInTheDocument();
 });
 it('does not print the internal adopted_untracked marker, nor call an adopted position "Olbos tracked"',async()=>{
  vi.mocked(api.getPositions).mockResolvedValue({positions:[
   {symbol:'CSX',strategy:'equity',quantity:381,avg_cost:51.61,unrealized_pnl:-624.84,tracked:true},
   {symbol:'FER',strategy:'adopted_untracked',quantity:-337,avg_cost:58.57,unrealized_pnl:-153.74,tracked:true},
  ]});
  render(<DesktopCommandCenter/>);
  expect(await screen.findByText('FER')).toBeInTheDocument();
  expect(screen.queryByText('adopted_untracked')).not.toBeInTheDocument();
  expect(screen.getByText('Adopted from broker')).toBeInTheDocument();
  expect(screen.getByText(/Adopted from broker · history may be incomplete/)).toBeInTheDocument();
  expect(screen.getAllByText('Olbos tracked')).toHaveLength(1);   // CSX only, not FER
  expect(screen.getByText('equity')).toBeInTheDocument();         // ordinary rows are untouched
 });
});
