"""복식부기 원장. 모든 금액은 Decimal(원)로 다룬다.

계정은 '자산/부채/자본/수익/비용' 다섯 가지로 나누고, 모든 분개는 차변 합계 = 대변 합계를 지켜야 한다.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

ASSET, LIAB, EQUITY, INCOME, EXPENSE = "자산", "부채", "자본", "수익", "비용"

ACCOUNTS = {
    # 자산
    "현금및예금": ASSET,
    "주식": ASSET,              # 취득원가
    "주식평가조정": ASSET,       # 시가 - 취득원가 (음수 가능)
    "미수배당금": ASSET,
    "미수이자": ASSET,
    "미수입금(매도대금)": ASSET,
    # 부채
    "미지급금(매수대금)": LIAB,
    "미지급환매금": LIAB,
    "미지급운용보수": LIAB,
    "미지급판매보수": LIAB,
    "미지급수탁보수": LIAB,
    "미지급사무관리보수": LIAB,
    # 자본
    "원본": EQUITY,              # 1좌 = 1원
    "수익조정금": EQUITY,         # 설정·환매 시 (기준가 - 1,000원) 부분
    # 수익
    "배당수익": INCOME,
    "이자수익": INCOME,
    "매매이익": INCOME,
    "평가이익": INCOME,
    # 비용
    "매매손실": EXPENSE,
    "평가손실": EXPENSE,
    "매매수수료": EXPENSE,
    "증권거래세": EXPENSE,
    "운용보수": EXPENSE,
    "판매보수": EXPENSE,
    "수탁보수": EXPENSE,
    "사무관리보수": EXPENSE,
}


@dataclass
class Entry:
    day: date
    memo: str
    lines: list[tuple[str, Decimal, Decimal]]  # (계정, 차변, 대변)
    tag: str = ""

    def check(self) -> None:
        dr = sum(l[1] for l in self.lines)
        cr = sum(l[2] for l in self.lines)
        if dr != cr:
            raise ValueError(f"대차 불일치 {self.day} {self.memo}: 차변 {dr} / 대변 {cr}")
        for acct, _, _ in self.lines:
            if acct not in ACCOUNTS:
                raise KeyError(f"없는 계정: {acct}")


@dataclass
class Ledger:
    entries: list[Entry] = field(default_factory=list)
    _bal: dict = field(default_factory=lambda: defaultdict(Decimal))  # 차변 기준 잔액

    def post(self, day: date, memo: str, lines: list[tuple[str, Decimal, Decimal]], tag: str = "") -> Entry:
        lines = [(a, Decimal(d), Decimal(c)) for a, d, c in lines if Decimal(d) != 0 or Decimal(c) != 0]
        e = Entry(day, memo, lines, tag)
        e.check()
        self.entries.append(e)
        for acct, d, c in lines:
            self._bal[acct] += d - c
        return e

    def dr(self, acct: str, amt: Decimal) -> tuple[str, Decimal, Decimal]:
        return (acct, amt, Decimal(0)) if amt >= 0 else (acct, Decimal(0), -amt)

    # 잔액: 자산·비용은 차변 잔액, 부채·자본·수익은 대변 잔액을 양수로 돌려준다
    def balance(self, acct: str) -> Decimal:
        b = self._bal.get(acct, Decimal(0))
        return b if ACCOUNTS[acct] in (ASSET, EXPENSE) else -b

    def total(self, kind: str) -> Decimal:
        return sum((self.balance(a) for a, k in ACCOUNTS.items() if k == kind), Decimal(0))

    def net_assets(self) -> Decimal:
        return self.total(ASSET) - self.total(LIAB)

    def trial_balance_ok(self) -> bool:
        return sum(self._bal.values(), Decimal(0)) == 0

    def equity_side(self) -> Decimal:
        """자본 + 수익 - 비용 (= 순자산이어야 함)."""
        return self.total(EQUITY) + self.total(INCOME) - self.total(EXPENSE)
