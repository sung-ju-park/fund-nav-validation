"""펀드 회계 엔진: 매 영업일 기준가 공고 → 결제 → 설정·환매 → 배당락 → 매매 → 평가 → 보수·이자 계상 → 마감.

운용사(또는 사무관리회사)가 기준가를 계산하는 쪽을 흉내 낸다. 검증 쪽(verify.py)은 이 코드와 다른 방식으로
같은 숫자를 다시 계산한다.
"""
from __future__ import annotations

import calendar as _cal
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from . import rules as R
from .ledger import Ledger
from .market import Dividend, PriceBook

FEE_ACCOUNTS = {"운용보수": "미지급운용보수", "판매보수": "미지급판매보수",
                "수탁보수": "미지급수탁보수", "사무관리보수": "미지급사무관리보수"}


@dataclass(frozen=True)
class Order:
    oid: str
    request_date: date
    kind: str                 # "설정" 또는 "환매"
    amount: Decimal = Decimal(0)   # 설정 금액(원)
    units: Decimal = Decimal(0)    # 환매 좌수
    before_cutoff: bool = True


@dataclass(frozen=True)
class Trade:
    day: date
    code: str
    side: str                 # "매수"/"매도"
    qty: int
    price: Decimal
    commission: Decimal
    tax: Decimal
    settle_date: date


@dataclass
class Faults:
    """오류 주입용 스위치. 기본값은 모두 '오류 없음'."""
    price_override: dict = field(default_factory=dict)      # (code, day) -> 잘못 입력된 평가가격
    skip_dividend: set = field(default_factory=set)         # {(code, ex_date)}
    fee_rate_override: dict = field(default_factory=dict)   # fee name -> (적용 시작일, 잘못된 연율)
    duplicate_trade: set = field(default_factory=set)       # {(day, code)} 매수 분개를 두 번 기록
    units_prev_nav: set = field(default_factory=set)        # {order id} 전일 기준가로 좌수 계산
    double_settlement: set = field(default_factory=set)     # {(day, code)} 결제 출금을 두 번 기록
    redemption_wrong_day: set = field(default_factory=set)  # {order id} 신청일 기준가로 환매 계산


@dataclass
class DayRecord:
    day: date
    published_nav: Decimal       # 당일 공고 기준가 (전일 마감 기준)
    close_net_assets: Decimal    # 당일 마감 순자산
    close_units: Decimal         # 당일 마감 좌수(원본)
    sub_units: Decimal = Decimal(0)
    red_units: Decimal = Decimal(0)
    sub_amount: Decimal = Decimal(0)
    red_amount: Decimal = Decimal(0)
    fee_accrued: dict = field(default_factory=dict)
    holdings: dict = field(default_factory=dict)
    prices_used: dict = field(default_factory=dict)
    cash: Decimal = Decimal(0)


