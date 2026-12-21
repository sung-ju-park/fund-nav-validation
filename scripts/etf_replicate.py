"""KODEX 은행 NAV 재현: 운용사 구성종목(PDF, 1CU) x 거래소 종가 + 현금 / CU 좌수.

PDF 기준일 D의 수량은 D-1 장 마감 보유분이다(평가금액이 D-1 종가로 계산돼 있음).
PDF가 없는 날은 직전 PDF의 수량과 현금을 그대로 쓴다. 남는 오차는 그 사이 현금 변화
(배당 입금, 분배금, 보수 차감)와 구성 변경에서 온다.
"""
from __future__ import annotations

import csv
import json
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"

j = json.load(open(RAW / "kodex_bank_pdf.json", encoding="utf-8"))
CU = D(j["cu_units"])
px: dict[str, dict[str, D]] = {}
for r in csv.DictReader(open(RAW / "stock_prices.csv", encoding="utf-8-sig")):
    px.setdefault(r["srtnCd"], {})[r["basDt"]] = D(r["clpr"])
px["006220"] = {"2026" + k: D(v) for k, v in (x.split(":") for x in j["jeju"].split(","))}
etf = {r["basDt"]: r for r in csv.DictReader(open(RAW / "etf_prices.csv", encoding="utf-8-sig"))}
cal = sorted(etf)
dist = {b: D(a) for b, _, a in j["distributions"]}
divs = []  # (배당락일 YYYYMMDD, 종목, 주당배당금)
for r in csv.DictReader(open(ROOT / "data" / "reference" / "dividends.csv", encoding="utf-8-sig")):
    if r.get("ex_date"):
        divs.append((r["ex_date"].replace("-", ""), r["code"], D(r["dps"])))

# PDF 기준일 D → 보유 기준일 = D의 전 영업일
snap = {}
for d, s in j["pdf"].items():
    prev = [x for x in cal if x < d]
    if not prev:
        continue
    hold, cash = {}, D(0)
    for it in s.split(","):
        c, q, a = it.split(":")
        if c.startswith("KRD"):
            cash += D(a)
        else:
            hold[c] = D(q)
    snap[prev[-1]] = (hold, cash, d)

rows = []
for t in cal:
    keys = [k for k in snap if k <= t]
    if not keys:
        continue
    k = max(keys)
    hold, cash, pdf_d = snap[k]
    stock = sum(q * px[c][t] for c, q in hold.items())
    # 직전 PDF 이후 배당락이 지난 종목: 미수배당금(전일 보유수량 x 주당배당금)을 더한다
    accrued = sum((hold.get(c, D(0)) * dps for ex, c, dps in divs if k < ex <= t), D(0))
    hat_raw = (stock + cash) / CU
    # 분배금: 분배락일(기준일 전 영업일)에 거래할 NAV, 즉 기준일 2영업일 전 종가 NAV부터 빠진다
    paid_out = sum((a for b, a in dist.items() if b in cal and k < cal[cal.index(b) - 2] <= t), D(0))
    hat = (stock + cash + accrued) / CU - paid_out
    pub = D(etf[t]["nav"])
    rows.append({"date": t, "pdf_used": pdf_d, "exact_pdf": k == t, "nav_pub": pub, "nav_hat_no_div": round(hat_raw, 2), "nav_hat": round(hat, 2),
                 "err_no_div_bp": float((hat_raw / pub - 1) * 10000),
                 "err_bp": float((hat / pub - 1) * 10000), "dist_basis_day": t in dist})

out = ROOT / "reports"
out.mkdir(exist_ok=True)
with open(out / "etf_replication.csv", "w", newline="", encoding="utf-8-sig") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0]))
    w.writeheader()
    for r in rows:
        w.writerow({**r, "err_bp": round(r["err_bp"], 2), "err_no_div_bp": round(r["err_no_div_bp"], 2)})

ex = [r for r in rows if r["exact_pdf"]]
st = [r for r in rows if not r["exact_pdf"]]
abs_ = lambda xs: sorted(abs(r["err_bp"]) for r in xs)
a = abs_(st)
b = sorted(abs(r["err_no_div_bp"]) for r in st)
print(f"[배당 반영 전] 오차 중앙값 {b[len(b)//2]:.2f}bp, 90% {b[int(len(b)*.9)]:.2f}bp, 최대 {b[-1]:.2f}bp")
print(f"PDF 당일 재현 {len(ex)}일: 1전 일치 {sum(1 for r in ex if r['nav_hat'] == r['nav_pub'])}일")
print(f"[배당·분배금 반영 후] 직전 PDF로 추정 {len(st)}일: 오차 중앙값 {a[len(a)//2]:.2f}bp, 90% {a[int(len(a)*.9)]:.2f}bp, 최대 {a[-1]:.2f}bp")
big = sorted(st, key=lambda r: -abs(r["err_bp"]))[:8]
for r in big:
    print("  ", r["date"], "PDF", r["pdf_used"], f"{r['err_bp']:+.2f}bp", "분배기준일" if r["dist_basis_day"] else "")
for r in rows:
    if r["dist_basis_day"]:
        print(" 분배 기준일", r["date"], f"{r['err_bp']:+.2f}bp", "분배금", dist[r["date"]], "원 =", f"{dist[r['date']] / r['nav_pub'] * 10000:.1f}bp")
