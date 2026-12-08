import os
import json
import hashlib
import time
import requests
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from PIL import Image, ImageDraw, ImageFont

KST = ZoneInfo("Asia/Seoul")
FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT = os.environ["TELEGRAM_CHAT_ID"].strip()

data = json.loads(
    Path("radar_report.json").read_text(encoding="utf-8")
)

v12 = data.get("v12", {})
candidates = v12.get("candidates", [])
china = v12.get("china_sample", [])
structures = {
    x["ticker"]: x
    for x in data.get("structural_review", [])
}
news = {
    x["market"]["symbol"]: x.get("news", {})
    for x in data.get("structure_candidates", [])
}

BG = "#101827"
CARD = "#202C40"
WHITE = "#FFFFFF"
GREEN = "#4ADE80"
RED = "#FCA5A5"
YELLOW = "#FBBF24"
BLUE = "#60A5FA"
GRAY = "#CBD5E1"

def font(size):
    return ImageFont.truetype(FONT, size)

def val(x):
    return "미확인" if x is None or x == "UNKNOWN" else str(x)

def usd(x):
    return "미확인" if x is None else f"${x:g}"

def pct(x):
    return "미확인" if x is None else f"{x:+.2f}%"

def wrap(draw, text, size, width):
    lines = []
    line = ""
    for ch in str(text):
        if ch == "\n":
            lines.append(line)
            line = ""
        elif draw.textlength(line + ch, font=font(size)) > width:
            lines.append(line)
            line = ch
        else:
            line += ch
    if line:
        lines.append(line)
    return lines

def render(title, subtitle, blocks, filename):
    img = Image.new("RGB", (1080, 16000), BG)
    d = ImageDraw.Draw(img)
    y = 40

    def text(t, size=30, color=WHITE, x=40):
        nonlocal y
        for line in wrap(d, t, size, 1040-x):
            d.text((x, y), line, font=font(size), fill=color)
            y += size + 14

    text("SMALLCAP RADAR V13", 46, BLUE)
    text(title, 40)
    text(subtitle, 26, GRAY)
    y += 20

    for block in blocks:
        start = y
        height = 40
        for t, size, color in block:
            height += len(wrap(d, t, size, 970)) * (size+14)
        d.rounded_rectangle(
            (25, start, 1055, start+height),
            radius=24, fill=CARD
        )
        y += 20
        for t, size, color in block:
            text(t, size, color, 55)
        y = start + height + 20

    text("수급 점수는 상승 확률이 아닙니다.", 26, GRAY)
    text("IEX 관측치 / SEC 표본 조회", 26, GRAY)
    text("미확인은 계약이나 위험의 부재를 뜻하지 않음.", 26, YELLOW)
    img.crop((0, 0, 1080, y+35)).save(filename)

def make_block(x):
    ticker = x["ticker"]
    r = x.get("market", {})
    st = structures.get(ticker, {})
    rv = r.get("same_time_rvol")
    score = r.get("score")
    clues = x.get("clues", [])
    filings = x.get("filings", [])
    block = [
        (f"{ticker}   {usd(r.get('price'))}", 44, WHITE),
        (x["category"], 30, BLUE),
        (
            f"등락 {pct(r.get('change_pct'))}  |  "
            f"RVOL {val(rv)}배  |  수급 {val(score)}점",
            29, GREEN if rv is not None and rv >= 3 else GRAY
        ),
        (
            f"VWAP {usd(r.get('session_vwap'))}  |  "
            f"5분 거래대금 {usd(r.get('dollar_volume_5m'))}",
            27, GRAY
        )
    ]

    reasons = []
    if r.get("volume_first"):
        reasons.append("가격 상승 전 거래량 증가")
    if r.get("quiet_accumulation"):
        reasons.append("가격 압축·저점 방어")
    if r.get("reignition_watch"):
        reasons.append("이전 급등 후 거래량 재증가")
    if r.get("vwap_recovery"):
        reasons.append("VWAP 회복")
    if not reasons:
        reasons.append("공시 목록 선행 포착")

    block.append(
        ("포착 이유: " + " / ".join(reasons), 29, GREEN)
    )

    if filings:
        f = filings[0]
        block.append((
            f"최근 공시: {val(f.get('formType'))} "
            f"{str(f.get('filedAt') or '')[:10]}",
            27, BLUE
        ))

    block.append((
        "계약 단서: " + (", ".join(clues) if clues else "미확인"),
        27, YELLOW
    ))

    for p in st.get("price_comparisons", [])[:2]:
        block.append((
            f"가격 문구: {p['label']} ${p['usd']} (효력 미확인)",
            26, YELLOW
        ))

    headlines = news.get(ticker, {}).get("items", [])
    if headlines:
        block.append((
            "뉴스 제목: " + str(headlines[0].get("headline", ""))[:160],
            26, BLUE
        ))
    else:
        block.append(("최신 뉴스: 미확인", 26, GRAY))

    block.extend([
        ("상승 명분: 확정 촉매·계약상 상승 필요성 미검증", 27, YELLOW),
        ("위험: ATM·전환·워런트·잔여 발행량 미검증", 27, RED),
        (
            f"SEC 원문 {max(0, x.get('documents_received', 0)-x.get('exhibits_received', 0))}건"
            f" / 첨부 {x.get('exhibits_received', 0)}건",
            26, GRAY
        ),
        ("최종 판단: 관찰 / 진입 보류", 31, YELLOW),
        ("관측 시각: " + val(r.get("asof")), 23, GRAY)
    ])
    return block

