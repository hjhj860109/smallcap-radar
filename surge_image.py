import os
import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import requests

NAMES = dict(BABY_SHELF='Baby Shelf', RESET='리셋', ATM='ATM', DILUTION_RESTRICTION='희석 제한', CONVERTIBLE='전환사채', VARIABLE_PRICE='변동 전환가', EQUITY_LINE='SEPA/ELOC', LISTING_PRESSURE='상장유지', REVERSE_SPLIT='병합', CASH_PRESSURE='자금 부족', WARRANT='워런트', CATALYST='이벤트')
FONT='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'
BG='#101827'; CARD='#202C40'; WHITE='#FFFFFF'; MUTED='#AAB9CD'; GREEN='#4ADE80'; RED='#FCA5A5'; YELLOW='#FCD34D'

def render(data, output):
    im=Image.new('RGB',(1080,4800),BG); d=ImageDraw.Draw(im); y=32
    fonts={s:ImageFont.truetype(FONT,s,index=1) for s in (25,29,34,42,48)}
    def line(t,size=29,color=WHITE):
        nonlocal y
        f=fonts[size]; buf=''
        for c in str(t):
            if d.textlength(buf+c,font=f)>984:
                d.text((48,y),buf,font=f,fill=color); y+=size+15; buf=''
            buf+=c
        d.text((48,y),buf,font=f,fill=color); y+=size+15
    def section(t):
        nonlocal y
        y+=16; d.rounded_rectangle((30,y,1050,y+62),radius=12,fill=CARD); y+=8; line(t,34); y+=12
    stats=data.get('pattern_statistics',{}); n=max((s.get('surge_reviewed',0) for s in stats.values()),default=0)
    req=data.get('requests',{}); blocked=data.get('blocked',[]); candidates=data.get('candidates',[]); watch=data.get('market_watch',[])
    line('SURGE DNA RADAR',48); line('급등 구조 레이더',42); line(data.get('generated_at','')[:10],25,MUTED)
    section('분석 현황')
    line(f"급등 {data.get('historical_surge_count',0):,}건  /  비교군 {data.get('historical_control_count',0):,}건")
    line(f'공시 비교 {n}쌍  /  오류 {len(data.get("errors",[]))}건',29,GREEN if n>=20 else RED)
    line(f'공시 요청: 직접 {req.get("public",0)} / 대체 {req.get("provider",0)}',25,MUTED)
    line('차단: '+(', '.join(blocked) if blocked else '기록 없음'),25,RED if blocked else MUTED)
    line('표본 부족: 구조 점수 산출 금지' if n<20 else '탐색적 빈도 비교 / 계약 효력 미검증',29,YELLOW)
    section('급등 선행 구조 | 급등군 / 비교군')
    for k,s in stats.items():
        r=s.get('relative_frequency'); ratio=f'{r:.2f}배' if r is not None else '미확인'
        line(f"{NAMES.get(k,k)}  {s.get('surge_count',0)}/{n} vs {s.get('control_count',0)}/{n}  |  {ratio}",25,GREEN if s.get('eligible') else MUTED)
    section('구조 검토 후보 TOP 10')
    if not candidates: line('검증 부족 또는 기준 충족 후보 미확인',29,YELLOW)
    for r in candidates[:10]:
        line(f"{r['ticker']}  ${r['price']}  |  구조점수 {r.get('match_score','미확인')}",29,YELLOW)
        line(', '.join(NAMES.get(k,k) for k in r.get('matched_features',[])),25,MUTED)
        line('필요가격 / 일정 / 희석 위험: 미검증',25,MUTED)
    section('거래량 관찰 TOP 10 | SEC 미검증')
    for r in watch[:10]:
        v=r.get('volume_ratio_5d'); v=f'{v:.2f}배' if isinstance(v,(int,float)) else '미확인'
        line(f"{r['ticker']}  ${r['price']}  |  5일 거래량비 {v}",29)
    if not watch: line('관찰 후보 미확인',25,MUTED)
    line('가격 기준: '+str((watch or candidates or [{}])[0].get('price_date','미확인')),25,MUTED)
    line('상승 확률 및 매수 추천 아님. 계약 원문 검증 필요.',25,YELLOW)
    if y+32>im.height: raise RuntimeError('Image layout overflow')
    im.crop((0,0,1080,y+32)).save(output)

def main():
    data=json.loads(Path('surge_dna.json').read_text(encoding='utf-8'))
    output=Path('surge_dna_report.png'); render(data,output)
    token=os.getenv('TELEGRAM_BOT_TOKEN','').strip(); chat=os.getenv('TELEGRAM_CHAT_ID','').strip()
    if not token or not chat: raise RuntimeError('Telegram credentials missing; image saved')
    try:
        with output.open('rb') as f:
            response=requests.post(f'https://api.telegram.org/bot{token}/sendPhoto',data={'chat_id':chat,'caption':'SURGE DNA 급등 구조 레이더'},files={'photo':(output.name,f,'image/png')},timeout=60)
        if not response.ok or not response.json().get('ok'): raise RuntimeError('Telegram rejected image')
    except Exception:
        raise RuntimeError('Telegram image delivery failed; image saved as artifact') from None
    print('Telegram image sent')

if __name__=='__main__': main()
