"""오류 주입 실험: 실무에서 실제로 일어나는 유형의 오류를 일부러 넣고, 검증 규칙이 잡아내는지 잰다."""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .fund import Faults, FundEngine, Order
from .market import Dividend, PriceBook
from .verify import run_checks, recalc_without_ledger

ERROR_TYPES = {
    "가격 자릿수 오입력(x10)": "보유 종목 하나의 평가가격을 10배로 입력",
    "가격 숫자 뒤바뀜": "종가의 두 자리 숫자를 바꿔 입력(예: 109,600 → 106,900)",
    "전일 가격으로 평가": "보유 종목 하나를 당일 종가 대신 전일 종가로 평가",
    "배당락 미수배당 누락": "배당락일에 미수배당금을 계상하지 않음",
    "보수율 오입력": "운용보수 연 0.45%를 4.5%로 잘못 등록",
    "매수 분개 이중 기록": "같은 매수 체결을 원장에 두 번 기록",
    "결제 출금 이중 기록": "매수대금 결제를 두 번 출금 처리",
    "설정 좌수 계산 오류": "설정 좌수를 전일 기준가로 계산",
    "환매 기준가 적용일 오류": "환매대금을 신청일 기준가로 계산",
}


@dataclass
class Trial:
    etype: str
    inject_day: date
    target: str
    detected_by: list[str]
    first_rules: list[str]          # 가장 먼저 경고가 난 날에 걸린 규칙
    first_detect_day: date | None
    max_nav_err_bp: float
    caught_before_publish: bool     # 틀린 기준가가 처음 공고되는 날(또는 그 전)에 잡았는지
    over_correction_limit: bool   # 변경 전후 차이가 재공고 판단 기준(국내주식형 20bp)을 넘는지
    over_trustee_limit: bool      # 신탁업자 시정요구(30bp) 여부


def _swap_digits(p: Decimal) -> Decimal:
    s = str(int(p))
    if len(s) < 3:
        return p * 10
    # 앞에서 둘째·셋째 자리를 바꾼다 (같으면 첫째·둘째)
    a, b = (1, 2) if s[1] != s[2] else (0, 1)
    t = list(s)
    t[a], t[b] = t[b], t[a]
    q = Decimal("".join(t))
    return q if q != p else p + 100


def make_faults(etype: str, eng_clean: FundEngine, dividends: list[Dividend], rnd: random.Random):
    cal = eng_clean.cal
    recs = eng_clean.records
    # 정렬해서 고른다: 입력 파일의 행 순서와 상관없이 같은 시드면 같은 실험이 된다
    held_days = sorted((r.day, c) for r in recs[5:-5] for c, q in r.holdings.items() if q)
    f = Faults()
    if etype in ("가격 자릿수 오입력(x10)", "가격 숫자 뒤바뀜", "전일 가격으로 평가"):
        d, c = rnd.choice(held_days)
        p = eng_clean.book.prices[c][d]
        if etype.startswith("가격 자릿수"):
            f.price_override[(c, d)] = p * 10
        elif etype.startswith("가격 숫자"):
            f.price_override[(c, d)] = _swap_digits(p)
        else:
            # 전날과 종가가 같은 날에 넣으면 실제로는 틀린 게 없으므로, 종가가 달라진 날에서만 고른다
            moved = [(d2, c2) for d2, c2 in held_days
                     if eng_clean.book.prices[c2][cal[cal.index(d2) - 1]] != eng_clean.book.prices[c2][d2]]
            d, c = rnd.choice(moved)
            prev = cal[cal.index(d) - 1]
            f.price_override[(c, d)] = eng_clean.book.prices[c][prev]
        return f, d, c
    if etype == "배당락 미수배당 누락":
        cands = [dv for dv in dividends if dv.ex_date in eng_clean.idx and eng_clean.idx[dv.ex_date] > 0
                 and recs[eng_clean.idx[dv.ex_date] - 1].holdings.get(dv.code, 0) > 0]
        dv = rnd.choice(cands)
        f.skip_dividend.add((dv.code, dv.ex_date))
        return f, dv.ex_date, dv.name
    if etype == "보수율 오입력":
        d = rnd.choice(cal[5:-10])
        f.fee_rate_override["운용보수"] = (d, Decimal("0.045"))
        return f, d, "운용보수"
    if etype in ("매수 분개 이중 기록", "결제 출금 이중 기록"):
        buys = [t for t in eng_clean.trades if t.side == "매수" and cal[5] <= t.day <= cal[-6]]
        t = rnd.choice(buys)
        if etype.startswith("매수"):
            f.duplicate_trade.add((t.day, t.code))
            return f, t.day, t.code
        f.double_settlement.add((t.day, t.code))
        return f, t.settle_date, t.code
    if etype == "설정 좌수 계산 오류":
        subs = [x for x in eng_clean.order_log if x["kind"] == "설정" and eng_clean.idx[x["nav_day"]] > 1]
        x = rnd.choice(subs)
        f.units_prev_nav.add(x["oid"])
        return f, x["nav_day"], x["oid"]
    if etype == "환매 기준가 적용일 오류":
        reds = [x for x in eng_clean.order_log if x["kind"] == "환매"]
        x = rnd.choice(reds)
        f.redemption_wrong_day.add(x["oid"])
        return f, x["nav_day"], x["oid"]
    raise KeyError(etype)


def run_experiment(book: PriceBook, dividends: list[Dividend], weights: dict, orders: list[Order],
                   start: date, end: date, n_trials: int = 30, seed: int = 42) -> tuple[list[Trial], list]:
    clean = FundEngine(book, dividends, weights, orders, start, end)
    clean.run()
    tr_clean = recalc_without_ledger(book, dividends, clean.trades, orders, clean.cal)
    base = {(f.day, f.rule, f.detail) for f in run_checks(clean, tr_clean, dividends)}
    clean_findings = [f for f in run_checks(clean, tr_clean, dividends) if f.severity != "정보"]
    true_nav = {r.day: r.published_nav for r in clean.records}

    rnd = random.Random(seed)
    trials: list[Trial] = []
    for etype in ERROR_TYPES:
        for _ in range(n_trials):
            faults, d0, target = make_faults(etype, clean, dividends, rnd)
            eng = FundEngine(book, dividends, weights, orders, start, end, faults=faults)
            eng.run()
            tr = recalc_without_ledger(book, dividends, eng.trades, orders, eng.cal)
            fs = [f for f in run_checks(eng, tr, dividends)
                  if f.severity != "정보" and (f.day, f.rule, f.detail) not in base and f.day >= d0]
            rules = sorted({f.rule for f in fs})
            first = min((f.day for f in fs), default=None)
            first_rules = sorted({f.rule for f in fs if f.day == first})
            errs = [abs(r.published_nav - true_nav[r.day]) / true_nav[r.day] for r in eng.records if r.day >= d0]
            mx = max(errs, default=Decimal(0))
            bad_pub = min((r.day for r in eng.records if r.day >= d0 and r.published_nav != true_nav[r.day]), default=None)
            caught = first is not None and (bad_pub is None or first <= bad_pub)
            trials.append(Trial(etype, d0, str(target), rules, first_rules, first, float(mx * 10000), caught,
                                mx > Decimal("0.002"), mx > Decimal("0.003")))
    return trials, clean_findings
