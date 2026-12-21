"""실제 은행주 종가로 가상 펀드를 운용하고, 신탁업자 방식 재계산·공고 전 점검을 돌린다."""
from __future__ import annotations

import csv
import random
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fundnav.fund import FundEngine, Order          # noqa: E402
from fundnav.market import PriceBook, load_dividends, to_date  # noqa: E402
from fundnav.verify import run_checks, recalc_without_ledger  # noqa: E402

RAW = ROOT / "data" / "raw"


def market_cap_weights(day) -> dict[str, Decimal]:
    cap = {}
    with open(RAW / "stock_prices.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if to_date(r["basDt"]) == day:
                cap[r["srtnCd"]] = Decimal(r["clpr"]) * Decimal(r["lstgStCnt"])
    tot = sum(cap.values())
    # 종목코드 순으로 정렬: 시세 파일의 행 순서가 달라도 같은 결과가 나오게
    return {c: cap[c] / tot for c in sorted(cap)}


def make_orders(cal, seed=2026):
    rnd = random.Random(seed)
    # 최초 설정: 첫 데이터일(6/1) 15:30 전 신청 → 신청일을 제1영업일로 세어 제2영업일(6/2)
    # 기준가 1,000원으로 설정된다. 그래서 6/1 순자산은 0원이고 운용은 6/2부터 시작한다.
    orders = [Order("S0", cal[0], "설정", amount=Decimal(10_000_000_000))]
    for k, d in enumerate(cal[1:-6], 1):
        if rnd.random() < 0.35:
            orders.append(Order(f"S{k}", d, "설정", amount=Decimal(rnd.randint(100, 800)) * 1_000_000,
                                before_cutoff=rnd.random() < 0.7))
        if rnd.random() < 0.25:
            orders.append(Order(f"R{k}", d, "환매", units=Decimal(rnd.randint(100, 600)) * 1_000_000,
                                before_cutoff=rnd.random() < 0.7))
    return orders


def build():
    book = PriceBook.from_api_csv(RAW / "stock_prices.csv")
    divs = load_dividends(ROOT / "data" / "reference" / "dividends.csv")
    cal = book.calendar
    w = market_cap_weights(cal[0])
    orders = make_orders(cal)
    eng = FundEngine(book, divs, w, orders, cal[0], cal[-1])
    return eng, book, divs, orders, cal


if __name__ == "__main__":
    eng, book, divs, orders, cal = build()
    recs = eng.run()
    tr = recalc_without_ledger(book, divs, eng.trades, orders, eng.cal)
    mism = [(r.day, r.published_nav, t.nav) for r, t in zip(recs, tr) if r.published_nav != t.nav]
    print("영업일", len(recs), "| 체결", len(eng.trades), "| 설정·환매", len(orders))
    print("기준가 첫날/마지막", recs[0].published_nav, recs[-1].published_nav, "| 장부≠재계산", len(mism))
    print("대차일치", eng.L.trial_balance_ok(), "| 순자산=자본", eng.L.net_assets() == eng.L.equity_side())
    fs = [f for f in run_checks(eng, tr, divs) if f.severity != "정보"]
    from collections import Counter
    print("경고 이상", len(fs), Counter(f.rule for f in fs))
    for f in fs[:15]:
        print(" ", f.day, f.rule, f.severity, f.detail)