class FundEngine:
    def __init__(self, book: PriceBook, dividends: list[Dividend], weights: dict[str, Decimal],
                 orders: list[Order], start: date, end: date, fund_type: str = "domestic_equity",
                 faults: Faults | None = None, cash_buffer: Decimal = Decimal("0.01"),
                 drift_band: Decimal = Decimal("0.002")):
        self.book = book
        self.cal = [d for d in book.calendar if start <= d <= end]
        self.idx = {d: i for i, d in enumerate(self.cal)}
        self.dividends = dividends
        self.weights = weights
        self.orders = orders
        self.fund_type = fund_type
        self.f = faults or Faults()
        self.cash_buffer = cash_buffer
        self.drift_band = drift_band

        self.L = Ledger()
        self.qty: dict[str, int] = {c: 0 for c in weights}
        self.cost: dict[str, Decimal] = {c: Decimal(0) for c in weights}
        self.trades: list[Trade] = []          # 체결 확인서(진실)
        self.records: list[DayRecord] = []
        self.order_log: list[dict] = []        # 판매사 쪽 설정·환매 처리 기록
        self.dividend_receivables: list[tuple[date, Decimal, str]] = []  # (지급일, 금액, 종목)
        self.redemption_payables: list[tuple[date, Decimal, str]] = []
        self.fee_log: list[dict] = []

    # ── 도우미 ─────────────────────────────────────────
    def day_offset(self, d: date, n: int) -> date | None:
        """d를 제1영업일로 셀 때 제n영업일."""
        i = self.idx[d] + (n - 1)
        return self.cal[i] if i < len(self.cal) else None

    def eval_price(self, code: str, d: date) -> Decimal | None:
        if (code, d) in self.f.price_override:
            return self.f.price_override[(code, d)]
        return self.book.prices.get(code, {}).get(d)

    def trade_price(self, code: str, d: date) -> Decimal | None:
        return self.book.prices.get(code, {}).get(d)   # 체결은 실제 종가(오류 주입 대상 아님)

    def fee_rate(self, name: str, d: date) -> Decimal:
        if name in self.f.fee_rate_override:
            since, wrong = self.f.fee_rate_override[name]
            if d >= since:
                return wrong
        return R.FEE_RATES[name]

    @staticmethod
    def is_month_end(cal: list[date], i: int) -> bool:
        return i == len(cal) - 1 or cal[i + 1].month != cal[i].month

    # ── 실행 ───────────────────────────────────────────
    def run(self) -> list[DayRecord]:
        prev_close_na = Decimal(0)
        prev_units = Decimal(0)
        prev_nav = R.INITIAL_NAV
        # 기준가 적용일별로 주문 정리
        by_nav_day: dict[date, list[Order]] = {}
        for o in self.orders:
            n = (R.SUB_NAV_DAY if o.kind == "설정" else R.RED_NAV_DAY)[o.before_cutoff]
            nd = self.day_offset(o.request_date, n)
            if nd:
                by_nav_day.setdefault(nd, []).append(o)

        for i, d in enumerate(self.cal):
            L = self.L
            # A. 공고 기준가
            if i == 0 or prev_units == 0:
                nav = R.INITIAL_NAV
            else:
                nav = R.round_nav(prev_close_na / prev_units * R.NAV_UNIT)
            rec = DayRecord(d, nav, Decimal(0), Decimal(0))

            # B. 결제일 도래분
            for t in [t for t in self.trades if t.settle_date == d]:
                if t.side == "매수":
                    amt = t.qty * t.price + t.commission
                    times = 2 if (t.day, t.code) in self.f.double_settlement else 1
                    for _ in range(times):
                        L.post(d, f"매수대금 결제 {t.code}", [("미지급금(매수대금)", amt, 0), ("현금및예금", 0, amt)], "결제")
                else:
                    amt = t.qty * t.price - t.commission - t.tax
                    L.post(d, f"매도대금 수령 {t.code}", [("현금및예금", amt, 0), ("미수입금(매도대금)", 0, amt)], "결제")
            for pay_d, amt, oid in [x for x in self.redemption_payables if x[0] == d]:
                L.post(d, f"환매대금 지급 {oid}", [("미지급환매금", amt, 0), ("현금및예금", 0, amt)], "환매지급")
            for pay_d, amt, code in [x for x in self.dividend_receivables if x[0] == d]:
                L.post(d, f"배당금 입금 {code}", [("현금및예금", amt, 0), ("미수배당금", 0, amt)], "배당입금")

            # C. 설정·환매 (당일 공고 기준가 적용)
            for o in by_nav_day.get(d, []):
                use_nav = nav
                if o.kind == "설정":
                    if o.oid in self.f.units_prev_nav and i > 0:
                        use_nav = self.records[-1].published_nav
                    units = (o.amount * R.NAV_UNIT / use_nav).quantize(Decimal(1), rounding="ROUND_DOWN")
                    eq = o.amount - units
                    L.post(d, f"설정 {o.oid}", [("현금및예금", o.amount, 0), ("원본", 0, units),
                                                 L.dr("수익조정금", -eq)], "설정")
                    rec.sub_units += units
                    rec.sub_amount += o.amount
                    self.order_log.append({"oid": o.oid, "kind": "설정", "nav_day": d, "nav": nav,
                                           "amount": o.amount, "units": units})
                else:
                    if o.oid in self.f.redemption_wrong_day:
                        use_nav = self.records[self.idx[o.request_date]].published_nav
                    units = o.units
                    payout = R.floor_won(units * use_nav / R.NAV_UNIT)
                    pay_d = self.day_offset(o.request_date, R.RED_PAY_DAY[o.before_cutoff]) or self.cal[-1]
                    L.post(d, f"환매 {o.oid}", [("원본", units, 0), L.dr("수익조정금", payout - units),
                                                 ("미지급환매금", 0, payout)], "환매")
                    self.redemption_payables.append((pay_d, payout, o.oid))
                    rec.red_units += units
                    rec.red_amount += payout
                    self.order_log.append({"oid": o.oid, "kind": "환매", "nav_day": d, "nav": nav,
                                           "amount": payout, "units": units})

            # D. 배당락: 전일 마감 보유분이 권리를 가진다
            for dv in self.dividends:
                if dv.ex_date == d and self.qty.get(dv.code, 0) > 0:
                    if (dv.code, d) in self.f.skip_dividend:
                        continue
                    amt = R.floor_won(self.qty[dv.code] * dv.dps)
                    L.post(d, f"배당락 미수배당 {dv.name}", [("미수배당금", amt, 0), ("배당수익", 0, amt)], "배당락")
                    self.dividend_receivables.append((dv.pay_date, amt, dv.code))

            # E. 종가 매매(목표 비중 맞추기)
            self._rebalance(d, i, flows=bool(by_nav_day.get(d)))

            # F. 시가평가
            mv = Decimal(0)
            for c, q in self.qty.items():
                if q:
                    p = self.eval_price(c, d)
                    rec.prices_used[c] = p
                    mv += q * p
            target_adj = mv - sum(self.cost.values(), Decimal(0))
            delta = target_adj - L.balance("주식평가조정")
            if delta > 0:
                L.post(d, "평가손익", [("주식평가조정", delta, 0), ("평가이익", 0, delta)], "평가")
            elif delta < 0:
                L.post(d, "평가손익", [("평가손실", -delta, 0), ("주식평가조정", 0, -delta)], "평가")

            # G. 보수·이자 계상 (전일 마감 순자산 기준, 경과 달력일수)
            if i > 0:
                days = Decimal((d - self.cal[i - 1]).days)
                for name, liab in FEE_ACCOUNTS.items():
                    amt = R.floor_won(prev_close_na * self.fee_rate(name, d) * days / R.FEE_DAY_COUNT)
                    L.post(d, f"{name} 계상", [(name, amt, 0), (liab, 0, amt)], "보수")
                    rec.fee_accrued[name] = amt
                cash_prev = self.records[-1].cash
                intr = R.floor_won(max(cash_prev, Decimal(0)) * R.CASH_RATE * days / Decimal(365))
                L.post(d, "이자 계상", [("미수이자", intr, 0), ("이자수익", 0, intr)], "이자")
            if self.is_month_end(self.cal, i):
                ri = L.balance("미수이자")
                L.post(d, "월말 이자 수령", [("현금및예금", ri, 0), ("미수이자", 0, ri)], "이자입금")
                if d.month in R.FEE_PAY_MONTHS:
                    for name, liab in FEE_ACCOUNTS.items():
                        due = L.balance(liab)
                        L.post(d, f"{name} 지급", [(liab, due, 0), ("현금및예금", 0, due)], "보수지급")

            # H. 마감
            if not L.trial_balance_ok():
                raise AssertionError(f"{d} 대차 불일치")
            rec.close_net_assets = L.net_assets()
            rec.close_units = L.balance("원본")
            rec.holdings = dict(self.qty)
            rec.cash = L.balance("현금및예금")
            self.records.append(rec)
            prev_close_na, prev_units = rec.close_net_assets, rec.close_units
        return self.records

    # ── 매매 ───────────────────────────────────────────
    def _rebalance(self, d: date, i: int, flows: bool) -> None:
        L = self.L
        px = {c: self.trade_price(c, d) for c in self.weights}
        live = {c: w for c, w in self.weights.items() if px[c] is not None}
        if not live:
            return
        wsum = sum(live.values())
        mv = sum((self.qty[c] * px[c] for c in live if self.qty[c]), Decimal(0))
        cash_like = (L.balance("현금및예금") + L.balance("미수입금(매도대금)") + L.balance("미수배당금")
                     + L.balance("미수이자") - L.balance("미지급금(매수대금)") - L.balance("미지급환매금")
                     - sum((L.balance(a) for a in FEE_ACCOUNTS.values()), Decimal(0)))
        na = mv + cash_like
        investable = na * (1 - self.cash_buffer)
        first_of_month = i == 0 or self.cal[i - 1].month != d.month
        for c, w in sorted(live.items()):
            target_val = investable * w / wsum
            cur_val = self.qty[c] * px[c]
            if not (flows or first_of_month) and abs(target_val - cur_val) < na * self.drift_band:
                continue
            target_q = int((target_val / px[c]).to_integral_value(rounding="ROUND_DOWN"))
            dq = target_q - self.qty[c]
            if dq == 0:
                continue
            settle = self.day_offset(d, R.EQUITY_SETTLEMENT_LAG + 1) or self.cal[-1]
            gross = abs(dq) * px[c]
            comm = R.floor_won(gross * R.COMMISSION_RATE)
            if dq > 0:
                times = 2 if (d, c) in self.f.duplicate_trade else 1
                for _ in range(times):
                    L.post(d, f"매수 {c} {dq}주", [("주식", gross, 0), ("매매수수료", comm, 0),
                                                  ("미지급금(매수대금)", 0, gross + comm)], "매수")
                self.cost[c] += gross * times
                self.qty[c] += dq * times   # 체결을 두 번 입력하면 장부 수량도 두 번 늘어난다
                self.trades.append(Trade(d, c, "매수", dq, px[c], comm, Decimal(0), settle))
            else:
                q = -dq
                tax = R.floor_won(gross * R.SELL_TAX_RATE)
                avg = self.cost[c] / self.qty[c]
                cost_out = R.floor_won(avg * q) if q < self.qty[c] else self.cost[c]
                pnl = gross - cost_out
                lines = [("미수입금(매도대금)", gross - comm - tax, 0), ("매매수수료", comm, 0),
                         ("증권거래세", tax, 0), ("주식", 0, cost_out)]
                lines.append(("매매이익", 0, pnl) if pnl >= 0 else ("매매손실", -pnl, 0))
                L.post(d, f"매도 {c} {q}주", lines, "매도")
                self.cost[c] -= cost_out
                self.qty[c] -= q
                self.trades.append(Trade(d, c, "매도", q, px[c], comm, tax, settle))
