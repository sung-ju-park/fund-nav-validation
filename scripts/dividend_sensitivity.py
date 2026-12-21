"""배당 날짜 민감도: 날짜를 확인하지 못한 배당이 결과에 얼마나 영향을 주는지 본다.

A. 가상 펀드: 배당표 전체 vs 날짜 확인된 배당만 → 기준가 차이
B. KODEX 은행 재현: 날짜 미확인 배당을 빼면 오차가 어떻게 되는지,
   그리고 배당락일을 하루~이틀 앞뒤로 옮기면 공개 기준가와 어디서 가장 잘 맞는지
   (B는 data/raw/kodex_bank_pdf.json 이 있어야 합니다. docs/etf_replication_guide.md 참고)
"""
from __future__ import annotations

import csv
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from fundnav.fund import FundEngine  # noqa: E402
from fundnav.market import PriceBook, load_dividends  # noqa: E402
from run_real import make_orders, market_cap_weights  # noqa: E402
import etf_replicate as er  # noqa: E402

RAW = ROOT / "data" / "raw"
DIV = ROOT / "data" / "reference" / "dividends.csv"


def part_a() -> list[list]:
    book = PriceBook.from_api_csv(RAW / "stock_prices.csv")
    cal = book.calendar
    w = market_cap_weights(cal[0])
    navs = {}
    for label, inc in (("전체", True), ("날짜 확인분만", False)):
        divs = load_dividends(DIV, include_unverified_dates=inc)
        eng = FundEngine(book, divs, w, make_orders(cal), cal[0], cal[-1])
        navs[label] = {r.day: r.published_nav for r in eng.run()}
    a, b = navs["전체"], navs["날짜 확인분만"]
    diffs = [(d, float((a[d] - b[d]) / b[d] * 10000)) for d in a]
    mx = max(diffs, key=lambda x: abs(x[1]))
    print("A. 가상 펀드: 날짜 미확인 배당 4건을 빼면")
    print(f"   마지막 기준가 {a[cal[-1]]} → {b[cal[-1]]} (차이 {diffs[-1][1]:+.1f}bp), 가장 큰 차이 {mx[0]} {mx[1]:+.1f}bp")
    return [["A 가상펀드", "마지막날 기준가 차이(bp)", round(diffs[-1][1], 2)],
            ["A 가상펀드", "최대 기준가 차이(bp)", round(mx[1], 2)]]


def stats(rows):
    st = sorted(abs(r["err_bp"]) for r in rows if not r["exact_pdf"])
    return st[len(st) // 2], st[int(len(st) * 0.9)], st[-1]


def run(inp, divs):
    with redirect_stdout(io.StringIO()):
        rows, _ = er.replicate(inp, divs, quiet=True)
    return rows


def part_b() -> list[list]:
    inp = RAW / "kodex_bank_pdf.json"
    if not inp.exists():
        print("B. 건너뜀: data/raw/kodex_bank_pdf.json 이 없습니다.")
        return []
    out = []
    all_ev = er.load_dividend_events(True)
    ver_ev = er.load_dividend_events(False)
    for label, ev in (("배당표 전체(8건)", all_ev), ("날짜 확인분만(4건)", ver_ev)):
        m, p90, mx = stats(run(inp, ev))
        print(f"B. KODEX 은행 재현, {label}: 오차 중앙값 {m:.2f}bp, 90% {p90:.2f}bp, 최대 {mx:.2f}bp")
        out.append(["B ETF재현", f"{label} 90% 오차(bp)", round(p90, 2)])

    cal = sorted(r["basDt"] for r in csv.DictReader(open(RAW / "etf_prices.csv", encoding="utf-8-sig")))
    pos = {d: i for i, d in enumerate(cal)}
    names = {r["code"]: r["name"] for r in csv.DictReader(open(DIV, encoding="utf-8-sig"))}
    unverified = [e for e in all_ev if e not in ver_ev]
    # 날짜가 맞으면 배당락일에 오차가 튀지 않고, 틀리면 배당금만큼 튄다.
    # 오차 크기 대신 '하루하루 오차 변화량의 합'으로 본다. 그래야 다른 원인으로 깔린 일정한 차이
    # (예: 11월에 이어진 10/30 미확인 차이 +15bp)에 휘둘리지 않는다.
    print("   날짜 미확인 배당의 배당락일을 옮겨 보면 (배당락일 앞 3일~뒤 5일, 같은 PDF로 추정한 날끼리 하루 오차 변화량 합, bp):")
    for ex, code, dps in unverified:
        i0 = pos[ex]
        window = set(cal[max(0, i0 - 3): i0 + 6])
        res = {}
        for sh in (-2, -1, 0, 1, 2):
            ev = [(cal[i0 + sh], c, d) if (x, c, d) == (ex, code, dps) else (x, c, d) for x, c, d in all_ev]
            rows = [r for r in run(inp, ev) if r["date"] in window]
            res[sh] = sum(abs(r2["err_bp"] - r1["err_bp"]) for r1, r2 in zip(rows, rows[1:])
                          if r1["pdf_used"] == r2["pdf_used"] and not r2["exact_pdf"])
        best = min(res, key=res.get)
        txt = "  ".join(f"{'+' if s > 0 else ''}{s}일:{v:.1f}" for s, v in res.items())
        mark = ("적어 둔 날짜에서 오차 튐이 가장 작음 (공개 기준가와의 부합도이며 공시 확인은 아님)" if best == 0
                else f"{best:+d}일에서 오차 튐이 더 작음 → 날짜 확인 필요")
        print(f"   {names[code]} {ex} ({dps}원)  {txt}  → {mark}")
        out.append(["B 배당락일 이동", f"{names[code]} {ex}", f"오차 튐이 가장 작은 이동 {best:+d}일 ({txt})"])
    return out


if __name__ == "__main__":
    rows = part_a() + part_b()
    (ROOT / "reports").mkdir(exist_ok=True)
    with open(ROOT / "reports" / "dividend_sensitivity.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["구분", "항목", "값"])
        w.writerows(rows)
    print("저장: reports/dividend_sensitivity.csv")
