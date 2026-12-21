"""실무 규칙(결제일·마감 시각·배당락·반올림)과 오류 9종 탐지를 확인하는 자동 테스트.

실행: python tests/test_rules.py   (pytest가 있으면 pytest tests 로도 실행됩니다)
"""
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from fundnav import rules as R  # noqa: E402
from fundnav.fund import Order  # noqa: E402
from fundnav.inject import ERROR_TYPES, run_experiment  # noqa: E402
from test_engine import build  # noqa: E402


def test_nav_rounding_half_up():
    # 원 미만 셋째 자리에서 반올림: 0.005는 올린다 (파이썬 round()의 짝수 반올림과 다름)
    assert R.round_nav(Decimal("1000.005")) == Decimal("1000.01")
    assert R.round_nav(Decimal("1000.015")) == Decimal("1000.02")
    assert R.round_nav(Decimal("1000.0049")) == Decimal("1000.00")
    assert R.floor_won(Decimal("1234.99")) == Decimal("1234")


def test_initial_subscription_starts_on_second_business_day():
    eng, *_ = build()
    eng.run()
    s0 = next(x for x in eng.order_log if x["oid"] == "S0")
    assert s0["nav_day"] == eng.cal[1]                 # 첫날 마감 전 신청 → 제2영업일
    assert s0["nav"] == R.INITIAL_NAV                  # 최초 기준가 1,000원
    assert eng.records[0].close_net_assets == 0         # 첫날은 설정 전


def test_cutoff_and_redemption_pay_day():
    eng, book, divs, orders, days = build()
    eng.orders = [Order("S0", days[0], "설정", amount=Decimal(5_000_000_000)),
                  Order("SA", days[5], "설정", amount=Decimal(100_000_000), before_cutoff=True),
                  Order("SB", days[5], "설정", amount=Decimal(100_000_000), before_cutoff=False),
                  Order("RA", days[10], "환매", units=Decimal(50_000_000), before_cutoff=True),
                  Order("RB", days[10], "환매", units=Decimal(50_000_000), before_cutoff=False)]
    eng.run()
    nav_day = {x["oid"]: x["nav_day"] for x in eng.order_log}
    assert nav_day["SA"] == days[6] and nav_day["SB"] == days[7]   # 15:30 전 제2영업일 / 후 제3영업일
    assert nav_day["RA"] == days[11] and nav_day["RB"] == days[12]
    pay = {oid: d for d, _, oid in eng.redemption_payables}
    assert pay["RA"] == days[13] and pay["RB"] == days[14]          # 제4영업일 / 제5영업일 지급


def test_equity_settlement_t_plus_2():
    eng, *_ = build()
    eng.run()
    idx = eng.idx
    late = [t for t in eng.trades if idx[t.day] + 2 < len(eng.cal)]
    assert late and all(idx[t.settle_date] == idx[t.day] + 2 for t in late)


def test_dividend_receivable_on_ex_date():
    eng, book, divs, orders, days = build()
    eng.run()
    dv = divs[0]
    i = eng.idx[dv.ex_date]
    held = eng.records[i - 1].holdings[dv.code]               # 배당락 전날 장 마감 보유분
    booked = [e for e in eng.L.entries if e.day == dv.ex_date and e.tag == "배당락"]
    assert len(booked) == 1
    amt = sum(dr for acct, dr, cr in booked[0].lines if acct == "미수배당금")
    assert amt == R.floor_won(held * dv.dps)
    paid = [e for e in eng.L.entries if e.day == dv.pay_date and e.tag == "배당입금"]
    assert len(paid) == 1


def test_all_nine_error_types_caught_before_publication():
    eng, book, divs, orders, days = build()
    trials, clean = run_experiment(book, divs, eng.weights, orders, days[0], days[-1], n_trials=3, seed=11)
    assert not clean                                            # 오류가 없으면 경고도 없음
    assert {t.etype for t in trials} == set(ERROR_TYPES)
    missed = [(t.etype, t.inject_day) for t in trials if not t.caught_before_publish]
    assert not missed, missed


def test_dividend_filter_by_date_verification():
    from fundnav.market import load_dividends
    path = ROOT / "data" / "reference" / "dividends.csv"
    allv = load_dividends(path)
    only = load_dividends(path, include_unverified_dates=False)
    assert len(only) < len(allv)
    assert all(d.date_verified for d in only)
    assert {(d.code, d.ex_date) for d in only} <= {(d.code, d.ex_date) for d in allv}


def test_date_verified_column_is_strict():
    # date_verified가 비어 있거나 true가 아닌 값이면 '미확인'으로 처리해야 한다
    import tempfile
    from fundnav.market import is_date_verified, load_dividends
    assert is_date_verified({"date_verified": "true"})
    assert is_date_verified({"date_verified": " TRUE "})
    for v in ("", "false", "yes", "확인", None):
        assert not is_date_verified({"date_verified": v})
    assert not is_date_verified({})                          # 열 자체가 없어도 미확인
    csv_text = ("code,name,ex_date,pay_date,dps,date_verified\n"
                "A,A,2026-07-10,2026-07-31,100,true\n"
                "B,B,2026-07-10,2026-07-31,100,\n"
                "C,C,2026-07-10,2026-07-31,100,maybe\n")
    with tempfile.TemporaryDirectory() as d:          # 끝나면 임시 폴더째 자동 삭제
        path = Path(d) / "dividends.csv"
        path.write_text(csv_text, encoding="utf-8")
        only = load_dividends(path, include_unverified_dates=False)
    assert [x.code for x in only] == ["A"]


def test_distribution_drop_day_boundaries():
    sys.path.insert(0, str(ROOT / "scripts"))
    from etf_replicate import distribution_drop_days
    cal = ["20260601", "20260602", "20260603", "20260604", "20260605"]
    out, skipped = distribution_drop_days(["20260601", "20260602", "20260603", "20260605", "20260530", "20260606"], cal)
    assert out == {"20260603": "20260601", "20260605": "20260603"}    # 기준일 2영업일 전
    assert {b for b, _ in skipped} == {"20260601", "20260602", "20260530", "20260606"}
    assert "20261231" not in out.values()                         # 음수 인덱스로 달력 끝을 집지 않음
    assert all(v in cal and v < k for k, v in out.items())


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok", t.__name__)
    print(f"{len(tests)}개 모두 통과")
