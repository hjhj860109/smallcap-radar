import os, json, re, urllib.request, urllib.parse, time
from datetime import datetime, timedelta
from statistics import mean
from zoneinfo import ZoneInfo
ET=ZoneInfo('America/New_York')
FEED='iex'

def get(url):
    req=urllib.request.Request(url,headers={'APCA-API-KEY-ID':os.environ['ALPACA_API_KEY'],'APCA-API-SECRET-KEY':os.environ['ALPACA_SECRET_KEY']})
    for i in range(4):
        try:
            with urllib.request.urlopen(req,timeout=60) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429,500,502,503,504) or i==3: raise
            time.sleep(2**i)

def api(path,**p): return get('https://data.alpaca.markets/v2/stocks/'+path+'?'+urllib.parse.urlencode(p))
def paper(path,**p): return get('https://paper-api.alpaca.markets/v2/'+path+'?'+urllib.parse.urlencode(p))
def dt(s): return datetime.fromisoformat(s.replace('Z','+00:00')).astimezone(ET)
def at(day,h): return datetime.fromisoformat(day+'T'+h).replace(tzinfo=ET)
def batches(xs,n):
    for i in range(0,len(xs),n): yield xs[i:i+n]
def bars(symbols,**p):
    out={}
    p.update(symbols=','.join(symbols),feed=FEED,limit=10000)
    while True:
        d=api('bars',**p)
        for s,b in (d.get('bars') or {}).items(): out.setdefault(s,[]).extend(b)
        if not d.get('next_page_token'): return out
        p['page_token']=d['next_page_token']
def vol(b): return sum(x['v'] for x in b)
def cash(b): return sum(x['v']*(x.get('vw') or x['c']) for x in b)
def ratio(a,b): return round(a/b,3) if b>0 else None
def phases(c):
    d=c['date']; return {'PRE':(at(d,'04:00'),at(d,c['open'])),'REGULAR':(at(d,c['open']),at(d,c['close'])),'AFTER':(at(d,c['close']),at(d,'20:00'))}
def emit(x): print(json.dumps(x,ensure_ascii=False))

def evaluate(s, raw, calendar, phase, end, previous_close, daily_rvol):
    current=calendar[-1]; start,stop=phases(current)[phase]
    end=min(end,stop); elapsed=end-start
    row={'symbol':s,'phase':phase,'asof':end.isoformat(),'daily_rvol':daily_rvol,'feed':FEED}
    if elapsed<timedelta(minutes=30): return dict(row,status='SESSION_TOO_SHORT')
    byday={}
    for x in raw:
        t=dt(x['t']); byday.setdefault(t.date().isoformat(),[]).append((t,x))
    def cut(day,a,b): return [x for t,x in byday.get(day,[]) if a<=t<b]
    day=current['date']; cur=cut(day,start,end)
    if not cur: return dict(row,status='NO_SESSION_BARS')
    last=max(dt(x['t']) for x in cur)
    if end-last>timedelta(minutes=5): return dict(row,status='STALE_MINUTE_DATA',last_bar=last.isoformat())
    def w(n,offset=0): return cut(day,max(start,end-timedelta(minutes=n+offset)),end-timedelta(minutes=offset))
    recent=w(15); prior=w(15,15)
    if len(recent)<3 or len(prior)<3: return dict(row,status='INSUFFICIENT_BARS')
    baseline=[]
    for c in calendar[:-1][-20:]:
        a,b=phases(c)[phase]
        if a+elapsed>b: continue
        hist=cut(c['date'],a,a+elapsed)
        if hist: baseline.append(vol(hist))
    rvol=ratio(vol(cur),mean(baseline)) if len(baseline)==20 else None
    price=recent[-1]['c']; change=(price/recent[0]['o']-1)*100
    low=min(x['l'] for x in recent); high=max(x['h'] for x in recent)
    spread=(high/low-1)*100
    oldspread=(max(x['h'] for x in prior)/min(x['l'] for x in prior)-1)*100
    vwap=cash(cur)/vol(cur); older=cut(day,start,end-timedelta(minutes=15))
    oldvwap=cash(older)/vol(older) if vol(older) else None
    row.update(status='OK',price=price,change_pct=round((price/previous_close-1)*100,2),same_time_rvol=rvol,baseline_sessions=len(baseline),session_vwap=round(vwap,6),vwap_gap_pct=round((price/vwap-1)*100,2),price_change_15m=round(change,2),low_defense=low>=min(x['l'] for x in prior),compression=spread<=oldspread,last_bar=last.isoformat())
    for n in (1,5,15):
        a,b=w(n),w(n,n); row.update({f'volume_{n}m':vol(a),f'acceleration_{n}m':ratio(vol(a),vol(b)),f'dollar_volume_{n}m':round(cash(a),2),f'dollar_acceleration_{n}m':ratio(cash(a),cash(b))})
    for n in (5,15,30):
        a=w(n); row[f'price_range_{n}m']=round((max(x['h'] for x in a)/min(x['l'] for x in a)-1)*100,2) if a else None
    a5=row['acceleration_5m'] or 0; a15=row['acceleration_15m'] or 0; d5=row['dollar_acceleration_5m'] or 0
    persistence=vol(w(5))>=vol(w(5,5))>=vol(w(5,10))>0
    recovery=bool(oldvwap and recent[0]['o']<oldvwap and price>=vwap)
    score=sum([20*(a5>=2),15*(a15>=1.5),15*(d5>=2),10*(abs(change)<=2),10*(spread<=3),10*row['low_defense'],5*row['compression'],5*persistence,5*(price>=vwap),5*recovery])
    first=a5>=2 and abs(change)<=3 and vol(w(5))>=1000
    quiet=first and score>=70 and spread<=3 and row['low_defense'] and cash(w(5))>=2000 and abs(row['change_pct'])<=10
    earlier=cut(day,start,end-timedelta(minutes=30)); peak=max((x['h'] for x in earlier),default=0)
    reignition=bool(peak>=previous_close*1.15 and price<=peak*.97 and price>=vwap and a5>=2 and row['low_defense'])
    row.update(score=score,volume_persistence=persistence,vwap_recovery=recovery,volume_first=first,quiet_accumulation=quiet,reignition_watch=reignition,closing_window=phase=='REGULAR' and stop-end<=timedelta(minutes=15))
    return row

