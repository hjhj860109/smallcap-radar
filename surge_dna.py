import os
import re
import json
import time
import html
import random
import urllib.request
import urllib.error
import urllib.parse

from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from collections import Counter, defaultdict
from functools import lru_cache

ET = ZoneInfo("America/New_York")
NOW = datetime.now(ET)
TODAY = NOW.date().isoformat()

UA = os.environ["SEC_USER_AGENT"].strip()

if not UA:
    raise RuntimeError("SEC_USER_AGENT missing")

SEC = "https://www.sec.gov"
DATA = "https://data.sec.gov"

CACHE = Path("surge_sec_cache")
CACHE.mkdir(exist_ok=True)

FORMS = {
    "8-K", "6-K", "10-Q", "10-K",
    "20-F", "40-F", "S-1", "S-1/A",
    "S-3", "S-3/A", "F-1", "F-1/A",
    "F-3", "F-3/A", "424B3", "424B5",
    "EFFECT", "PRE 14A", "DEF 14A"
}

PATTERNS = {
    "BABY_SHELF": [
        r"baby shelf",
        r"general instruction i\.?b\.?6",
        r"general instruction i\.?b\.?5",
        r"one.third.{0,150}public float"
    ],
    "RESET": [
        r"reset date",
        r"reset price",
        r"reset period",
        r"price adjustment date",
        r"repricing date"
    ],
    "ATM": [
        r"at.the.market offering",
        r"at.the.market sales agreement",
        r"equity distribution agreement"
    ],
    "DILUTION_RESTRICTION": [
        r"shall not.{0,150}at.the.market",
        r"prohibited from.{0,150}issuance",
        r"restriction on subsequent",
        r"shall not.{0,100}variable rate transaction"
    ],
    "CONVERTIBLE": [
        r"convertible promissory note",
        r"convertible debenture",
        r"convertible note",
        r"conversion price"
    ],
    "VARIABLE_PRICE": [
        r"lowest.{0,100}vwap",
        r"lowest.{0,100}closing price",
        r"variable conversion price",
        r"floor price"
    ],
    "EQUITY_LINE": [
        r"standby equity purchase agreement",
        r"equity line of credit",
        r"committed equity facility"
    ],
    "LISTING_PRESSURE": [
        r"minimum bid price requirement",
        r"bid price deficiency",
        r"regain compliance",
        r"delisting determination"
    ],
    "REVERSE_SPLIT": [
        r"reverse stock split",
        r"reverse share split",
        r"share consolidation"
    ],
    "CASH_PRESSURE": [
        r"substantial doubt.{0,180}going concern",
        r"insufficient cash",
        r"additional financing will be required",
        r"additional capital will be required"
    ],
    "WARRANT": [
        r"warrant exercise price",
        r"cashless exercise",
        r"warrant inducement",
        r"full.ratchet"
    ],
    "CATALYST": [
        r"pdufa",
        r"top.line results",
        r"clinical trial results",
        r"definitive merger agreement",
        r"anticipated closing date"
    ]
}

MAX_EVENTS = 100
MAX_CONTROLS = 100
MAX_CANDIDATES = 200
MAX_FILINGS = 5
LOOKBACK = 90

errors = []


def fetch(url):
    import hashlib

    key = hashlib.sha256(
        url.encode()
    ).hexdigest()

    file = CACHE / key

    if file.exists():
        age = time.time() - file.stat().st_mtime
        if age < 86400:
            return file.read_text(
                encoding="utf-8"
            )

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept-Encoding": "identity"
        }
    )

    for attempt in range(4):
        time.sleep(0.25)

        try:
            with urllib.request.urlopen(
                req, timeout=25
            ) as response:
                text = response.read().decode(
                    "utf-8", errors="replace"
                )

            file.write_text(
                text, encoding="utf-8"
            )
            return text

        except urllib.error.HTTPError as e:
            if e.code not in (
                429, 500, 502, 503, 504
            ):
                raise

            if attempt == 3:
                raise

            time.sleep(3 * (attempt + 1))


def get_json(url):
    return json.loads(fetch(url))


