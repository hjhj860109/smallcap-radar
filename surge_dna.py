import os, re, json, time, html, random, hashlib, urllib.request, urllib.error, urllib.parse, gzip
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from collections import Counter, defaultdict
from functools import lru_cache
NOW=datetime.now(ZoneInfo('America/New_York')); TODAY=NOW.date().isoformat()
UA=os.getenv('SEC_USER_AGENT','').strip(); KEY=os.getenv('SEC_API_KEY','').strip()
CACHE=Path('surge_sec_cache'); CACHE.mkdir(exist_ok=True)
BLOCK=set(); errors=[]; requests=Counter(); diagnostics=[]
BUDGET=max(0,min(8,int(os.getenv('SEC_REQUEST_BUDGET','3')))); PUBLIC_BUDGET=1800
PATTERNS={
'BABY_SHELF':r'baby shelf|general instruction i\.?b\.?[56]|one.third.{0,150}public float',
'RESET':r'reset (?:date|price|period)|price adjustment date|repricing date',
'ATM':r'at.the.market (?:offering|sales agreement)|equity distribution agreement',
'DILUTION_RESTRICTION':r'shall not.{0,150}at.the.market|prohibited from.{0,150}issuance|restriction on subsequent|shall not.{0,100}variable rate transaction',
'CONVERTIBLE':r'convertible (?:promissory note|debenture|note)|conversion price',
'VARIABLE_PRICE':r'lowest.{0,100}(?:vwap|closing price)|variable conversion price|floor price',
'EQUITY_LINE':r'standby equity purchase agreement|equity line of credit|committed equity facility',
'LISTING_PRESSURE':r'minimum bid price requirement|bid price deficiency|regain compliance|delisting determination',
'REVERSE_SPLIT':r'reverse (?:stock|share) split|share consolidation',
'CASH_PRESSURE':r'substantial doubt.{0,180}going concern|insufficient cash|additional (?:financing|capital) will be required',
'WARRANT':r'warrant exercise price|cashless exercise|warrant inducement|full.ratchet',
'CATALYST':r'pdufa|top.line results|clinical trial results|definitive merger agreement|anticipated closing date'}
FORMS=set('8-K 6-K 10-Q 10-K 20-F 40-F S-1 S-3 F-1 F-3 424B3 424B5 EFFECT RW'.split())|{'PRE 14A','DEF 14A'}
def record(stage,e):
    item={'stage':stage,'error':str(e)}; errors.append(item)
    if len(errors)<=15: print('SEC ERROR',item,flush=True)
