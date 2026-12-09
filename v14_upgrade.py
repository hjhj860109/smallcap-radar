"""V17 compatibility upgrade for the supplied stock_scanner.py."""
import os
import re
import json
from pathlib import Path
from collections import Counter
from datetime import timedelta
from statistics import mean


def install(g):
    original_api = g['api']
    original_evaluate = g['evaluate']
    original_evidence = g['evidence']
    original_integrated = g['integrated_report']
    original_provider = g['provider_review']
    original_report = g['report_v3']
    prices, diagnostics, watch = {}, {}, []
    budget = max(1, min(8, int(os.getenv('SEC_REQUEST_BUDGET', '3'))))
    os.environ['SEC_TARGET_BUDGET'] = str(budget)
    g['FEED'] = os.getenv('ALPACA_FEED', 'iex').lower()
    if g['FEED'] not in ('iex', 'sip'):
        raise ValueError('ALPACA_FEED must be iex or sip')

    def api(path, **params):
        result = original_api(path, **params)
        if path == 'snapshots':
            for symbol, snap in result.items():
                trade = snap.get('latestTrade') or {}
                if trade.get('p'):
                    prices[symbol] = {'price': trade['p'], 'timestamp': trade.get('t')}
        return result

    def evaluate(*args, **kwargs):
        row = original_evaluate(*args, **kwargs)
        if row.get('status') != 'OK':
            return row
        gap, change = row['vwap_gap_pct'], row['price_change_15m']
        rvol = row.get('same_time_rvol') or 0
        if gap < -3 and rvol >= 3:
            state = 'SELL_PRESSURE_OR_ABSORPTION_UNVERIFIED'
        elif gap >= -1 and row['low_defense'] and change >= 0:
            state = 'ACCUMULATION_CANDIDATE'
        else:
            state = 'NEUTRAL_OR_UNVERIFIED'
        row['flow_state'] = state
        row['quiet_accumulation'] = bool(row['quiet_accumulation'] and state == 'ACCUMULATION_CANDIDATE')
        if gap < -3:
            row['score'] = max(0, row['score'] - 20)
        return row

    def evidence(body, url):
        out = []
        form4 = bool(re.search(r'FORM\s*4\b|STATEMENT OF CHANGES IN BENEFICIAL OWNERSHIP', body, re.I)) or '/xslF345' in url
        for row in original_evidence(body, url):
            cat, excerpt = row['category'], row['excerpt']
            if form4 and cat != 'INSIDER':
                continue
            if cat in ('WARRANT', 'FLOOR_RESET', 'CONVERTIBLE') and re.search(r'Table II|Title of Derivative Security|employee[s]?|stock options|equity incentive plan|preferred stock, debt securities, warrants', excerpt, re.I):
                continue
            if cat == 'FLOOR_RESET' and not re.search(r'floor price|reset price|repricing|conversion price|warrant', excerpt, re.I):
                continue
            row['verification'] = 'UNVERIFIED_TEXT_LEAD'
            out.append(row)
        return out

    def main():
        dt, at, batches, bars = (g[k] for k in ('dt','at','batches','bars'))
        now = g['datetime'].now(g['ET']).replace(second=0, microsecond=0)
        cal = g['paper']('calendar', start=(now.date()-timedelta(days=60)).isoformat(), end=now.date().isoformat())
        cal = sorted([c for c in cal if at(c['date'],'04:00') <= now], key=lambda c:c['date'])[-35:]
        if len(cal)<21: raise RuntimeError('Insufficient calendar')
        day, prev = cal[-1]['date'], cal[-2]['date']
        phase = next((k for k,(a,b) in g['phases'](cal[-1]).items() if a<=now<b), None)
        feed = g['FEED']
        assets = g['paper']('assets',status='active',asset_class='us_equity')
        symbols = [a['symbol'] for a in assets if a['exchange'] in ('NASDAQ','NYSE') and a.get('tradable') and not re.search(r'\b(warrants?|units?|preferred|rights?|etf|etn)\b',a['name'],re.I)]
        g['SCAN_UNIVERSE'][:] = symbols
        counts, statuses = Counter(), Counter()
        candidates, previous, missing, fallback = {}, {}, [], {}
        def isday(z, day):
            return bool(z.get('t') and dt(z['t']).date().isoformat()==day)
        def accept(s, x, prior):
            if not prior.get('c'):
                counts['previous_close_missing'] += 1
                return
            close = prior['c']; pv = prior.get('v',0); pdollar = pv*(prior.get('vw') or close)
            if .1<=close<=5 and pv>=10000 and pdollar>=10000:
                previous[s]={'ticker':s,'price':close,'price_date':prev,'previous_volume':pv,'previous_dollar_volume':round(pdollar,2),'status':'PREVIOUS_SESSION_WATCH_ONLY'}
            if not phase:
                counts['outside_session'] += 1; return
            t=x.get('latestTrade') or {}; d=x.get('dailyBar') or {}
            if not isday(t,day) or not timedelta(minutes=-1)<=now-dt(t['t'])<=timedelta(minutes=5):
                counts['trade_missing_or_stale']+=1
                counts['trade_missing' if not t.get('t') else 'trade_stale']+=1
                if .1<=close<=5:
                    fallback[s]=close
                return
            if not .1<=t.get('p',0)<=5:
                counts['price_excluded']+=1; return
            v=d.get('v',0) if isday(d,day) else 0
            dollar=v*(d.get('vw') or d.get('c') or 0)
            # Fresh trades qualify for minute validation even without prior liquidity.
            candidates[s]=(close,v if phase=='REGULAR' else None)
        for batch in batches(symbols,100):
            try: snaps=api('snapshots',symbols=','.join(batch),feed=feed)
            except Exception as e:
                counts['snapshot_error_symbols']+=len(batch); print('SNAPSHOT ERROR',type(e).__name__); continue
            counts['snapshot_missing']+=len(set(batch)-set(snaps))
            for s,x in snaps.items():
                prior=next((z for z in (x.get('dailyBar') or {},x.get('prevDailyBar') or {}) if isday(z,prev) and z.get('c')),None)
                if prior: accept(s,x,prior)
                else: missing.append((s,x))
        for batch in batches(missing,100):
            try: hist=bars([s for s,x in batch],timeframe='1Day',start=at(prev,'00:00').isoformat(),end=at(day,'00:00').isoformat(),adjustment='split')
            except Exception as e:
                counts['previous_close_fetch_error']+=len(batch); continue
            for s,x in batch:
                prior=next((b for b in hist.get(s,[]) if isday(b,prev)),{})
                if prior: counts['previous_close_recovered']+=1
                accept(s,x,prior)
        # Query only the current session first, then fetch history for liquid, fresh matches.
        if phase and fallback:
            a,b=g['phases'](cal[-1])[phase]
            for batch in batches(list(fallback),100):
                try:
                    recent=bars(batch,timeframe='1Min',start=max(a,now-timedelta(minutes=30)).isoformat(),end=now.isoformat(),adjustment='split')
                except Exception as e:
                    counts['fallback_fetch_error']+=len(batch); continue
                for symbol in batch:
                    cur=sorted([x for x in recent.get(symbol,[]) if a<=dt(x['t'])<now],key=lambda x:x['t'])
                    if not cur:
                        counts['fallback_no_bars']+=1; continue
                    if now-dt(cur[-1]['t'])>timedelta(minutes=5):
                        counts['fallback_stale']+=1; continue
                    if not .1<=cur[-1]['c']<=5:
                        counts['fallback_price_excluded']+=1; continue
                    if len(cur)<6 or g['vol'](cur)<1000:
                        counts['fallback_sparse']+=1; continue
                    candidates[symbol]=(fallback[symbol],None)
                    counts['fallback_recovered']+=1
        daily, results = {}, []
        for batch in batches(list(candidates),100):
            try: data=bars(batch,timeframe='1Day',start=at(cal[0]['date'],'00:00').isoformat(),adjustment='split')
            except Exception: data={}
            for s in batch:
                vs=[x['v'] for x in sorted(data.get(s,[]),key=lambda x:x['t']) if dt(x['t']).date().isoformat()<day][-20:]
                daily[s]=g['ratio'](candidates[s][1],mean(vs)) if len(vs)==20 and candidates[s][1] is not None else None
        for batch in batches(list(candidates),10):
            try: data=bars(batch,timeframe='1Min',start=at(cal[0]['date'],'04:00').isoformat(),end=now.isoformat(),adjustment='split')
            except Exception as e:
                statuses['FETCH_ERROR']+=len(batch); print('MINUTE ERROR',type(e).__name__); continue
            for s in batch:
                try:
                    raw=sorted(data.get(s,[]),key=lambda x:x['t'])
                    row=evaluate(s,raw,cal,phase,now,candidates[s][0],daily[s])
                    statuses[row['status']]+=1
                    if row['status']!='OK' or not .1<=row['price']<=5: continue
                    a,b=g['phases'](cal[-1])[phase]
                    cur=[x for x in raw if a<=dt(x['t'])<min(now,b)]
                    if g['vol'](cur)<10000 or g['cash'](cur)<10000:
                        statuses['CURRENT_LIQUIDITY_LOW']+=1; continue
                    row['market_cap']='UNKNOWN'; results.append(row)
                except Exception as e:
                    statuses['ERROR']+=1; print('EVALUATE ERROR',s,type(e).__name__)
        watch[:]=sorted(previous.values(),key=lambda x:x['previous_dollar_volume'],reverse=True)[:30] if not results else []
        diagnostics.update(feed=feed,phase=phase,universe=len(symbols),liquidity_matches=len(candidates),filters=dict(counts),minute_status=dict(statuses),valid_results=len(results),status='VALID_OBSERVATIONS' if results else 'NO_VALID_LIVE_ANALYSIS')
        print('V17 DIAGNOSTICS:',diagnostics)
        g['enrich'](results,day)
        p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8')); data['v15_diagnostics']=diagnostics; data['v16_diagnostics']=diagnostics; data['v17_diagnostics']=diagnostics; data['previous_session_watch']=watch; p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')

    def report_v3():
        original_report()
        p=Path('radar_report_ko.md'); p.write_text(p.read_text(encoding='utf-8').replace('레이더 V13','레이더 V17').replace(' / IEX',' / '+g['FEED'].upper()),encoding='utf-8')

    def provider_review():
        remaining=budget-g['TARGET_REQUESTS']
        if g['TARGET_STOP'] or remaining<=0:
            p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8')); data['provider_review']={'status':'SKIPPED_ACCESS_ERROR_OR_SHARED_BUDGET','requests':0,'filings':[],'documents':[]}; p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8'); return
        old=os.environ.get('SEC_REQUEST_BUDGET'); os.environ['SEC_REQUEST_BUDGET']=str(remaining)
        try: original_provider()
        finally:
            if old is None: os.environ.pop('SEC_REQUEST_BUDGET',None)
            else: os.environ['SEC_REQUEST_BUDGET']=old

    def integrated_report():
        original_integrated()
        p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8')); v=data['v12']; kept=[]; excluded=[]
        now=g['datetime'].now(g['ET'])
        for item in v['candidates']:
            snap=prices.get(item['ticker'],{}); market=item.get('market',{}); price=market.get('price') or snap.get('price'); stamp=market.get('last_bar') or snap.get('timestamp')
            fresh=bool(stamp and timedelta(minutes=-1)<=now-g['dt'](stamp)<=timedelta(minutes=5))
            item.update(price_filter='UNKNOWN' if price is None or not fresh else 'PASS' if .1<=price<=5 else 'FAIL',market_cap='UNKNOWN',snapshot=snap,final_status='보류')
            (kept if item['price_filter']=='PASS' else excluded).append(item)
        v['candidates']=kept; v['china_sample']=[x for x in v['china_sample'] if x['ticker'] in {i['ticker'] for i in kept}]
        data['v14']={'candidates':kept,'excluded_or_unverified':excluded,'verified_entry_count':0,'market_cap_filter':'UNAVAILABLE','contract_effectiveness':'UNVERIFIED'}
        data['v15']=dict(data['v14'],diagnostics=diagnostics,previous_session_watch=watch); data['v16']=data['v15']; data['v17']=data['v15']
        p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        lines=['\n## V17 최종 데이터 진단','가격 $0.10~$5 / 시총 미확인: 검증 소형주 0건',f"데이터: {diagnostics.get('status')} / {diagnostics.get('feed')} / {diagnostics.get('phase')}",f"필터 진단: {diagnostics.get('filters')}",f"분봉 진단: {diagnostics.get('minute_status')}",f"외부 SEC 요청: {g['TARGET_REQUESTS']+data.get('provider_review',{}).get('requests',0)}/{budget}"]
        for item in kept[:10]:
            r=item.get('market',{}); lines.append(f"- {item['ticker']} | {item['category']} | {r.get('flow_state','미확인')} | 점수 {r.get('score','미확인')} | 시총 미확인 / 보류")
        lines.append('제외 또는 가격 미확인: '+(', '.join(x['ticker'] for x in excluded) or '없음'))
        if watch:
            lines.append('### 전일 유동성 기반 예비 관찰 (실시간 신호 아님)')
            for x in watch[:10]: lines.append(f"- {x['ticker']} | {x['price_date']} 종가 ${x['price']} | 전일 거래대금 ${x['previous_dollar_volume']:,.0f}")
        lines.append('진입 최적 확정 0건. 시총·CTB·계약 효력 미검증. IEX 프리장 데이터 확보 보장 없음. 23시간 데이터 미지원.')
        report='\n'.join(lines)+'\n'
        with open('radar_report_ko.md','a',encoding='utf-8') as f: f.write(report)
        if os.getenv('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f: f.write(report)
        print(report)

    g.update(api=api,evaluate=evaluate,evidence=evidence,main=main,report_v3=report_v3,provider_review=provider_review,integrated_report=integrated_report)