def plain(raw):
    raw = re.sub(
        r"<(script|style)\b[^>]*>.*?</\1>",
        " ", raw,
        flags=re.I | re.S
    )
    raw = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(
        r"\s+", " ", html.unescape(raw)
    )


def ticker_map():
    data = get_json(
        SEC + "/files/company_tickers.json"
    )

    return {
        v["ticker"].upper(): str(v["cik_str"])
        for v in data.values()
    }


@lru_cache(maxsize=3000)
def submissions(cik):
    return get_json(
        DATA + "/submissions/CIK"
        + cik.zfill(10) + ".json"
    )


def filing_rows(data):
    recent = data["filings"]["recent"]

    for i, form in enumerate(recent["form"]):
        yield {
            "form": form,
            "date": recent["filingDate"][i],
            "accession": recent[
                "accessionNumber"
            ][i],
            "document": recent[
                "primaryDocument"
            ][i]
        }


@lru_cache(maxsize=5000)
def filing_documents(cik, accession, doc):
    base = (
        SEC + "/Archives/edgar/data/"
        + str(int(cik)) + "/"
        + accession.replace("-", "") + "/"
    )

    url = base + urllib.parse.quote(doc)

    docs = [(url, plain(fetch(url)))]

    try:
        index = fetch(
            base + accession + "-index.htm"
        )

        links = re.findall(
            r'href="([^"]+)"',
            index,
            flags=re.I
        )

        exhibits = []

        for link in links:
            name = link.split("/")[-1]

            if not re.search(
                r"(exhibit|ex10|ex4|ex99|ex_10|ex_4)",
                name,
                re.I
            ):
                continue

            if not name.lower().endswith(
                (".htm", ".html", ".txt")
            ):
                continue

            target = urllib.parse.urljoin(
                base, link
            )

            if target.startswith(SEC + "/"):
                exhibits.append(target)

        for target in list(
            dict.fromkeys(exhibits)
        )[:2]:
            try:
                docs.append(
                    (target, plain(fetch(target)))
                )
            except Exception as e:
                errors.append(
                    {"url": target, "error": str(e)}
                )

    except Exception as e:
        errors.append(
            {"url": url, "error": str(e)}
        )

    return docs


def inspect(ticker, cutoff, mapping):
    cik = mapping.get(ticker)

    result = {
        "ticker": ticker,
        "cutoff": cutoff,
        "status": "UNVERIFIED",
        "features": [],
        "evidence": [],
        "filings_reviewed": 0
    }

    if not cik:
        result["status"] = "NO_CIK"
        return result

    start = (
        datetime.fromisoformat(cutoff)
        - timedelta(days=LOOKBACK)
    ).date().isoformat()

    try:
        rows = [
            x for x in filing_rows(
                submissions(cik)
            )
            if start <= x["date"] < cutoff
            and x["form"] in FORMS
        ]

        rows.sort(
            key=lambda x: x["date"],
            reverse=True
        )

        features = set()
        evidence = []

        for filing in rows[:MAX_FILINGS]:
            try:
                docs = filing_documents(
                    cik,
                    filing["accession"],
                    filing["document"]
                )

                result["filings_reviewed"] += 1

                for url, text in docs:
                    for name, patterns in PATTERNS.items():
                        for pattern in patterns:
                            match = re.search(
                                pattern,
                                text,
                                flags=re.I
                            )

                            if not match:
                                continue

                            features.add(name)

                            if len(evidence) < 40:
                                evidence.append({
                                    "type": name,
                                    "date": filing["date"],
                                    "form": filing["form"],
                                    "url": url,
                                    "excerpt": text[
                                        max(0, match.start()-120):
                                        match.end()+180
                                    ]
                                })

                            break

            except Exception as e:
                errors.append({
                    "ticker": ticker,
                    "error": str(e)
                })

        result["features"] = sorted(features)
        result["evidence"] = evidence

        if result["filings_reviewed"]:
            result["status"] = "SCREENED"
        else:
            result["status"] = "NO_REVIEWED_FILINGS"

    except Exception as e:
        result["status"] = "ERROR"

        errors.append({
            "ticker": ticker,
            "error": str(e)
        })

    return result


