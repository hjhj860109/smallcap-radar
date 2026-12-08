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
    # Penalize weak cumulative volume; retain local acceleration as a separate signal.
    if rvol is None: score=min(score,65)
    elif rvol<0.5: score=min(score,55)
    elif rvol<1: score=min(score,70)
    if phase=='REGULAR' and stop-end<=timedelta(minutes=15): score=max(0,score-10)
    first=a5>=2 and rvol is not None and rvol>=3 and abs(change)<=3 and vol(w(5))>=1000 and abs(row['change_pct'])<=10
    quiet=first and rvol is not None and rvol>=3 and score>=70 and spread<=3 and row['low_defense'] and cash(w(5))>=2000 and abs(row['change_pct'])<=10
    earlier=cut(day,start,end-timedelta(minutes=30)); peak=max((x['h'] for x in earlier),default=0)
    reignition=bool(peak>=previous_close*1.15 and price<=peak*.97 and price>=vwap and a5>=2 and row['low_defense'])
    row.update(score=score,volume_persistence=persistence,vwap_recovery=recovery,volume_first=first,quiet_accumulation=quiet,reignition_watch=reignition,closing_window=phase=='REGULAR' and stop-end<=timedelta(minutes=15))
    return row

SCAN_UNIVERSE=[]

def main():
    now=datetime.now(ET).replace(second=0,microsecond=0)
    cal=paper('calendar',start=(now.date()-timedelta(days=60)).isoformat(),end=now.date().isoformat())
    cal=sorted([c for c in cal if at(c['date'],'04:00')<now],key=lambda c:c['date'])[-35:]
    if len(cal)<21: raise RuntimeError('Insufficient calendar')
    day=cal[-1]['date']; prev=cal[-2]['date']; print('TARGET SESSION:',day,'PREVIOUS:',prev,'FEED:',FEED)
    assets=paper('assets',status='active',asset_class='us_equity')
    symbols=[a['symbol'] for a in assets if a['exchange'] in ('NASDAQ','NYSE') and a.get('tradable') and not re.search(r'\b(warrants?|units?|preferred|rights?|etf|etn)\b',a['name'],re.I)]
    SCAN_UNIVERSE.extend(symbols)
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
                if row['status']=='ERROR': emit(row)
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
SEC_BLOCKED=set()
SEC_ACCESS=[]
SEC_CACHE={}
def public(url,as_json=True):
    if not SEC_AGENT or '@' not in SEC_AGENT: raise RuntimeError('SEC_USER_AGENT contact email required')
    host=urllib.parse.urlsplit(url).hostname
    key=(url,as_json)
    if key in SEC_CACHE: return SEC_CACHE[key]
    if host in SEC_BLOCKED: raise RuntimeError(f'{host}: access suspended for this run after HTTP 403/429')
    time.sleep(.25)
    req=urllib.request.Request(url,headers={'User-Agent':SEC_AGENT,'Accept-Encoding':'identity','Accept':'application/json' if as_json else '*/*'})
    try:
        with urllib.request.urlopen(req,timeout=25) as r:
            data=r.read(8_000_001)
        if len(data)>8_000_000: raise RuntimeError('SEC response exceeds configured size limit')
        value=json.loads(data) if as_json else data.decode('utf-8','replace')
        SEC_CACHE[key]=value
        SEC_ACCESS.append({'url':url,'status':'OK'})
        return value
    except urllib.error.HTTPError as e:
        SEC_ACCESS.append({'url':url,'status':str(e.code)})
        if e.code in (403,429): SEC_BLOCKED.add(host)
        raise
    except Exception as e:
        SEC_ACCESS.append({'url':url,'status':'ERROR','reason':str(e)})
        raise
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

# V13: targeted fallback, separate bounded budget shared by candidates.
TARGET_REQUESTS=0
TARGET_STOP=False
def targeted_request(url,payload=None):
    global TARGET_REQUESTS,TARGET_STOP
    key=os.getenv('SEC_API_KEY','').strip()
    if not key: raise RuntimeError('SEC_API_KEY missing')
    if TARGET_STOP: raise RuntimeError('provider suspended after access error')
    if TARGET_REQUESTS>=max(1,min(30,int(os.getenv('SEC_TARGET_BUDGET','12')))):
        raise RuntimeError('target budget exhausted')
    TARGET_REQUESTS+=1
    req=urllib.request.Request(url,data=json.dumps(payload).encode() if payload is not None else None,headers={'Authorization':key,'Content-Type':'application/json','Accept-Encoding':'identity'})
    try:
        with urllib.request.urlopen(req,timeout=30) as response:
            if payload is not None: return decode_provider_response(response)
            import gzip,zlib
            raw=response.read(8_000_001)
            if len(raw)>8_000_000: raise ValueError('document too large')
            enc=response.headers.get('Content-Encoding','').lower()
            if enc=='gzip' or raw.startswith(b'\x1f\x8b'): raw=gzip.decompress(raw)
            elif enc=='deflate': raw=zlib.decompress(raw)
            elif enc not in ('','identity'): raise ValueError('unsupported encoding')
            return raw.decode('utf-8-sig')
    except urllib.error.HTTPError as e:
        if e.code in (401,402,403,429): TARGET_STOP=True
        raise

