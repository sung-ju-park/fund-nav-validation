"""시장 데이터(종가, 배당) 불러오기."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path


def to_date(s: str) -> date:
    s = s.strip().replace("-", "").replace("/", "")
    return datetime.strptime(s, "%Y%m%d").date()


@dataclass
class PriceBook:
    """종목코드별 일별 종가. prices[code][date] = Decimal."""
    prices: dict[str, dict[date, Decimal]]
    names: dict[str, str]

    @property
    def calendar(self) -> list[date]:
        days = set()
        for series in self.prices.values():
            days |= set(series)
        return sorted(days)

    def close(self, code: str, d: date) -> Decimal:
        return self.prices[code][d]

    @classmethod
    def from_api_csv(cls, path: Path, codes: list[str] | None = None) -> "PriceBook":
        prices: dict[str, dict[date, Decimal]] = {}
        names: dict[str, str] = {}
        with open(path, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                code = r["srtnCd"].strip()
                if codes and code not in codes:
                    continue
                prices.setdefault(code, {})[to_date(r["basDt"])] = Decimal(r["clpr"].replace(",", ""))
                names[code] = r.get("itmsNm", code)
        return cls(prices, names)


@dataclass(frozen=True)
class Dividend:
    code: str
    name: str
    ex_date: date        # 배당락일: 전 영업일 종가 보유분부터 권리
    pay_date: date
    dps: Decimal         # 주당 배당금(원)
    source: str
    date_verified: bool = False  # 배당락일·기준일을 출처로 확인했는지 (dividends.csv의 date_verified 열)


def is_date_verified(row: dict) -> bool:
    """date_verified 열이 정확히 true일 때만 확인된 것으로 본다. 비어 있거나 다른 값이면 미확인."""
    return (row.get("date_verified") or "").strip().lower() == "true"


def load_dividends(path: Path, include_unverified_dates: bool = True) -> list[Dividend]:
    """배당표 읽기. include_unverified_dates=False면 날짜를 확인하지 못한 배당은 뺀다."""
    out = []
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if not r.get("code") or r["code"].startswith("#") or not r.get("ex_date"):
                continue
            # 지급일을 확인하지 못한 건은 기간 안에 입금되지 않은 것으로 둔다(미수배당금으로 남음)
            pay = to_date(r["pay_date"]) if r.get("pay_date") else date.max
            date_ok = is_date_verified(r)
            if not date_ok and not include_unverified_dates:
                continue
            out.append(Dividend(r["code"], r["name"], to_date(r["ex_date"]), pay,
                                Decimal(r["dps"]), r.get("source_url") or r.get("source", ""), date_ok))
    return out