def main():
    now=datetime.now(ET).replace(second=0,microsecond=0)
    cal=paper('calendar',start=(now.date()-timedelta(days=60)).isoformat(),end=now.date().isoformat())
    cal=sorted([c for c in cal if at(c['date'],'04:00')<now],key=lambda c:c['date'])[-21:]
    if len(cal)<21: raise RuntimeError('Insufficient calendar')
    day=cal[-1]['date']; prev=cal[-2]['date']; print('TARGET SESSION:',day,'PREVIOUS:',prev,'FEED:',FEED)
    assets=paper('assets',status='active',asset_class='us_equity')
    symbols=[a['symbol'] for a in assets if a['exchange'] in ('NASDAQ','NYSE') and a.get('tradable') and not re.search(r'\b(warrants?|units?|preferred|rights?|etf|etn)\b',a['name'],re.I)]
    candidates={}; print('FILTERED STOCKS:',len(symbols))
    for batch in batches(symbols,100):
        for s,x in api('snapshots',symbols=','.join(batch),feed=FEED).items():
            t=x.get('latestTrade') or {}; d=x.get('dailyBar') or {}; p=x.get('prevDailyBar') or {}
            if not all(z.get('t') for z in (t,d,p)): continue
            if dt(t['t']).date().isoformat()!=day or dt(d['t']).date().isoformat()!=day or dt(p['t']).date().isoformat()!=prev: continue
            price=t.get('p',0); close=p.get('c',0); v=d.get('v',0); vw=d.get('vw') or 0
            if .1<=price<=5 and close>0 and v>=10000 and v*vw>=10000: candidates[s]=(close,v)
    print('LIQUIDITY MATCHES:',len(candidates))
    daily={}; ranked=[]
    for batch in batches(list(candidates),100):
        data=bars(batch,timeframe='1Day',start=at(cal[0]['date'],'00:00').isoformat(),adjustment='split')
        for s in batch:
            vs=[x['v'] for x in sorted(data.get(s,[]),key=lambda x:x['t']) if dt(x['t']).date().isoformat()<day][-20:]
            r=ratio(candidates[s][1],mean(vs)) if len(vs)==20 else None
            daily[s]=r; ranked.append({'symbol':s,'daily_rvol':r,'rvol_level':max([n for n in (2,3,5,10,30,50) if r is not None and r>=n],default=0)})
    print('=== RVOL TOP 30 ===')
    for x in sorted(ranked,key=lambda x:x['daily_rvol'] or 0,reverse=True)[:30]: emit(x)
    results=[]; skipped=0; errors=0
    # Scan all liquidity-qualified symbols, not only daily RVOL leaders.
    for batch in batches(list(candidates),10):
        try: data=bars(batch,timeframe='1Min',start=at(cal[0]['date'],'04:00').isoformat(),end=min(now,at(day,'20:00')).isoformat(),adjustment='split')
        except Exception as e:
            errors+=len(batch); print('BATCH ERROR:',str(e)); continue
        for s in batch:
            for phase,(a,b) in phases(cal[-1]).items():
                if now<=a: continue
                try: row=evaluate(s,data.get(s,[]),cal,phase,min(now,b),candidates[s][0],daily[s])
                except Exception as e: row={'symbol':s,'phase':phase,'status':'ERROR','reason':str(e)}
                if row['status']=='OK': results.append(row)
                else: skipped+=1
                emit(row)
    print('MINUTE SCAN SKIPPED:',skipped,'FETCH ERROR SYMBOLS:',errors,'VALID SESSION RESULTS:',len(results))
    for key,label in [('volume_first','VOLUME FIRST'),('quiet_accumulation','QUIET ACCUMULATION'),('reignition_watch','REIGNITION')]:
        found=sorted([r for r in results if r[key]],key=lambda r:r['score'],reverse=True)
        print('=== '+label+' TOP 10 ==='); print(label+' COUNT:',len(found))
        for r in found[:10]: emit(r)
    if not results: print('NO VALID MINUTE ANALYSIS')
if __name__=='__main__': main()
