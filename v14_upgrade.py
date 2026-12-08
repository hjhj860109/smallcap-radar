
import re
import json
from pathlib import Path


def install(g):
    original_evaluate = g['evaluate']
    original_evidence = g['evidence']
    original_integrated = g['integrated_report']
    original_api = g['api']
    prices = {}

    def api(path, **params):
        result = original_api(path, **params)
        if path == 'snapshots':
            for symbol, snap in result.items():
                trade = snap.get('latestTrade') or {}
                if trade.get('p'):
                    prices[symbol] = {
                        'price': trade['p'],
                        'timestamp': trade.get('t')
                    }
        return result

    def evaluate(*args, **kwargs):
        row = original_evaluate(*args, **kwargs)
        if row.get('status') != 'OK':
            return row

        gap = row['vwap_gap_pct']
        change = row['price_change_15m']
        rvol = row.get('same_time_rvol') or 0

        if gap < -3 and rvol >= 3:
            state = 'SELL_PRESSURE_OR_ABSORPTION_UNVERIFIED'
        elif gap >= -1 and row['low_defense'] and change >= 0:
            state = 'ACCUMULATION_CANDIDATE'
        else:
            state = 'NEUTRAL_OR_UNVERIFIED'

        row['flow_state'] = state
        row['quiet_accumulation'] = bool(
            row['quiet_accumulation']
            and state == 'ACCUMULATION_CANDIDATE'
        )

        if gap < -3:
            row['score'] = max(0, row['score'] - 20)

        return row

    def evidence(body, url):
        rows = original_evidence(body, url)

        form4 = bool(re.search(
            r'FORM\s*4\b|STATEMENT OF CHANGES IN BENEFICIAL OWNERSHIP',
            body, re.I
        )) or '/xslF345' in url

        out = []

        for row in rows:
            cat = row['category']
            excerpt = row['excerpt']

            if form4 and cat != 'INSIDER':
                continue

            if cat in (
                'WARRANT', 'FLOOR_RESET', 'CONVERTIBLE'
            ) and re.search(
                r'Table II|Title of Derivative Security|employee[s]?|stock options|equity incentive plan|preferred stock, debt securities, warrants',
                excerpt, re.I
            ):
                continue

            if cat == 'FLOOR_RESET' and not re.search(
                r'floor price|reset price|repricing|conversion price|warrant',
                excerpt, re.I
            ):
                continue

            row['verification'] = 'UNVERIFIED_TEXT_LEAD'
            out.append(row)

        return out

    def integrated_report():
        original_integrated()

        p = Path('radar_report.json')
        data = json.loads(p.read_text(encoding='utf-8'))

        v = data['v12']
        kept = []
        excluded = []

        for item in v['candidates']:
            ticker = item['ticker']
            snap = prices.get(ticker, {})
            price = (
                item.get('market', {}).get('price')
                or snap.get('price')
            )

            item['price_filter'] = (
                'UNKNOWN' if price is None
                else 'PASS' if .1 <= price <= 5
                else 'FAIL'
            )

            item['market_cap'] = 'UNKNOWN'
            item['snapshot'] = snap

            if item['price_filter'] == 'PASS':
                kept.append(item)
            else:
                excluded.append(item)

        v['candidates'] = kept

        v['china_sample'] = [
            x for x in v['china_sample']
            if x['ticker'] in {
                i['ticker'] for i in kept
            }
        ]

        data['v14'] = {
            'candidates': kept,
            'excluded_or_unverified': excluded,
            'verified_entry_count': 0,
            'market_cap_filter': 'UNAVAILABLE',
            'contract_effectiveness': 'UNVERIFIED'
        }

        p.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding='utf-8'
        )

        lines = [
            '\n## V14 최종 가격 필터 및 수급 보정',
            '이 섹션이 앞선 통합 관찰 순위를 대체합니다.',
            '가격 $0.10~$5 / 시총 미확인 / 계약 효력 미검증'
        ]

        for item in kept[:10]:
            r = item.get('market', {})
            lines.append(
                f"- {item['ticker']} | "
                f"{item['category']} | "
                f"{r.get('flow_state', '미확인')} | "
                f"점수 {r.get('score', '미확인')} | 보류"
            )

        lines.append(
            '제외 또는 가격 미확인: '
            + (
                ', '.join(x['ticker'] for x in excluded)
                or '없음'
            )
        )

        lines.append(
            '진입 최적 확정 0건. '
            'CTB·시총·계약 산식·병합 검증은 추가 데이터 필요.'
        )

        report = '\n'.join(lines) + '\n'

        with open(
            'radar_report_ko.md', 'a', encoding='utf-8'
        ) as f:
            f.write(report)

        print(report)

    g.update(
        api=api,
        evaluate=evaluate,
        evidence=evidence,
        integrated_report=integrated_report
    )