def fetch(url,payload=None,provider=False):
    host=urllib.parse.urlsplit(url).hostname; group='provider' if provider else 'public'
    file=CACHE/hashlib.sha256((url+json.dumps(payload,sort_keys=True)).encode()).hexdigest()
    immutable='/Archives/edgar/data/' in url and not url.endswith('index.json') or host=='archive.sec-api.io'
    if file.exists() and (immutable or time.time()-file.stat().st_mtime<86400): return file.read_text(encoding='utf-8')
    if host in BLOCK or (provider and 'provider' in BLOCK): raise RuntimeError('ACCESS_BLOCKED')
    if provider and not KEY: raise RuntimeError('KEY_MISSING')
    if not provider and '@' not in UA: raise RuntimeError('SEC_USER_AGENT contact required')
    headers={'User-Agent':UA or 'SurgeRadar','Accept-Encoding':'identity'}
    if provider: headers.update(Authorization=KEY, **{'Content-Type':'application/json'})
    for attempt in range(3):
        if requests[group]>=(BUDGET if provider else PUBLIC_BUDGET): raise RuntimeError('BUDGET_EXHAUSTED')
        requests[group]+=1; time.sleep(.3)
        try:
            req=urllib.request.Request(url,data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
            with urllib.request.urlopen(req,timeout=20) as r: raw=r.read(8000001)
            if len(raw)>8000000: raise RuntimeError('DOCUMENT_TOO_LARGE')
            if raw.startswith(b'\x1f\x8b'): raw=gzip.decompress(raw)
            if len(raw)>8000000: raise RuntimeError('DOCUMENT_TOO_LARGE')
            text=raw.decode('utf-8-sig'); file.write_text(text,encoding='utf-8'); return text
        except urllib.error.HTTPError as e:
            item={'group':group,'host':host,'path':urllib.parse.urlsplit(url).path,'http_status':e.code,'retry_after':e.headers.get('Retry-After')}; diagnostics.append(item); print('HTTP DIAGNOSTIC',json.dumps(item),flush=True)
            if e.code in (401,402,403,429): BLOCK.add('provider' if provider else host); raise
            if e.code not in (500,502,503,504) or attempt==2: raise
            time.sleep(2**attempt)
def plain(raw): return re.sub(r'\s+',' ',html.unescape(re.sub(r'<[^>]+>',' ',re.sub(r'<(script|style)\b[^>]*>.*?</\1>',' ',raw,flags=re.I|re.S))))
def mapping():
    url='https://www.sec.gov/files/company_tickers.json'
    try: return {v['ticker'].upper():str(v['cik_str']) for v in json.loads(fetch(url)).values()}
    except Exception as e: record('ticker_map',e); return {}
@lru_cache(maxsize=3000)
def submissions(cik): return json.loads(fetch('https://data.sec.gov/submissions/CIK'+cik.zfill(10)+'.json'))
def inspect(ticker,cutoff,m):
    result=dict(ticker=ticker,cutoff=cutoff,status='UNVERIFIED',features=[],evidence=[],filings_reviewed=0)
    start=(datetime.fromisoformat(cutoff)-timedelta(days=90)).date().isoformat(); cik=m.get(ticker); docs=[]; complete=True
    try:
        if not cik: raise RuntimeError('NO_CIK')
        f=submissions(cik)['filings']['recent']; rows=[i for i,x in enumerate(f['form']) if x.removesuffix('/A') in FORMS and start<=f['filingDate'][i]<cutoff]; rows.sort(key=lambda i:f['filingDate'][i],reverse=True)
        for i in rows[:5]:
            base=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{f['accessionNumber'][i].replace('-','')}/"; day=f['filingDate'][i]; form=f['form'][i]
            try:
                url=base+urllib.parse.quote(f['primaryDocument'][i]); docs.append((url,day,form,fetch(url))); result['filings_reviewed']+=1
                idx=json.loads(fetch(base+'index.json'))
                names=[x['name'] for x in idx['directory']['item'] if re.search(r'ex(?:hibit)?[-_ ]?(?:10|4|99)',x['name'],re.I) and x['name'].endswith(('.htm','.html','.txt'))]
                for name in names[:2]: docs.append((base+name,day,form,fetch(base+urllib.parse.quote(name))))
            except Exception as e: complete=False; record(ticker,e)
    except Exception as e: complete=False; record(ticker,e)
    if not docs and KEY and requests['provider']<BUDGET and 'provider' not in BLOCK and re.fullmatch(r'[A-Z0-9.\-]+',ticker):
        try:
            q=f'ticker:"{ticker}" AND filedAt:[{start} TO {cutoff}}}'
            obj=json.loads(fetch('https://api.sec-api.io',{'query':{'query_string':{'query':q}},'from':'0','size':'20','sort':[{'filedAt':{'order':'desc'}}]},True))
            print('PROVIDER QUERY OK',ticker,'records',len(obj.get('filings',[])),flush=True)
            for f in obj.get('filings',[]):
                day=str(f.get('filedAt',''))[:10]; form=f.get('formType',''); url=f.get('linkToFilingDetails',''); u=urllib.parse.urlsplit(url)
                if f.get('ticker')!=ticker or not start<=day<cutoff or form.removesuffix('/A') not in FORMS or u.scheme!='https' or u.hostname!='www.sec.gov' or not u.path.startswith('/Archives/edgar/data/'): continue
                docs.append((url,day,form,fetch('https://archive.sec-api.io/'+u.path[len('/Archives/edgar/data/'):],provider=True))); result['filings_reviewed']+=1; break
        except Exception as e: record(ticker+' fallback',e)
    for url,day,form,raw in docs:
        text=plain(raw)
        for name,pattern in PATTERNS.items():
            match=re.search(pattern,text,re.I)
            if match:
                result['features'].append(name)
                if len(result['evidence'])<40: result['evidence'].append(dict(type=name,date=day,form=form,url=url,excerpt=text[max(0,match.start()-120):match.end()+180]))
    result['features']=sorted(set(result['features'])); result['status']='SCREENED' if complete and docs else 'PARTIAL' if docs else 'UNVERIFIED'
    return result
def main():
    print('SEC CONFIG: contact_valid=', '@' in UA,'provider_key_present=',bool(KEY),'provider_budget=',BUDGET,flush=True)
    events=json.loads(Path('surge_history.json').read_text())['events']; controls=[json.loads(x) for x in Path('surge_controls.jsonl').read_text().splitlines() if x.strip()]
    bydate=defaultdict(list)
    for x in controls: bydate[x['date']].append(x)
    rng=random.Random(42); used=set(); seen=set(); pairs=[]
    for e in sorted(events,key=lambda x:x['date'],reverse=True):
        if e['ticker'] in seen: continue
        p=e['previous_close']; pool=[x for x in bydate[e['date']] if x['ticker']!=e['ticker'] and x['ticker'] not in used and p/2<=x['previous_close']<=p*2]
        if not pool: continue
        c=rng.choice(pool); pairs.append((e,c)); seen.add(e['ticker']); used.add(c['ticker'])
        if len(pairs)>=100: break
    m=mapping(); positive=[]; negative=[]; valid=[]
    for i,(e,c) in enumerate(pairs,1):
        if not m and (not KEY or 'provider' in BLOCK or requests['provider']>=BUDGET):
            print('STOP: no ticker mapping and provider unavailable',flush=True); break
        print('PAIR',i,len(pairs),e['ticker'],c['ticker'],flush=True)
        a=inspect(e['ticker'],e['date'],m); b=inspect(c['ticker'],c['date'],m); a['market']=e; b['market']=c; positive.append(a); negative.append(b)
        if a['status']==b['status']=='SCREENED': valid.append((a,b))
    n=len(valid); stats={}
    for f in PATTERNS:
        a=sum(f in x['features'] for x,y in valid); b=sum(f in y['features'] for x,y in valid); ratio=(a+1)/(b+1) if n>=20 else None
        stats[f]=dict(surge_count=a,control_count=b,surge_reviewed=n,control_reviewed=n,relative_frequency=ratio,eligible=bool(n>=20 and a>=5 and ratio>=1.5))
    latest=max(x['date'] for x in events+controls); recent={x['ticker'] for x in events if x['date']>=(datetime.fromisoformat(latest)-timedelta(days=7)).date().isoformat()}
    pool=sorted([x for x in bydate[latest] if x['ticker'] not in recent and .1<=x['close']<=5],key=lambda x:x.get('pre_event',{}).get('volume_ratio_5d') or 0,reverse=True)
    candidates=[]; watch=[]
    for row in pool[:200]:
        watch.append(dict(ticker=row['ticker'],price=row['close'],price_date=latest,volume_ratio_5d=row.get('pre_event',{}).get('volume_ratio_5d'),judgment='MARKET_ONLY'))
        if not any(s['eligible'] for s in stats.values()): continue
        r=inspect(row['ticker'],TODAY,m); matches=[f for f in r['features'] if stats[f]['eligible']]
        if matches and r['status']=='SCREENED':
            r.update(price=row['close'],price_date=latest,matched_features=matches,match_score=round(sum(min(stats[f]['relative_frequency'],5) for f in matches),2),judgment='MANUAL_REVIEW',trigger_date='UNVERIFIED',required_price='UNVERIFIED'); candidates.append(r)
    candidates.sort(key=lambda x:x['match_score'],reverse=True)
    report=dict(generated_at=NOW.isoformat(),historical_surge_count=len(events),historical_control_count=len(controls),positive=positive,negative=negative,pattern_statistics=stats,candidate_pool=len(pool),candidate_limit=200,candidates=candidates,market_watch=watch,errors=errors,requests=dict(requests),blocked=sorted(BLOCK),diagnostics=diagnostics,validation='EXPLORATORY_ONLY')
    Path('surge_dna.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['# SURGE DNA 급등 구조 레이더',f'기준일 {TODAY} / 가격 기준 {latest}',f'급등 {len(events)}건 / 비교군 {len(controls)}건',f'비교 가능한 공시 표본 {n}쌍 / 오류 {len(errors)}건',f'공시 요청 {dict(requests)} / 차단 {sorted(BLOCK)}','표본 탐색 결과이며 상승 확률 아님. 계약 효력 및 가격 미검증.']
    if n<20: lines.append('공시 표본 부족: 구조 점수 산출 금지. 후보 없음으로 해석 금지.')
    for d in diagnostics: lines.append(f"- HTTP {d['http_status']} / {d['group']} / {d['host']}")
    for f,s in stats.items(): lines.append(f"- {f}: {s['surge_count']}/{n} vs {s['control_count']}/{n}, 빈도비 {s['relative_frequency']}")
    lines.append('## 구조 검토 후보')
    for r in candidates[:20]: lines.append(f"- {r['ticker']} ${r['price']} / {r['match_score']} / {', '.join(r['matched_features'])} / 계약 검증 필요")
    lines.append('## 거래량 관찰 후보 (SEC 미검증, 매수 추천 아님)')
    for r in watch[:20]: lines.append(f"- {r['ticker']} ${r['price']} / 5일 거래량비 {r['volume_ratio_5d']}")
    message='\n'.join(lines); Path('surge_dna_report.md').write_text(message,encoding='utf-8'); print(message)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f: f.write(message+'\n')
if __name__=='__main__': main()