def unique_sample(rows, limit):
    seen = set()
    output = []

    for row in rows:
        ticker = row["ticker"]

        if ticker in seen:
            continue

        seen.add(ticker)
        output.append(row)

        if len(output) >= limit:
            break

    return output


def evaluate_patterns(positive, negative):
    pos = [
        x for x in positive
        if x["status"] == "SCREENED"
    ]

    neg = [
        x for x in negative
        if x["status"] == "SCREENED"
    ]

    pc = Counter(
        f for x in pos for f in x["features"]
    )

    nc = Counter(
        f for x in neg for f in x["features"]
    )

    stats = {}

    for feature in PATTERNS:
        a = pc[feature]
        b = nc[feature]

        p = (a + 1) / (len(pos) + 2)
        n = (b + 1) / (len(neg) + 2)

        stats[feature] = {
            "surge_count": a,
            "control_count": b,
            "surge_reviewed": len(pos),
            "control_reviewed": len(neg),
            "relative_frequency": round(p/n, 3),
            "eligible": (
                len(pos) >= 20
                and len(neg) >= 20
                and a >= 5
                and p/n >= 1.5
            )
        }

    return stats


def main():
    history = json.loads(
        Path("surge_history.json").read_text()
    )

    events = history["events"]

    with open(
        "surge_controls.jsonl",
        encoding="utf-8"
    ) as f:
        controls = [
            json.loads(line)
            for line in f if line.strip()
        ]

    mapping = ticker_map()

    events.sort(
        key=lambda x: x["date"],
        reverse=True
    )

    sample = unique_sample(
        events, MAX_EVENTS
    )

    # Select controls from similar dates
    # and previous-close price ranges.
    by_date = defaultdict(list)

    for row in controls:
        by_date[row["date"]].append(row)

    rng = random.Random(42)
    negative_sample = []
    used = set()

    for event in sample:
        price = event["previous_close"]

        pool = [
            x for x in by_date[event["date"]]
            if x["ticker"] != event["ticker"]
            and x["ticker"] not in used
            and price / 2
            <= x["previous_close"]
            <= price * 2
        ]

        if pool:
            row = rng.choice(pool)
            negative_sample.append(row)
            used.add(row["ticker"])

        if len(negative_sample) >= MAX_CONTROLS:
            break

    positive = []
    negative = []

    for label, rows, output in [
        ("SURGE", sample, positive),
        ("CONTROL", negative_sample, negative)
    ]:
        for i, row in enumerate(rows, 1):
            print(
                label, i, len(rows),
                row["ticker"], flush=True
            )

            result = inspect(
                row["ticker"],
                row["date"],
                mapping
            )

            result["market"] = row
            output.append(result)

    stats = evaluate_patterns(
        positive, negative
    )

    latest_date = max(
        x["date"] for x in events + controls
    )

    recent_surges = {
        x["ticker"] for x in events
        if x["date"] >= (
            datetime.fromisoformat(latest_date)
            - timedelta(days=7)
        ).date().isoformat()
    }

    pool = [
        x for x in controls
        if x["date"] == latest_date
        and x["ticker"] not in recent_surges
        and 0.10 <= x["close"] <= 5.00
    ]

    pool.sort(
        key=lambda x: x["pre_event"][
            "volume_ratio_5d"
        ],
        reverse=True
    )

    candidates = []

    for i, row in enumerate(
        pool[:MAX_CANDIDATES], 1
    ):
        print(
            "CANDIDATE", i,
            row["ticker"], flush=True
        )

        result = inspect(
            row["ticker"],
            TODAY,
            mapping
        )

        matches = [
            f for f in result["features"]
            if stats[f]["eligible"]
        ]

        if not matches:
            continue

        score = sum(
            min(
                stats[f]["relative_frequency"],
                5
            )
            for f in matches
        )

        result.update({
            "price": row["close"],
            "price_date": latest_date,
            "matched_features": matches,
            "match_score": round(score, 2),
            "judgment": "MANUAL_REVIEW",
            "trigger_date": "UNVERIFIED",
            "required_price": "UNVERIFIED"
        })

        candidates.append(result)

    candidates.sort(
        key=lambda x: x["match_score"],
        reverse=True
    )

    report = {
        "generated_at": NOW.isoformat(),
        "historical_surge_count": len(events),
        "historical_control_count": len(controls),
        "positive": positive,
        "negative": negative,
        "pattern_statistics": stats,
        "candidate_pool": len(pool),
        "candidate_limit": MAX_CANDIDATES,
        "candidates": candidates,
        "errors": errors,
        "validation": "EXPLORATORY_ONLY"
    }

    Path("surge_dna.json").write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    names = {
        "BABY_SHELF": "Baby Shelf",
        "RESET": "리셋",
        "ATM": "ATM",
        "DILUTION_RESTRICTION": "희석 제한",
        "CONVERTIBLE": "전환사채",
        "VARIABLE_PRICE": "변동 전환가",
        "EQUITY_LINE": "SEPA/ELOC",
        "LISTING_PRESSURE": "상장유지",
        "REVERSE_SPLIT": "병합",
        "CASH_PRESSURE": "자금 부족",
        "WARRANT": "워런트",
        "CATALYST": "이벤트"
    }

    lines = [
        "# SURGE DNA 급등 구조 레이더",
        "",
        f"기준일: {TODAY}",
        f"과거 급등 사례: {len(events)}",
        f"급등 표본: {len(positive)}",
        f"비급등 표본: {len(negative)}",
        f"후보 수: {len(candidates)}",
        f"수집 오류: {len(errors)}",
        "",
        "※ 탐색적 분석이며 상승 확률이 아님.",
        "※ 계약 효력 및 실제 가격 검증 필요.",
        "",
        "## 급등 선행 특징"
    ]

    for name, stat in sorted(
        stats.items(),
        key=lambda x: x[1][
            "relative_frequency"
        ],
        reverse=True
    ):
        lines.append(
            f"- {names[name]}: "
            f"급등 {stat['surge_count']}/"
            f"{stat['surge_reviewed']}, "
            f"비급등 {stat['control_count']}/"
            f"{stat['control_reviewed']}, "
            f"빈도비 {stat['relative_frequency']}배"
        )

    lines.append("")
    lines.append("## 미급등 구조 검토 후보")

    for row in candidates[:20]:
        labels = ", ".join(
            names[f]
            for f in row["matched_features"]
        )

        lines.extend([
            "",
            f"### {row['ticker']}",
            f"- 기준가: ${row['price']}",
            f"- 유사 특징: {labels}",
            f"- 구조 점수: {row['match_score']}",
            "- 판단: 계약 원문 교차검증 필요"
        ])

        for evidence in row["evidence"]:
            if evidence["type"] in row[
                "matched_features"
            ]:
                lines.append(
                    f"- {evidence['date']} "
                    f"{evidence['form']}: "
                    f"{evidence['url']}"
                )
                break

    if not candidates:
        lines.append(
            "유효한 유사 구조 후보 없음."
        )

    message = "\n".join(lines)

    Path("surge_dna_report.md").write_text(
        message,
        encoding="utf-8"
    )

    print(message, flush=True)

    token = os.getenv(
        "TELEGRAM_BOT_TOKEN", ""
    ).strip()

    chat = os.getenv(
        "TELEGRAM_CHAT_ID", ""
    ).strip()

    if token and chat:
        summary = "\n".join(
            lines[:9]
        )

        for row in candidates[:10]:
            summary += (
                f"\n\n{row['ticker']} "
                f"${row['price']}\n"
                + ", ".join(
                    names[f] for f in row[
                        "matched_features"
                    ]
                )
                + "\n계약 검증 필요"
            )

        payload = urllib.parse.urlencode({
            "chat_id": chat,
            "text": summary[:3900]
        }).encode()

        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/"
                f"bot{token}/sendMessage",
                data=payload
            )

            with urllib.request.urlopen(
                req, timeout=30
            ) as response:
                response.read()

            print("Telegram sent")

        except Exception:
            print("Telegram delivery failed")


if __name__ == "__main__":
    main()