def targeted_screen(symbol,asof,previous):
    result=dict(previous)
    result['errors']=list(previous.get('errors',[]))
    result['filings']=list(previous.get('filings',[]))
    result['evidence']=list(previous.get('evidence',[]))
    result['provider_documents']=[]
    result['source']='SEC_API_FALLBACK'
    try:
        if not re.fullmatch(r'[A-Z0-9.\-]+',symbol): raise ValueError('invalid ticker')
        cutoff=(date.fromisoformat(asof)-timedelta(days=120)).isoformat()
        q=f'ticker:"{symbol}" AND filedAt:[{cutoff} TO {asof}T23:59:59-05:00]'
        obj=targeted_request('https://api.sec-api.io',{'query':{'query_string':{'query':q}},'from':'0','size':'20','sort':[{'filedAt':{'order':'desc'}}]})
        if not isinstance(obj.get('filings'),list): raise ValueError('unexpected response')
        forms={'8-K','6-K','S-1','S-3','F-1','F-3','424B3','424B5','10-Q','10-K','20-F','RW','4','PRE 14A','DEF 14A','EFFECT'}
        rows=[f for f in obj['filings'] if f.get('ticker')==symbol and str(f.get('formType','')).removesuffix('/A') in forms]
        for f in rows:
            u=f.get('linkToFilingDetails')
            if u not in {x.get('url') for x in result['filings']}: result['filings'].append({'form':f.get('formType'),'date':f.get('filedAt'),'url':u})
        for f in rows[:1]:
            urls=[('PRIMARY',f.get('linkToFilingDetails'))]
            for d in (f.get('documentFormatFiles') or [])+(f.get('dataFiles') or []):
                if re.match(r'EX-?(?:10|4|99)(?:\.|$)',str(d.get('type','')),re.I):
                    urls.append(('EXHIBIT',d.get('documentUrl')))
                    if len(urls)>=3: break
            for kind,url in urls:
                try:
                    u=urllib.parse.urlsplit(url or '')
                    if u.scheme!='https' or u.hostname!='www.sec.gov' or not u.path.lower().startswith('/archives/edgar/data/'): raise ValueError('invalid SEC URL')
                    body=targeted_request('https://archive.sec-api.io/'+u.path[len('/Archives/edgar/data/'):])
                    if len(body)<=100: raise ValueError('short response')
                    result['evidence']+=evidence(body,url)
                    result['provider_documents'].append({'kind':kind,'url':url})
                except Exception as e: result['errors'].append(str(e))
        result['status']='FALLBACK_PARTIAL' if result['provider_documents'] else 'FALLBACK_LIST_ONLY'
    except Exception as e:
        result['errors'].append(str(e)); result['status']='UNAVAILABLE'
    result['coverage']='Targeted 120-day query, latest 20 records, up to one primary and two exhibits; not exhaustive'
    return result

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
        if sec.get('reason') and not sec.get('errors'): sec['errors']=[sec['reason']]
        if sec.get('status') in ('UNAVAILABLE','CIK_UNAVAILABLE') or sec.get('errors'):
            sec=targeted_screen(s,asof,sec)
        item={'market':r,'sec':sec,'news':news_screen(s),'final_status':'MANUAL_VERIFICATION_REQUIRED'}
        output.append(item)
        print('=== STRUCTURE REVIEW',s,'==='); emit(item)
    with open('radar_report.json','w',encoding='utf-8') as f: json.dump({'session':asof,'market_results':results,'structure_candidates':output},f,ensure_ascii=False,indent=2)
    print('STRUCTURE REVIEW COUNT:',len(output))




# V3: evidence-first Korean report, independent geographic hints and event leads.
from pathlib import Path

def event_leads(sec, today):
    out=[]
    for e in sec.get('evidence',[]):
        if e['category'] not in ('EVENT','LISTING','SPLIT','CAPITAL_EVENT'): continue
        for m in re.finditer(r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2},? \d{4}\b',e['excerpt'],re.I):
            try: d=datetime.strptime(m.group().replace(',',''),'%B %d %Y').date()
            except ValueError: continue
            delta=(d-today).days
            if 0<=delta<=30:
                item={'date':str(d),'days':delta,'window':'D+7' if delta<=7 else 'D+30','status':'DATE_MENTION_ONLY','source':e['url'],'excerpt':e['excerpt']}
                if item not in out: out.append(item)
    return out

