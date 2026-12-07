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
    for c in calendar[:-1][::-1]:
        a,b=phases(c)[phase]
        if a+elapsed>b: continue
        hist=cut(c['date'],a,a+elapsed)
        if hist: baseline.append(vol(hist))
        if len(baseline)==20: break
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
    cal=sorted([c for c in cal if at(c['date'],'04:00')<now],key=lambda c:c['date'])[-26:]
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
    enrich(results,day)

# Public-source screening; matches are evidence leads, not legal conclusions.
from html.parser import HTMLParser
from datetime import date
SEC_AGENT=os.getenv('SEC_USER_AGENT','')
PATTERNS={
 'ATM':r'at.the.market|sales agreement', 'SEPA_ELOC':r'standby equity purchase|equity line of credit|equity purchase agreement',
 'CONVERTIBLE':r'convertible (?:note|debenture|preferred|debt)', 'WARRANT':r'warrants?',
 'FLOOR_RESET':r'floor price|reset price|repricing|conversion price|exercise price',
 'LISTING':r'minimum bid price|delisting|listing compliance|deficiency notice',
 'SPLIT':r'reverse (?:stock |share )?(?:split|consolidation)', 'CASH':r'going concern|liquidity shortfall|working capital deficit',
 'RESALE':r'resale|selling stockholders|selling shareholders', 'RW':r'withdrawal of registration|withdraw the registration',
 'INSIDER':r'beneficial ownership|insider purchase', 'EVENT':r'clinical trial|FDA|PDUFA|merger agreement|definitive agreement|annual meeting|special meeting|earnings release',
 'CAPITAL_EVENT':r'redemption|repayment|termination of|lock.up|registration rights'}
class Plain(HTMLParser):
    def __init__(self): super().__init__(); self.parts=[]
    def handle_data(self,d): self.parts.append(d)
def public(url,as_json=True):
    if not SEC_AGENT or '@' not in SEC_AGENT: raise RuntimeError('SEC_USER_AGENT contact email required')
    time.sleep(.15)
    req=urllib.request.Request(url,headers={'User-Agent':SEC_AGENT,'Accept-Encoding':'identity'})
    with urllib.request.urlopen(req,timeout=25) as r:
        data=r.read(8_000_000)
    return json.loads(data) if as_json else data.decode('utf-8','replace')
def evidence(body,url):
    p=Plain(); p.feed(body); txt=re.sub(r'\s+',' ',' '.join(p.parts)); out=[]
    for key,pattern in PATTERNS.items():
        for m in list(re.finditer(pattern,txt,re.I))[:2]:
            out.append({'category':key,'excerpt':txt[max(0,m.start()-110):m.end()+180],'url':url})
    return out

def sec_screen(symbol,cik,asof):
    result={'symbol':symbol,'cik':cik,'status':'REVIEW_REQUIRED','evidence':[], 'filings':[], 'errors':[], 'current_issuance_capacity':'UNKNOWN','contract_price':'UNKNOWN','listing_deadline':'UNKNOWN','unused_split_authority':'UNKNOWN','short_interest_ctb':'UNKNOWN','event_dates':'UNKNOWN'}
    if not cik: return dict(result,status='CIK_UNAVAILABLE')
    sub=public(f'https://data.sec.gov/submissions/CIK{int(cik):010d}.json')
    result['country_hint']=sub.get('addresses',{}).get('business',{}).get('stateOrCountryDescription')
    f=sub['filings']['recent']; cutoff=(date.fromisoformat(asof)-timedelta(days=120)).isoformat()
    forms={'8-K','6-K','10-Q','10-K','20-F','S-1','S-3','F-1','F-3','424B3','424B5','425','RW','4','144','DEF 14A','PRE 14A','DEFM14A','SC 13D','SC 13G','EFFECT'}
    indices=[i for i,form in enumerate(f['form']) if cutoff<=f['filingDate'][i]<=asof and (form in forms or form.removesuffix('/A') in forms)][:8]
    for i in indices:
        base=f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{f["accessionNumber"][i].replace("-","")}/'
        url=base+f['primaryDocument'][i]; result['filings'].append({'form':f['form'][i],'date':f['filingDate'][i],'url':url})
        try:
            result['evidence']+=evidence(public(url,False),url)
            if f['form'][i] in ('8-K','6-K','S-1','F-1','S-3','F-3'):
                index=public(base+'index.json')
                names=[x['name'] for x in index['directory']['item'] if re.search(r'(?:ex|exhibit)[-_]?10',x['name'],re.I) and x['name'].endswith(('.htm','.html'))][:3]
                for name in names: result['evidence']+=evidence(public(base+name,False),base+name)
        except Exception as e: result['errors'].append(str(e))
    result['coverage']='Recent 120 days, up to 8 filings and 3 named EX10 exhibits per selected filing; not exhaustive'
    return result

def news_screen(symbol):
    try:
        data=get('https://data.alpaca.markets/v1beta1/news?'+urllib.parse.urlencode({'symbols':symbol,'limit':10,'sort':'desc'}))
        return {'status':'HEADLINES_ONLY','items':[{'headline':n.get('headline'),'date':n.get('created_at'),'url':n.get('url')} for n in data.get('news',[])]}
    except Exception as e: return {'status':'UNAVAILABLE','reason':str(e)}

def enrich(results,asof):
    # Deduplicate by symbol and keep initial candidates separate from re-ignition.
    selected={}
    for r in sorted(results,key=lambda x:(bool(x.get('quiet_accumulation')),bool(x.get('volume_first')),x.get('score',0)),reverse=True):
        if (r.get('quiet_accumulation') or r.get('volume_first') or r.get('reignition_watch')) and r['symbol'] not in selected: selected[r['symbol']]=r
    chosen=list(selected.values())[:10]
    mapping={}; error=None
    try: mapping={x['ticker']:x['cik_str'] for x in public('https://www.sec.gov/files/company_tickers.json').values()}
    except Exception as e: error=str(e)
    output=[]
    for r in chosen:
        s=r['symbol']
        try: sec=sec_screen(s,mapping.get(s),asof) if not error else {'status':'UNAVAILABLE','reason':error}
        except Exception as e: sec={'status':'UNAVAILABLE','reason':str(e)}
        item={'market':r,'sec':sec,'news':news_screen(s),'final_status':'MANUAL_VERIFICATION_REQUIRED'}
        output.append(item)
        print('=== STRUCTURE REVIEW',s,'==='); emit(item)
    with open('radar_report.json','w',encoding='utf-8') as f: json.dump({'session':asof,'market_results':results,'structure_candidates':output},f,ensure_ascii=False,indent=2)
    print('STRUCTURE REVIEW COUNT:',len(output))

if __name__=='__main__': main()
