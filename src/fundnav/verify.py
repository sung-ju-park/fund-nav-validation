"""검증 엔진.

1) 별도 재계산 엔진: 복식부기 원장(분개)을 쓰지 않고, 체결 내역·종가·배당표·주문만으로
   보유수량 x 종가 + 현금 + 미수 - 미지급을 처음부터 다시 계산해 기준가·현금·보유수량을 따로 만든다.
   신탁업자·예탁결제원의 대사 업무를 참고해 설계했지만, 실제 외부 기관의 원장이나 잔고 시스템에
   연결한 것은 아니다. 입력 데이터(종가·배당표·주문·체결 내역)와 결제·보수 규칙은 원장과 같다.
2) 공고 전 점검 규칙(R1~R9): 기준가 점검 항목을 코드로 옮긴 것.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from . import rules as R
from .fund import FundEngine, Order, Trade
from .market import Dividend, PriceBook


# ── 1. 별도 재계산 (장부 없이, 같은 입력으로) ─────────────────
@dataclass
class RecalcDay:
    day: date
    nav: Decimal
    net_assets: Decimal
    units: Decimal
    fee_accrued: dict
    cash: Decimal = Decimal(0)
    qty: dict = field(default_factory=dict)


def recalc_without_ledger(book: PriceBook, dividends: list[Dividend], trades: list[Trade], orders: list[Order],
                          cal: list[date]) -> list[RecalcDay]:
    idx = {d: i for i, d in enumerate(cal)}

    def nth(d: date, n: int) -> date | None:
        j = idx[d] + n - 1
        return cal[j] if j < len(cal) else None

    qty: dict[str, int] = {}
    cash = Decimal(0)
    units = Decimal(0)
    pending_buy: list[tuple[date, Decimal]] = []      # (결제일, 금액)
    pending_sell: list[tuple[date, Decimal]] = []
    pending_red: list[tuple[date, Decimal]] = []
    pending_div: list[tuple[date, Decimal]] = []
    accrued_int = Decimal(0)
    accrued_fee = {k: Decimal(0) for k in R.FEE_RATES}
    nav_by_day: dict[date, Decimal] = {}
    out: list[RecalcDay] = []
    trades_by_day: dict[date, list[Trade]] = {}
    for t in trades:
        trades_by_day.setdefault(t.day, []).append(t)
    orders_by_navday: dict[date, list[Order]] = {}
    for o in orders:
        n = (R.SUB_NAV_DAY if o.kind == "설정" else R.RED_NAV_DAY)[o.before_cutoff]
        nd = nth(o.request_date, n)
        if nd:
            orders_by_navday.setdefault(nd, []).append(o)

    prev_na = Decimal(0)
    prev_units = Decimal(0)
    prev_cash = Decimal(0)
    for i, d in enumerate(cal):
        nav = R.INITIAL_NAV if (i == 0 or prev_units == 0) else R.round_nav(prev_na / prev_units * R.NAV_UNIT)
        nav_by_day[d] = nav
        # 결제·지급
        for lst in (pending_buy, pending_red):
            for item in [x for x in lst if x[0] == d]:
                cash -= item[1]
                lst.remove(item)
        for lst in (pending_sell, pending_div):
            for item in [x for x in lst if x[0] == d]:
                cash += item[1]
                lst.remove(item)
        # 설정·환매
        for o in orders_by_navday.get(d, []):
            if o.kind == "설정":
                u = (o.amount * R.NAV_UNIT / nav).quantize(Decimal(1), rounding="ROUND_DOWN")
                units += u
                cash += o.amount
            else:
                units -= o.units
                pending_red.append((nth(o.request_date, R.RED_PAY_DAY[o.before_cutoff]) or cal[-1],
                                    R.floor_won(o.units * nav / R.NAV_UNIT)))
        # 배당락
        for dv in dividends:
            if dv.ex_date == d and qty.get(dv.code, 0) > 0:
                pending_div.append((dv.pay_date, R.floor_won(qty[dv.code] * dv.dps)))
        # 체결
        for t in trades_by_day.get(d, []):
            g = t.qty * t.price
            if t.side == "매수":
                qty[t.code] = qty.get(t.code, 0) + t.qty
                pending_buy.append((t.settle_date, g + t.commission))
            else:
                qty[t.code] -= t.qty
                pending_sell.append((t.settle_date, g - t.commission - t.tax))
        # 보수·이자
        fee_today = {}
        if i > 0:
            days = Decimal((d - cal[i - 1]).days)
            for k, r in R.FEE_RATES.items():
                a = R.floor_won(prev_na * r * days / R.FEE_DAY_COUNT)
                accrued_fee[k] += a
                fee_today[k] = a
            accrued_int += R.floor_won(max(prev_cash, Decimal(0)) * R.CASH_RATE * days / Decimal(365))
        if FundEngine.is_month_end(cal, i):
            cash += accrued_int
            accrued_int = Decimal(0)
            if d.month in R.FEE_PAY_MONTHS:
                cash -= sum(accrued_fee.values(), Decimal(0))
                accrued_fee = {k: Decimal(0) for k in R.FEE_RATES}
        mv = sum((q * book.prices[c][d] for c, q in qty.items() if q), Decimal(0))
        na = (mv + cash + accrued_int + sum(x[1] for x in pending_sell) + sum(x[1] for x in pending_div)
              - sum(x[1] for x in pending_buy) - sum(x[1] for x in pending_red) - sum(accrued_fee.values(), Decimal(0)))
        out.append(RecalcDay(d, nav, na, units, fee_today, cash, {c: q for c, q in qty.items() if q}))
        prev_na, prev_units, prev_cash = na, units, cash
    return out


# ── 2. 공고 전 점검 규칙 ────────────────────────────────
@dataclass
class Finding:
    day: date
    rule: str
    severity: str      # "정보" / "경고" / "시정요구"
    detail: str


def run_checks(eng: FundEngine, recalc: list[RecalcDay], dividends: list[Dividend],
               explain_tol_bp: Decimal = Decimal(20)) -> list[Finding]:
    F: list[Finding] = []
    recs = eng.records
    tdays = {t.day: t for t in recalc}
    limit = R.CORRECTION_LIMIT[eng.fund_type]
    led = eng.L

    # R1 대차·순자산 일치 (원장 전체)
    if not led.trial_balance_ok() or led.net_assets() != led.equity_side():
        F.append(Finding(recs[-1].day, "R1 대차일치", "시정요구", "차변 합계와 대변 합계 또는 순자산과 자본측 합계가 다름"))

    for i, r in enumerate(recs):
        t = tdays[r.day]
        # R2 기준가 대사: 공고 기준가 vs 재계산 기준가 (한도는 신탁업자 확인 기준 0.3%)
        gap = abs(r.published_nav - t.nav) / t.nav
        if gap > R.TRUSTEE_TOLERANCE:
            F.append(Finding(r.day, "R2 기준가 대사", "시정요구",
                             f"공고 {r.published_nav} vs 재계산 {t.nav} (편차 {gap*10000:.1f}bp > 30bp)"))
        elif gap > limit:
            F.append(Finding(r.day, "R2 기준가 대사", "경고",
                             f"공고 {r.published_nav} vs 재계산 {t.nav} (편차 {gap*10000:.1f}bp, 재공고 판단 기준 {limit*10000:.0f}bp 초과)"))
        elif gap > 0:
            F.append(Finding(r.day, "R2 기준가 대사", "정보",
                             f"공고 {r.published_nav} vs 재계산 {t.nav} (편차 {gap*10000:.2f}bp)"))
        if i == 0:
            continue
        p = recs[i - 1]
        # R3 수익률 설명력: 기준가 변동률 vs 보유종목 시장수익률 가중평균
        if p.close_net_assets > 0 and r.published_nav and i >= 2:
            prev_pub = recs[i - 1].published_nav
            fund_ret = (r.published_nav - prev_pub) / prev_pub
            pp = recs[i - 2]
            exp = Decimal(0)
            if pp.close_net_assets > 0:
                for c, q in pp.holdings.items():
                    if q:
                        w = q * eng.book.prices[c][pp.day] / pp.close_net_assets
                        dps = sum((dv.dps for dv in dividends if dv.code == c and dv.ex_date == p.day), Decimal(0))
                        exp += w * ((eng.book.prices[c][p.day] + dps) / eng.book.prices[c][pp.day] - 1)
            # 설정·환매 희석: 당일 들어온 돈은 전일 기준가로 좌수를 받지만 당일 시장 변동에는 노출되지 않는다
            if pp.close_units > 0:
                na_exp = pp.close_net_assets * (1 + exp) + p.sub_amount - p.red_amount
                u_exp = pp.close_units + p.sub_units - p.red_units
                exp = na_exp / u_exp / (pp.close_net_assets / pp.close_units) - 1
            diff_bp = (fund_ret - exp) * 10000
            if abs(diff_bp) > explain_tol_bp:
                F.append(Finding(r.day, "R3 수익률 설명력", "경고",
                                 f"기준가 변동 {fund_ret*100:.3f}% vs 보유종목 기대 {exp*100:.3f}% (차이 {diff_bp:.1f}bp)"))
        # R4 가격 이상: 평가에 쓴 가격이 전일 대비 ±30%(가격제한폭)를 넘거나, 거래소 종가와 다름
        for c, pused in r.prices_used.items():
            pprev = p.prices_used.get(c)
            if pused is None or pprev is None:
                continue
            ret = pused / pprev - 1
            if abs(ret) > Decimal("0.30"):
                F.append(Finding(r.day, "R4 가격 이상", "시정요구", f"{c} 평가가격 변동 {ret*100:.1f}% (가격제한폭 ±30% 초과)"))
            true_p = eng.book.prices[c].get(r.day)
            if true_p is not None and pused != true_p:
                F.append(Finding(r.day, "R4 가격 이상", "시정요구", f"{c} 평가가격 {pused} ≠ 거래소 종가 {true_p}"))
        # R5 보수 재계산: 전일 순자산(장부) x 약정 보수율 x 경과일수 / 365 와 계상액 비교
        if r.fee_accrued:
            days = Decimal((r.day - p.day).days)
            for k, a in r.fee_accrued.items():
                exp_a = R.floor_won(p.close_net_assets * R.FEE_RATES[k] * days / R.FEE_DAY_COUNT)
                if a != exp_a:
                    F.append(Finding(r.day, "R5 보수 재계산", "경고", f"{k} 계상 {a} vs 약정 보수율로 계산 {exp_a}"))
        # R9 보유수량 대사: 원장 보유수량 vs 재계산 엔진이 체결 확인서로 쌓은 보유수량
        #    (예탁결제원 잔고 대사를 흉내 낸 것으로, 실제 예탁원 데이터가 아님)
        book_q = {c: q for c, q in r.holdings.items() if q}
        if book_q != t.qty:
            diff = {c: book_q.get(c, 0) - t.qty.get(c, 0) for c in set(book_q) | set(t.qty) if book_q.get(c, 0) != t.qty.get(c, 0)}
            F.append(Finding(r.day, "R9 보유수량 대사", "시정요구", f"원장-재계산 보유수량 차이(주) {diff}"))
        # R8 현금 대사: 원장 현금 vs 재계산 엔진이 체결·주문·배당으로 따로 계산한 현금
        #    (수탁은행 잔고 대사를 흉내 낸 것으로, 실제 은행 잔고가 아님)
        if r.cash != t.cash:
            F.append(Finding(r.day, "R8 현금 대사", "시정요구", f"원장 현금 {r.cash} vs 재계산 현금 {t.cash}"))
    # R6 좌수 대사: 판매사 기록(설정·환매 좌수 누계)과 원장 원본
    sub = sum((x["units"] for x in eng.order_log if x["kind"] == "설정"), Decimal(0))
    red = sum((x["units"] for x in eng.order_log if x["kind"] == "환매"), Decimal(0))
    if sub - red != led.balance("원본"):
        F.append(Finding(recs[-1].day, "R6 좌수 대사", "시정요구", f"판매사 좌수 {sub-red} vs 원장 원본 {led.balance('원본')}"))
    for x in eng.order_log:
        if x["kind"] == "설정":
            exp_u = (x["amount"] * R.NAV_UNIT / x["nav"]).quantize(Decimal(1), rounding="ROUND_DOWN")
            if exp_u != x["units"]:
                F.append(Finding(x["nav_day"], "R6 좌수 대사", "시정요구", f"{x['oid']} 좌수 {x['units']} vs 기준가로 계산 {exp_u}"))
        else:
            exp_a = R.floor_won(x["units"] * x["nav"] / R.NAV_UNIT)
            if exp_a != x["amount"]:
                F.append(Finding(x["nav_day"], "R6 좌수 대사", "시정요구", f"{x['oid']} 환매대금 {x['amount']} vs 기준가로 계산 {exp_a}"))
    # R7 배당 권리: 배당락일 전일 보유 종목인데 미수배당 분개가 없음
    posted = {(e.day, e.memo.split()[-1]) for e in led.entries if e.tag == "배당락"}
    for dv in dividends:
        if dv.ex_date in eng.idx and eng.idx[dv.ex_date] > 0:
            held = eng.records[eng.idx[dv.ex_date] - 1].holdings.get(dv.code, 0)
            if held and (dv.ex_date, dv.name) not in posted:
                F.append(Finding(dv.ex_date, "R7 배당 권리", "시정요구", f"{dv.name} {held}주 보유, 미수배당 {dv.dps}원/주 누락"))
    return F