def report_v3():
    p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8'))
    today=datetime.now(ET).date(); lines=['# 미국 소형주 레이더 V13',f"기준 거래일: {data['session']} / 작성: {datetime.now(ET).isoformat()} / IEX",'점수는 수급 휴리스틱이며 상승 확률이 아님. SEC는 근거 후보 수집 단계.','']
    rows=data['market_results']; selected=data['structure_candidates']
    for label,key in [('급등 전 거래량','volume_first'),('조용한 매집 의심','quiet_accumulation'),('급등 후 재상승','reignition_watch')]:
        lines.extend(['## '+label]); seen=set()
        for r in sorted(rows,key=lambda x:x['score'],reverse=True):
            if not r.get(key) or r['symbol'] in seen: continue
            seen.add(r['symbol']); lines.append(f"- {r['symbol']} | {r['phase']} | ${r['price']} | {r['change_pct']}% | 점수 {r['score']} | 동일시간 RVOL {r.get('same_time_rvol') if r.get('same_time_rvol') is not None else '확인 불가'} | VWAP ${r['session_vwap']} | {r['asof']}")
            if len(seen)==10: break
        if not seen: lines.append('유효 분석 결과 내 해당 후보 없음' if rows else '분석 불가')
    lines.append('## SEC 및 뉴스 검토')
    for item in selected:
        r=item['market']; sec=item['sec']; news=item['news']; ev=event_leads(sec,today); item['event_date_leads']=ev
        lines.append(f"### {r['symbol']} — {r['phase']} / {r['score']}점")
        lines.append(f"SEC 상태: {sec.get('status')} / 공시 {len(sec.get('filings',[]))}건 / 오류 {len(sec.get('errors',[]))}건")
        if sec.get('reason'): lines.append(str(sec['reason']))
        if sec.get('source'): lines.append(f"대체 조회: {sec['source']} / 원문 {sum(d['kind']=='PRIMARY' for d in sec.get('provider_documents',[]))} / 첨부 {sum(d['kind']=='EXHIBIT' for d in sec.get('provider_documents',[]))}")
        for err in sec.get('errors',[])[:5]: lines.append('조회 오류: '+err)
        for key in PATTERNS:
            matches=[e for e in sec.get('evidence',[]) if e['category']==key]
            lines.append(f"- {key}: {'관련 문구 있음 (효력 미검증)' if matches else '확인 불가'}")
            if matches: lines.append(f"  - {matches[0]['excerpt']} ({matches[0]['url']})")
        lines.append('실제 발행 가능 여부·잔여 한도·전환가·병합권·상장기한: 확인 불가 (계약 검증 필요)')
        for e in ev: lines.append(f"- {e['window']} {e['date']} 날짜 언급 (일정 미확정): {e['source']}")
        if not ev: lines.append('D+7/D+30: 확인된 일정 없음이 아니라 확인 불가')
        for n in news.get('items',[])[:3]: lines.append(f"- 뉴스: {n['date']} {n['headline']} {n['url']}")
        if not news.get('items'): lines.append('뉴스: '+str(news.get('status'))+' / 수집 범위 내 결과 없음 또는 접근 불가')
    lines.append('## 중국계 후보 단서 (독립 전수 탐색 아님)')
    china=[i['market']['symbol'] for i in selected if re.search(r'china|hong kong|taiwan|macau',str(i['sec'].get('country_hint','')),re.I)]
    lines.append(', '.join(china) if china else '선정 후보에서 주소 단서 미확인')
    lines.append('주소는 기업 실질 소재지 또는 중국계 여부의 확정 근거가 아님.')
    lines.append('공매도·CTB·시총·정밀 계약 계산·백테스트: 미구현 또는 데이터 미확보.')
    report='\n'.join(lines)+'\n'; Path('radar_report_ko.md').write_text(report,encoding='utf-8'); p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    summary=os.getenv('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary,'a',encoding='utf-8') as f: f.write(report)
    print(report)

# V4: independent recent SEC filing leads and conservative ranking.
from collections import defaultdict

def reverse_sec(universe):
    mapping={x['ticker']:int(x['cik_str']) for x in public('https://www.sec.gov/files/company_tickers.json').values() if x['ticker'] in universe}
    bycik=defaultdict(list)
    for s,c in mapping.items(): bycik[c].append(s)
    leads=[]; errors=[]; today=datetime.now(ET).date()
    for offset in range(10):
        d=today-timedelta(days=offset)
        if d.weekday()>=5: continue
        url=f'https://www.sec.gov/Archives/edgar/daily-index/{d.year}/QTR{(d.month-1)//3+1}/master.{d:%Y%m%d}.idx'
        try: raw=public(url,False)
        except Exception as e: errors.append({'url':url,'error':str(e)}); continue
        for line in raw.splitlines():
            parts=line.split('|')
            if len(parts)!=5 or not parts[0].isdigit(): continue
            cik,name,form,day,path=parts
            if int(cik) not in bycik or form not in ('8-K','6-K','RW','PRE 14A','DEF 14A','S-1','F-1','S-3','F-3','424B3','424B5'): continue
            for s in bycik[int(cik)]: leads.append({'symbol':s,'cik':int(cik),'form':form,'date':day,'url':'https://www.sec.gov/Archives/'+path})
    return leads,errors,mapping

def v4_report():
    p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8'))
    lines=['\n## V5 독립 SEC 선행 탐색','수급 순위와 무관한 최근 공시 탐색. 공시 자체는 상승 명분 확정이 아님.']
    try:
        leads,errors,mapping=reverse_sec(set(SCAN_UNIVERSE))
        data['reverse_sec']={'filings':leads,'errors':errors,'status':'PARTIAL_OR_UNAVAILABLE' if errors else 'INDEX_SCREEN_COMPLETE'}
        lines.append(f'공시 단서 {len(leads)}건 / 인덱스 조회 오류 {len(errors)}건')
        seen=set(); reviewed=[]
        for x in sorted(leads,key=lambda x:(x['date'],x['form']=='RW'),reverse=True):
            if x['symbol'] in seen: continue
            seen.add(x['symbol'])
            try: sec=sec_screen(x['symbol'],x['cik'],datetime.now(ET).date().isoformat())
            except Exception as e: sec={'status':'UNAVAILABLE','reason':str(e)}
            reviewed.append({'filing':x,'sec':sec,'event_leads':event_leads(sec,datetime.now(ET).date())})
            cats=sorted({e['category'] for e in sec.get('evidence',[])})
            lines.append(f"- {x['symbol']} | {x['date']} {x['form']} | {', '.join(cats) or '근거 미확인'} | [공시]({x['url']})")
            for e in sec.get('evidence',[]):
                if e['category'] in ('FLOOR_RESET','LISTING','CASH','RW','CAPITAL_EVENT'):
                    lines.append(f"  - {e['category']}: {e['excerpt']} ({e['url']})")
                    break
            if len(reviewed)>=10: break
        data['reverse_sec']['reviewed']=reviewed
        lines.append('정밀 검토는 최신순 최대 10종목. 전체 계약 효력·발행 가능량·가격은 미확정.')
    except Exception as e:
        data['reverse_sec']={'status':'UNAVAILABLE','reason':str(e)}
        lines.append('SEC 독립 탐색 불가: '+str(e))
    data['sec_access']=SEC_ACCESS
    lines.append('## SEC 접속 진단')
    for host in ('www.sec.gov','data.sec.gov'):
        checks=[x for x in SEC_ACCESS if urllib.parse.urlsplit(x['url']).hostname==host]
        lines.append(f'- {host}: '+(', '.join(sorted({x['status'] for x in checks})) if checks else '미조회'))
    lines.append('403/429 발생 호스트는 이번 실행에서 추가 요청 중단. 접근 불가는 공시 부재가 아님.')
    lines.append('## 기록 및 검증 상태')
    lines.append('이번 실행 결과 JSON 저장. 워크플로 artifact 업로드 성공 시 90일 보존. 중국계 전수 탐색·시총·CTB·백테스트·자동 알림 미완성.')
    p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    report='\n'.join(lines)+'\n'
    with open('radar_report_ko.md','a',encoding='utf-8') as f: f.write(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f: f.write(report)
    print(report)


def decode_provider_response(response):
    import gzip, zlib
    raw = response.read()
    encoding = response.headers.get('Content-Encoding', '').lower().strip()
    if encoding == 'gzip' or raw.startswith(b'\x1f\x8b'):
        raw = gzip.decompress(raw)
    elif encoding == 'deflate':
        try: raw = zlib.decompress(raw)
        except zlib.error: raw = zlib.decompress(raw, -zlib.MAX_WBITS)
    elif encoding not in ('', 'identity'):
        raise ValueError('unsupported content encoding')
    return json.loads(raw)

def provider_test():
    # One request only; never print credentials or response error bodies.
    key=os.getenv('SEC_API_KEY','').strip()
    result={'status':'KEY_MISSING','requests':0,'filings':[]}
    if key:
        payload={'query':{'query_string':{'query':'formType:"8-K" OR formType:"6-K" OR formType:"RW"'}},'from':'0','size':'20','sort':[{'filedAt':{'order':'desc'}}]}
        req=urllib.request.Request('https://api.sec-api.io',data=json.dumps(payload).encode(),headers={'Authorization':key,'Content-Type':'application/json','Accept':'application/json','Accept-Encoding':'identity'},method='POST')
        result['requests']=1
        try:
            with urllib.request.urlopen(req,timeout=30) as response:
                result['http_status']=response.status
                result['content_encoding']=response.headers.get('Content-Encoding','identity')
                obj=decode_provider_response(response)
            if not isinstance(obj.get('filings'),list): raise ValueError('unexpected response')
            universe=set(SCAN_UNIVERSE)
            result['status']='OK'
            result['returned']=len(obj['filings'])
            for f in obj['filings']:
                if f.get('ticker') in universe:
                    result['filings'].append({k:f.get(k) for k in ('ticker','formType','filedAt','linkToFilingDetails','accessionNo','cik','companyName','country','stateOfIncorporation')})
        except urllib.error.HTTPError as e: result['status']='HTTP_'+str(e.code)
        except Exception as e: result['status']='ERROR_'+type(e).__name__
    p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8')); data['sec_provider_test']=result; p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['\n## V7 외부 SEC API 연결 테스트',f"상태: {result['status']} / 요청: {result['requests']}회 / 전체 반환: {result.get('returned','미확인')} / 탐색 대상 일치: {len(result['filings'])}",f"HTTP: {result.get('http_status','미확인')} / 응답 압축: {result.get('content_encoding','미확인')}",'최신 공시 20건 표본만 조회. 계약 원문 및 전체 탐색 미검증.']
    for f in result['filings']:
        lines.append(f"- {f['ticker']} | {f['formType']} | {f['filedAt']} | {f['linkToFilingDetails']}")
    report='\n'.join(lines)+'\n'
    with open('radar_report_ko.md','a',encoding='utf-8') as f: f.write(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f: f.write(report)
    print(report)

# V8: bounded provider document retrieval and evidence extraction.
def provider_review():
    key=os.getenv('SEC_API_KEY','').strip()
    p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8'))
    result={'status':'KEY_MISSING','requests':0,'filings':[],'documents':[],'errors':[]}
    budget=max(1,min(8,int(os.getenv('SEC_REQUEST_BUDGET','8'))))
    def request(url,payload=None):
        if result['requests']>=budget: raise RuntimeError('BUDGET_EXHAUSTED')
        result['requests']+=1
        req=urllib.request.Request(url,data=json.dumps(payload).encode() if payload is not None else None,headers={'Authorization':key,'Content-Type':'application/json','Accept-Encoding':'identity'})
        with urllib.request.urlopen(req,timeout=35) as response:
            if payload is not None: return decode_provider_response(response)
            import gzip,zlib
            raw=response.read(8_000_001)
            if len(raw)>8_000_000: raise ValueError('document too large')
            enc=response.headers.get('Content-Encoding','').lower()
            if enc=='gzip' or raw.startswith(b'\x1f\x8b'): raw=gzip.decompress(raw)
            elif enc=='deflate': raw=zlib.decompress(raw)
            elif enc not in ('','identity'): raise ValueError('unsupported encoding')
            return raw.decode('utf-8-sig')
    def valid(url):
        u=urllib.parse.urlsplit(url or '')
        return u.scheme=='https' and u.hostname=='www.sec.gov' and u.path.lower().startswith('/archives/edgar/data/') and not u.username and not u.password
    def fetch_doc(url):
        # Documented Download API; authentication stays in Authorization header.
        if not valid(url): raise ValueError('invalid SEC document URL')
        path=urllib.parse.urlsplit(url).path[len('/Archives/edgar/data/'): ]
        return request('https://archive.sec-api.io/'+path)
    if key:
        try:
            forms=['8-K','6-K','RW','S-1','F-1','S-3','F-3','424B3','424B5','PRE 14A','DEF 14A']
            q=' OR '.join('formType:"'+f+'"' for f in forms)
            obj=request('https://api.sec-api.io',{'query':{'query_string':{'query':q}},'from':'0','size':'50','sort':[{'filedAt':{'order':'desc'}}]})
            if not isinstance(obj.get('filings'),list): raise ValueError('unexpected response')
            universe=set(SCAN_UNIVERSE); rows=data['market_results']; bysymbol={}
            for r in sorted(rows,key=lambda r:r.get('score',0),reverse=True): bysymbol.setdefault(r['symbol'],r)
            filings=[f for f in obj['filings'] if f.get('ticker') in universe]
            result['returned']=len(obj['filings']); result['filings']=[{k:f.get(k) for k in ('ticker','formType','filedAt','linkToFilingDetails','accessionNo','cik','companyName','country','stateOfIncorporation')} for f in filings]
            # Reserve one independent filing and one market-overlap filing where possible.
            independent=[f for f in filings if f['ticker'] not in bysymbol]; overlap=[f for f in filings if f['ticker'] in bysymbol]
            selected=[]
            for group in (independent,overlap,filings):
                for f in group:
                    if f.get('accessionNo') not in {x.get('accessionNo') for x in selected}: selected.append(f); break
                if len(selected)>=2: break
            for f in selected:
                urls=[('PRIMARY',f.get('linkToFilingDetails'))]
                for d in (f.get('documentFormatFiles') or []) + (f.get('dataFiles') or []):
                    if re.match(r'EX-?(?:10|4|99)(?:\.|$)',str(d.get('type','')),re.I):
                        urls.append(('EXHIBIT',d.get('documentUrl')))
                        if len(urls)>=3: break
                for kind,url in urls:
                    if result['requests']>=budget: break
                    if not valid(url): continue
                    doc={'ticker':f['ticker'],'kind':kind,'url':url,'filedAt':f.get('filedAt'),'status':'UNKNOWN'}
                    try:
                        body=fetch_doc(url); ev=evidence(body,url)
                        doc.update(status='TEXT_RECEIVED' if len(body)>100 else 'SHORT_RESPONSE',evidence=ev,events=event_leads({'evidence':ev},datetime.now(ET).date()),price_mentions=[])
                        parser=Plain(); parser.feed(body); plain=re.sub(r'\s+',' ',' '.join(parser.parts))
                        for m in list(re.finditer(r'\b(floor price|conversion price|exercise price|purchase price)\b\s*(?:shall be|is|of|equal to|:)?\s*\$\s*([0-9]+(?:\.[0-9]+)?)',plain,re.I))[:12]:
                            doc['price_mentions'].append({'label':m[1],'usd':float(m[2]),'excerpt':plain[max(0,m.start()-80):m.end()+100]})
                        doc['contract_clues']=contract_clues(plain)
                    except urllib.error.HTTPError as e:
                        doc['status']='HTTP_'+str(e.code)
                    except urllib.error.URLError as e:
                        doc['status']='NETWORK_'+type(e.reason).__name__
                    except Exception as e: doc['status']='ERROR_'+type(e).__name__
                    result['documents'].append(doc)
                    if doc['status'] in ('HTTP_401','HTTP_403','HTTP_429','HTTP_402'): break
                if result['documents'] and result['documents'][-1]['status'] in ('HTTP_401','HTTP_403','HTTP_429','HTTP_402'): break
            result['status']='QUERY_OK'
        except urllib.error.HTTPError as e: result['status']='HTTP_'+str(e.code)
        except Exception as e: result['status']='ERROR_'+type(e).__name__
    data['provider_review']=result; p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['\n## V10 외부 SEC 원문 및 계약 단서',f"상태: {result['status']} / 요청 시도 {result['requests']}/{budget} / 목록 일치 {len(result['filings'])}건",'최신 50건 표본, 최대 2개 공시 및 각 첨부 최대 2건. 전체 탐색 아님.']
    for d in result['documents']:
        lines.append(f"### {d['ticker']} | {d['kind']} | {d['status']} | [원문]({d['url']})")
        for e in d.get('evidence',[]): lines.append(f"- {e['category']}: {e['excerpt']}")
        for x in d.get('price_mentions',[]): lines.append(f"- 계약 가격 문구: {x['label']} ${x['usd']} (현재 효력 미확인)")
        for x in d.get('events',[]): lines.append(f"- {x['window']} {x['date']} (날짜 단서, 일정 미확정)")
        lines.append('실제 발행 가능 여부·잔량·변동 전환가·상승 필요성: 확인 불가, 계약 계보 검증 필요.')
    lines.append('중국계 독립 전수 탐색·시총·CTB·백테스트·자동 알림 미완성. 요청 횟수는 제공사 과금 단위와 다를 수 있음.')
    report='\n'.join(lines)+'\n'
    with open('radar_report_ko.md','a',encoding='utf-8') as f: f.write(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f: f.write(report)
    print(report)

def contract_clues(plain):
    patterns={
        '수정·종료·재개':r'\b(?:amendment to|amended and restated|terminated|suspended|reinstated|waiver of)\b.{0,100}\b(?:agreement|note|warrant|facility|purchase|offering)\b|\b(?:agreement|note|warrant|facility)\b.{0,80}\b(?:was amended|was terminated|was suspended|was reinstated)\b',
        '할인·기준기간':r'\b(?:\d+(?:\.\d+)?\s*%\s*(?:of|discount)|(?:lowest|average)\s+(?:daily\s+)?(?:VWAP|closing price)|\d+\s+(?:trading|business)\s+days)\b',
        '발행 선행조건':r'\b(?:conditions precedent|effective registration statement|exchange cap|beneficial ownership limitation|shareholder approval)\b',
        '잔량·한도':r'\b(?:remaining|outstanding principal|aggregate purchase price|authorized shares|available under)\b',
        '병합·상장유지':r'\b(?:reverse (?:stock |share )?(?:split|consolidation)|minimum bid price|compliance period|delisting)\b',
        '현금·상승 유인':r'\b(?:going concern|cash runway|working capital deficit|cashless exercise|exercise price|minimum purchase price)\b',
        '재판매·락업':r'\b(?:resale|lock.up|registration rights|selling stockholders)\b',
    }
    return {k:[plain[max(0,m.start()-100):m.end()+130] for m in list(re.finditer(v,plain,re.I))[:3]] for k,v in patterns.items()}

def structural_report():
    p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8'))
    review=data.get('provider_review',{}); rows=data.get('market_results',[]); output=[]
    lines=['\n## V10 구조·수급 교차검토','계약 문구 탐색 단계. 수정 계약 계보 및 실제 발행 가능 여부는 미확정.']
    for ticker in dict.fromkeys(d['ticker'] for d in review.get('documents',[])):
        docs=[d for d in review['documents'] if d['ticker']==ticker]; market=[r for r in rows if r['symbol']==ticker and r.get('status')=='OK']; market.sort(key=lambda r:r.get('asof',''),reverse=True)
        r=market[0] if market else {}; price=r.get('price'); item={'ticker':ticker,'market':r,'documents':docs,'effective_contract':'UNVERIFIED','price_comparisons':[]}
        lines.append(f'### {ticker} | 구조 검증 보류')
        if price: lines.append(f"- IEX 관측가 ${price} / {r.get('asof')} / 수급점수 {r.get('score')}")
        else: lines.append('- 수급 관측가 미확인')
        for d in docs:
            lines.append(f"- {d['kind']} / {d['status']} / [출처]({d['url']})")
            for x in d.get('price_mentions',[]):
                v=x['usd']; gap=round((v/price-1)*100,2) if price and price>0 else None
                item['price_comparisons'].append({'label':x['label'],'usd':v,'gap_pct':gap,'source':d['url'],'effective':None,'excerpt':x.get('excerpt')})
                lines.append(f"  - {x['label']} ${v} / 관측가 대비 {str(gap)+'%' if gap is not None else '미확인'} (단순 비교, 목표가 아님)")
            for k,clues in d.get('contract_clues',{}).items():
                if clues: lines.append(f'  - {k}: '+clues[0].replace('\n',' '))
        lines.append('- 실제 발행 가능·잔량·변동 전환가·상장유지 기한·미사용 병합권: 확인 불가. 단서 부재는 계약 부재가 아님.')
        output.append(item)
    data['structural_review']=output; p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    lines.append('중국계 독립 전수 탐색·시총·CTB·백테스트·자동 알림 미완성. 실제 요청 제한은 환경 설정 기준, 과금 단위 별도.')
    report='\n'.join(lines)+'\n'
    with open('radar_report_ko.md','a',encoding='utf-8') as f: f.write(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f: f.write(report)
    print(report)

def operational_report():
    p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8'))
    rows=data.get('market_results',[]); day=data['session']
    history=Path('radar_history.json'); old=json.loads(history.read_text()) if history.exists() else []
    if not isinstance(old,list): raise ValueError('invalid history')
    seen={(r['symbol'],r['phase'],r['asof']) for r in old}
    for r in rows:
        if any(r.get(k) for k in ('volume_first','quiet_accumulation','reignition_watch')):
            k=(r['symbol'],r['phase'],r['asof'])
            if k not in seen:
                old.append({k:r.get(k) for k in ('symbol','phase','asof','price','score','volume_first','quiet_accumulation','reignition_watch')}); seen.add(k)
    # Forward outcomes: session-close returns, not executable trade returns.
    pending=[r for r in old if r['asof'][:10]<day and not all(str(n) in r.get('outcomes',{}) for n in (1,3,5))]
    if pending:
        start=min(r['asof'][:10] for r in pending)
        try:
            cal=paper('calendar',start=start,end=day)
            days=sorted(c['date'] for c in cal if at(c['date'],c['close'])<=datetime.now(ET))
            for batch in batches(sorted({r['symbol'] for r in pending}),50):
                hist=bars(batch,timeframe='1Day',start=at(start,'00:00').isoformat(),adjustment='raw')
                for r in pending:
                    if r['symbol'] not in batch: continue
                    future=[d for d in days if d>r['asof'][:10]]
                    closes={dt(b['t']).date().isoformat():b['c'] for b in hist.get(r['symbol'],[])}
                    for n in (1,3,5):
                        if len(future)>=n and future[n-1] in closes and r.get('price'):
                            r.setdefault('outcomes',{})[str(n)]={'date':future[n-1],'raw_return_pct':round((closes[future[n-1]]/r['price']-1)*100,2),'split_verified':False}
        except Exception as e: print('OUTCOME ERROR',type(e).__name__)
    history.write_text(json.dumps(old,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['\n## V11 운영 및 검증','급등 전 후보: 동일시간 RVOL 3 이상 필수. IEX 관측치 기준.','계약 수정 탐색: 일반 법률 문구 제외 강화. 계약 효력은 별도 검증 필요.',f'누적 신호 {len(old)}건 / 후속 종가 관측 {sum(bool(r.get("outcomes")) for r in old)}건','후속 수익률은 병합 미검증 원시 종가 비교이며 실현 수익률 아님.','중국계 전수 분류·시총·CTB·공매도·정밀 계약 산식: 데이터 또는 검증 미확보.']
    data['history_count']=len(old); p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    report='\n'.join(lines)+'\n'
    with open('radar_report_ko.md','a',encoding='utf-8') as f: f.write(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f: f.write(report)


def scenario_price(reference, multiplier, floor=None, cap=None):
    # Only for a verified simple clamp formula; not a universal contract rule.
    if reference <= 0 or not 0 < multiplier <= 1 or (floor is not None and floor <= 0) or (cap is not None and cap <= 0) or (floor is not None and cap is not None and floor > cap):
        raise ValueError('invalid scenario inputs')
    value=reference*multiplier
    if floor is not None: value=max(value,floor)
    if cap is not None: value=min(value,cap)
    return round(value,8)

def integrated_report():
    p=Path('radar_report.json'); data=json.loads(p.read_text(encoding='utf-8'))
    rows=data.get('market_results',[]); provider=data.get('provider_review',{}); structures={x['ticker']:x for x in data.get('structural_review',[])}
    filings={}
    for f in provider.get('filings',[]): filings.setdefault(f['ticker'],[]).append(f)
    selected={}
    for r in sorted(rows,key=lambda x:(x.get('asof',''),x.get('score',0)),reverse=True):
        if r.get('status')=='OK': selected.setdefault(r['symbol'],r)
    out=[]
    for ticker in sorted(set(selected)|set(filings)):
        r=selected.get(ticker,{}); st=structures.get(ticker,{})
        docs=[d for d in st.get('documents',[]) if d.get('status')=='TEXT_RECEIVED']
        known={d.get('url') for d in docs}
        for item in data.get('structure_candidates',[]):
            if item['market']['symbol']==ticker:
                for d in item['sec'].get('provider_documents',[]):
                    if d['url'] not in known: docs.append(d); known.add(d['url'])
        clues=sorted({k for d in docs for k,v in d.get('contract_clues',{}).items() if v})
        signal=bool(r.get('volume_first') or r.get('quiet_accumulation')) and (r.get('same_time_rvol') or 0)>=3 and -10<=r.get('change_pct',999)<=10
        if signal: category='수급 선행 관찰'
        elif r.get('reignition_watch'): category='재급등 관찰'
        elif ticker in filings: category='공시 선행 관찰'
        else: continue
        out.append({'ticker':ticker,'category':category,'market':r,'filings':filings.get(ticker,[]),'clues':clues,'documents_received':len(docs),'exhibits_received':sum(d.get('kind')=='EXHIBIT' for d in docs),'price_comparisons':st.get('price_comparisons',[]),'effective_contract':'UNKNOWN','issuance_capacity':'UNKNOWN','listing_deadline':'UNKNOWN','market_cap':'UNKNOWN','short_interest':'UNKNOWN','ctb':'UNKNOWN','final_status':'보류'})
    out.sort(key=lambda x:(x['category']=='수급 선행 관찰',bool(x['documents_received']),x['market'].get('score',0)),reverse=True)
    # Geographic clues are independent of the market ranking, but only within available filing sample.
    china=[]
    for ticker,fs in filings.items():
        for f in fs:
            location=str(f.get('country') or '')+' '+str(f.get('stateOfIncorporation') or '')
            if re.search(r'\b(?:China|Hong Kong|Macau|Macao|PRC)\b',location,re.I):
                china.append({'ticker':ticker,'location_hint':location.strip(),'source':f.get('linkToFilingDetails'),'status':'주소/설립지 단서, 실질 중국계 미확정'}); break
    data['v12']={'candidates':out,'china_sample':china,'coverage':'latest filing sample only','verified_entry_count':0}
    p.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['\n## V12 통합 관찰 순위','수급 점수는 상승 확률이 아님. 계약 효력 미검증으로 진입 최적 확정 0건.']
    for x in out[:10]:
        r=x['market']; lines.append(f"- {x['ticker']} | {x['category']} | 관측가 {r.get('price','미확인')} | RVOL {r.get('same_time_rvol','미확인')} | 수급점수 {r.get('score','미확인')} | 원문 {x['documents_received']} / 첨부 {x['exhibits_received']} | 보류")
        if x['clues']: lines.append('  - 계약 단서: '+', '.join(x['clues']))
    lines.extend(['### 독립 공시 표본 내 중국계 단서',f'단서 {len(china)}건 / 전체 중국계 전수 분류 아님.'])
    for x in china[:10]: lines.append(f"- {x['ticker']} | {x['location_hint']} | {x['status']}")
    lines.extend(['### 검증 제한','변동 계약 산식은 검증된 기준가·할인율·floor/cap 입력 확보 전 자동 적용하지 않음. 시총·공매도·CTB 미확보. 외부 알림 미연결.','기존 기록 및 후속 수익률 추적 유지.'])
    report='\n'.join(lines)+'\n'
    with open('radar_report_ko.md','a',encoding='utf-8') as f: f.write(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f: f.write(report)
    print(report)


from v14_upgrade import install
install(globals())

if __name__ == '__main__':
    main()
    report_v3()
    provider_review()
    structural_report()
    operational_report()
    integrated_report()

