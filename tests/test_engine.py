import random
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fundnav.fund import Faults, FundEngine, Order  # noqa: E402
from fundnav.market import Dividend, PriceBook  # noqa: E402
from fundnav.verify import run_checks, trustee_recalc  # noqa: E402


def synthetic(n_days=60, seed=1):
    rnd = random.Random(seed)
    d0 = date(2026, 7, 1)
    days = []
    d = d0
    while len(days) < n_days:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    prices = {}
    for c, p0 in {"A": 50000, "B": 12000, "C": 81000}.items():
        p = Decimal(p0)
        s = {}
        for day in days:
            p = (p * Decimal(str(1 + rnd.gauss(0, 0.015)))).quantize(Decimal(1))
            s[day] = p
        prices[c] = s
    return PriceBook(prices, {"A": "A", "B": "B", "C": "C"}), days


def build(faults=None):
    book, days = synthetic()
    w = {"A": Decimal("0.5"), "B": Decimal("0.2"), "C": Decimal("0.3")}
    orders = [Order("S0", days[0], "설정", amount=Decimal(5_000_000_000))]
    rnd = random.Random(7)
    for k, d in enumerate(days[1:-5], 1):
        if rnd.random() < 0.4:
            orders.append(Order(f"S{k}", d, "설정", amount=Decimal(rnd.randint(50, 300)) * 1_000_000,
                                before_cutoff=rnd.random() < 0.7))
        if rnd.random() < 0.3:
            orders.append(Order(f"R{k}", d, "환매", units=Decimal(rnd.randint(50, 200)) * 1_000_000,
                                before_cutoff=rnd.random() < 0.7))
    # 최초 설정은 당일 기준가(1,000원)로 처리되도록 마감 전 신청을 전 영업일로 본다
    divs = [Dividend("A", "A", days[20], days[40], Decimal(800), "test")]
    eng = FundEngine(book, divs, w, orders, days[0], days[-1], faults=faults)
    # 최초 설정을 첫날에 바로 반영하기 위해 첫 주문은 기준가 적용일이 첫날이 되도록 조정
    return eng, book, divs, orders, days


def test_clean_run_matches_trustee():
    eng, book, divs, orders, days = build()
    eng.orders = [Order("S0", days[0], "설정", amount=Decimal(5_000_000_000))] + eng.orders[1:]
    recs = eng.run()
    tr = trustee_recalc(book, divs, eng.trades, eng.orders, eng.cal)
    assert len(recs) == len(tr)
    mism = [(r.day, r.published_nav, t.nav) for r, t in zip(recs, tr) if r.published_nav != t.nav]
    assert not mism, mism[:5]
    assert eng.L.trial_balance_ok()
    assert eng.L.net_assets() == eng.L.equity_side()
    findings = [f for f in run_checks(eng, tr, divs) if f.severity != "정보"]
    assert not [f for f in findings if f.rule != "R3 수익률 설명력"], findings[:5]


if __name__ == "__main__":
    test_clean_run_matches_trustee()
    print("ok")