def send(method, filename, field, caption):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    for attempt in range(3):
        try:
            with open(filename, "rb") as f:
                res = requests.post(
                    url,
                    data={"chat_id": CHAT, "caption": caption},
                    files={field: f},
                    timeout=60
                )
            obj = res.json()
        except Exception:
            raise SystemExit("Telegram network error") from None

        if obj.get("ok"):
            print(method, "SUCCESS")
            return

        if res.status_code == 429 and attempt < 2:
            delay = obj.get("parameters", {}).get("retry_after", 5)
            time.sleep(min(max(int(delay), 1), 60))
            continue

        print(method, "HTTP", res.status_code)
        raise SystemExit("Telegram delivery failed")

now = datetime.now(KST)
subtitle = (
    f"거래일 {data.get('session')} | "
    f"작성 {now:%m/%d %H:%M} KST"
)

eligible = [
    x for x in candidates
    if isinstance(x.get("market", {}).get("price"), (int, float))
    and 0.1 <= x["market"]["price"] <= 5
]

top = eligible[:5]
unpriced = [
    x["ticker"] for x in candidates
    if x.get("market", {}).get("price") is None
]

blocks = [make_block(x) for x in top]

if not blocks:
    blocks = [[
        ("유효 핵심 후보 없음", 38, YELLOW),
        ("이번 탐색 결과 기준 / 무리한 진입 금지", 28, GRAY)
    ]]

blocks.append([
    ("별도 공시 관찰", 30, BLUE),
    (
        "가격 미확인: " + (", ".join(unpriced[:10]) or "없음"),
        27, GRAY
    ),
    ("시총 미확보 / 소형주 여부 추가 검증 필요", 26, YELLOW),
    ("진입 최적 확정: 0건", 32, YELLOW)
])

render(
    "핵심 관찰 TOP 5",
    subtitle,
    blocks,
    "radar_image.jpg"
)

china_blocks = []
for x in china[:5]:
    china_blocks.append([
        (x["ticker"], 42, WHITE),
        (x.get("location_hint", "미확인"), 28, BLUE),
        ("중국계 가능성 단서 / 실질 소재지 미검증", 27, YELLOW)
    ])

if not china_blocks:
    china_blocks = [[
        ("공시 표본 내 중국계 단서 0건", 32, YELLOW),
        ("중국계 전수 탐색이 완료된 것은 아님.", 28, GRAY)
    ]]

render(
    "CHINA 1.0 관찰",
    subtitle,
    china_blocks,
    "china_image.jpg"
)

# 자동 실행 시 동일 결과 중복 발송 방지
# 수동 실행 시 중복 여부와 관계없이 전송

signature = {
    "session": data.get("session"),
    "top": [
        {
            "ticker": x["ticker"],
            "category": x["category"],
            "phase": x["market"].get("phase"),
            "score_band": (x["market"].get("score") or 0)//10,
            "price": x["market"].get("price"),
            "rvol": x["market"].get("same_time_rvol"),
            "clues": x.get("clues", []),
            "filings": x.get("filings", [])
        }
        for x in top
    ],
    "china": china,
    "unpriced": unpriced
}

digest = hashlib.sha256(
    json.dumps(signature, sort_keys=True).encode()
).hexdigest()

state = Path("telegram_state.json")
old = {}

if state.exists():
    try:
        old = json.loads(state.read_text())
    except Exception:
        pass

manual_run = os.getenv("GITHUB_EVENT_NAME", "") == "workflow_dispatch"

if manual_run:
    print("Manual run detected: force Telegram delivery")

if old.get("digest") == digest and not manual_run:
    print("Duplicate report skipped")
else:
    send(
        "sendPhoto", "radar_image.jpg",
        "photo", "미국 소형주 핵심 포착"
    )
    time.sleep(2)

    send(
        "sendPhoto", "china_image.jpg",
        "photo", "중국계 공시 표본 관찰"
    )
    time.sleep(2)

    send(
        "sendDocument", "radar_report_ko.md",
        "document", "전체 상세 분석 리포트"
    )

    state.write_text(
        json.dumps({"digest": digest}),
        encoding="utf-8"
    )

    print("Telegram delivery complete: 3 reports sent")

print("V13 IMAGE REPORT COMPLETE")
