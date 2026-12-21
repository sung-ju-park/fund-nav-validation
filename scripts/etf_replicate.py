"""KODEX 은행 NAV 재현: 운용사 구성종목(PDF, 1CU) x 거래소 종가 + 현금 / CU 좌수.

PDF 기준일 D의 수량은 D-1 장 마감 보유분이다(평가금액이 D-1 종가로 계산돼 있음).
PDF가 없는 날은 직전 PDF의 수량과 현금을 그대로 쓴다. 남는 오차는 그 사이 현금 변화
(배당 입금, 분배금, 보수 차감)와 구성 변경에서 온다.

입력 파일 형식과 준비 방법: docs/etf_replication_guide.md
  python scripts/etf_replicate.py                                   # data/raw/kodex_bank_pdf.json
  python scripts/etf_replicate.py --input data/example/kodex_bank_pdf.example.json
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from decimal import ROUND_HALF_UP, Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
sys.path.insert(0, str(ROOT / "src"))
from fundnav.market import is_date_verified  # noqa: E402
CENT = D("0.01")


def nav_round(x: D) -> D:
    """기준가 반올림: 원 미만 셋째 자리에서 반올림(ROUND_HALF_UP). src/fundnav/rules.py와 같은 방식."""
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_prices(s: str, year_prefix: str = "") -> dict[str, D]:
    """'YYYYMMDD:가격,...' (또는 예전 형식 'MMDD:가격,...' + 연도) → {날짜: 가격}."""
    return {year_prefix + k: D(v) for k, v in (x.split(":") for x in s.split(",") if x)}


def load_dividend_events(include_unverified_dates: bool = True) -> list[tuple[str, str, D]]:
    """배당표 → [(배당락일 YYYYMMDD, 종목, 주당배당금)]."""
    out = []
    for r in csv.DictReader(open(ROOT / "data" / "reference" / "dividends.csv", encoding="utf-8-sig")):
        if not r.get("ex_date"):
            continue
        if not include_unverified_dates and not is_date_verified(r):
            continue
        out.append((r["ex_date"].replace("-", ""), r["code"], D(r["dps"])))
    return out


def distribution_drop_days(basis_dates: list[str], cal: list[str]) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """분배금이 기준가에서 빠지는 날 = 기준일 2영업일 전 종가 (분배락일에 거래할 가격이 그 전날 종가 NAV).

    돌려주는 값: ({기준일: 빠지는 날}, [(반영 못 한 기준일, 이유)])
    - 기준일이 시세 달력에 없으면 반영하지 않는다.
    - 기준일이 달력 첫째·둘째 날이면 빠지는 날이 달력 앞이라 정할 수 없어 반영하지 않는다
      (음수 인덱스로 달력 끝 날짜를 잘못 집지 않게).
    """
    pos = {d: i for i, d in enumerate(cal)}
    out, skipped = {}, []
    for b in basis_dates:
        if b not in pos:
            skipped.append((b, "시세 달력에 없어"))
        elif pos[b] < 2:
            skipped.append((b, "시세 달력 시작 직후라 빠지는 날을 정할 수 없어"))
        else:
            out[b] = cal[pos[b] - 2]
    return out, skipped


def replicate(inp: Path, divs: list[tuple[str, str, D]] | None = None, quiet: bool = False):
    """구성종목 JSON으로 날짜별 재현 기준가를 계산해 (rows, dist)를 돌려준다."""
    if not inp.exists():
        sys.exit(f"입력 파일이 없습니다: {inp}\n"
                 "구성종목(PDF) 자료를 준비하는 방법은 docs/etf_replication_guide.md 를 보세요.\n"
                 "형식만 확인하려면: python scripts/etf_replicate.py --input data/example/kodex_bank_pdf.example.json")
    for need in ("stock_prices.csv", "etf_prices.csv"):
        if not (RAW / need).exists():
            sys.exit(f"{RAW / need} 가 없습니다. 먼저 python scripts/collect_data.py 를 실행하세요.")

    j = json.load(open(inp, encoding="utf-8"))
    for key in ("cu_units", "pdf"):
        if key not in j:
            sys.exit(f"입력 파일에 '{key}' 항목이 없습니다. docs/etf_replication_guide.md 의 형식을 확인하세요.")
    CU = D(j["cu_units"])
    px: dict[str, dict[str, D]] = {}
    for r in csv.DictReader(open(RAW / "stock_prices.csv", encoding="utf-8-sig")):
        px.setdefault(r["srtnCd"], {})[r["basDt"]] = D(r["clpr"])
    # 시세 수집 대상 밖의 종목(예: 9월에 빠진 제주은행) 종가
    for code, s in j.get("extra_prices", {}).items():
        px[code] = parse_prices(s)
    if "jeju" in j:  # 예전 형식 호환
        px["006220"] = parse_prices(j["jeju"], "2026")
    etf = {r["basDt"]: r for r in csv.DictReader(open(RAW / "etf_prices.csv", encoding="utf-8-sig"))}
    cal = sorted(etf)
    dist = {b: D(a) for b, _, a in j.get("distributions", [])}
    if divs is None:
        divs = load_dividend_events()

    dist_off, skipped_dist = distribution_drop_days(list(dist), cal)
    if not quiet:
        for b, why in skipped_dist:
            print(f"  참고: 분배금 기준일 {b}가 {why} 반영하지 않았습니다.")

    # PDF 기준일 D → 보유 기준일 = D의 전 영업일
    snap = {}
    skipped = []
    for d, s in j["pdf"].items():
        prev = [x for x in cal if x < d]
        if not prev or prev[-1] < cal[0]:
            skipped.append(d)
            continue
        hold, cash = {}, D(0)
        for it in s.split(","):
            try:
                c, q, a = it.split(":")
            except ValueError:
                sys.exit(f"PDF {d}의 '{it}' 형식이 틀립니다. '종목코드:수량:평가금액' 이어야 합니다.")
            if c.startswith("KRD"):          # 원화예금 등 현금 행: 평가금액을 그대로 현금으로
                cash += D(a)
            else:
                hold[c] = D(q)
        snap[prev[-1]] = (hold, cash, d)
    if skipped and not quiet:
        print(f"  참고: 시세 달력보다 앞서 재현할 수 없는 PDF 날짜 {skipped}는 건너뛰었습니다.")
    if not snap:
        sys.exit(f"재현할 수 있는 구성종목 날짜가 없습니다. PDF 날짜({min(j['pdf'], default='-')}~{max(j['pdf'], default='-')})가 "
                 f"시세 기간({cal[0]}~{cal[-1]}) 안에 있는지 확인하세요.")

    rows = []
    for t in cal:
        keys = [k for k in snap if k <= t]
        if not keys:
            continue
        k = max(keys)
        hold, cash, pdf_d = snap[k]
        missing = [c for c in hold if t not in px.get(c, {})]
        if missing:
            sys.exit(f"{t} 종가가 없는 종목: {missing}. extra_prices에 넣어 주세요.")
        stock = sum(q * px[c][t] for c, q in hold.items())
        # 직전 PDF 이후 배당락이 지난 종목: 미수배당금(전일 보유수량 x 주당배당금)을 더한다
        accrued = sum((hold.get(c, D(0)) * dps for ex, c, dps in divs if k < ex <= t), D(0))
        hat_raw = (stock + cash) / CU
        paid_out = sum((dist[b] for b, off in dist_off.items() if k < off <= t), D(0))
        hat = (stock + cash + accrued) / CU - paid_out
        pub = D(etf[t]["nav"])
        rows.append({"date": t, "pdf_used": pdf_d, "exact_pdf": k == t, "nav_pub": pub,
                     "nav_hat_no_div": nav_round(hat_raw), "nav_hat": nav_round(hat),
                     "err_no_div_bp": float((hat_raw / pub - 1) * 10000),
                     "err_bp": float((hat / pub - 1) * 10000), "dist_basis_day": t in dist})
    if not rows:
        sys.exit("재현 결과가 비었습니다. 입력 날짜와 시세 기간을 확인하세요.")
    return rows, dist


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", default=str(RAW / "kodex_bank_pdf.json"), help="구성종목·분배금 JSON")
    ap.add_argument("--out", default=None, help="결과 CSV (기본: reports/etf_replication.csv, 예시 입력이면 *_example.csv)")
    args = ap.parse_args()

    inp = Path(args.input)
    rows, dist = replicate(inp)

    out = Path(args.out) if args.out else ROOT / "reports" / (
        "etf_replication_example.csv" if "example" in inp.name else "etf_replication.csv")
    out.parent.mkdir(exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        for r in rows:
            w.writerow({**r, "err_bp": round(r["err_bp"], 2), "err_no_div_bp": round(r["err_no_div_bp"], 2)})

    ex = [r for r in rows if r["exact_pdf"]]
    st = [r for r in rows if not r["exact_pdf"]]
    print(f"입력: {inp.name} | 결과: {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    print(f"PDF 당일 재현 {len(ex)}일: 1전 일치 {sum(1 for r in ex if r['nav_hat'] == r['nav_pub'])}일")
    if st:
        a = sorted(abs(r["err_bp"]) for r in st)
        b = sorted(abs(r["err_no_div_bp"]) for r in st)
        q = lambda xs, p: xs[min(int(len(xs) * p), len(xs) - 1)]
        print(f"[배당 반영 전] 직전 PDF로 추정 {len(st)}일: 오차 중앙값 {q(b, .5):.2f}bp, 90% {q(b, .9):.2f}bp, 최대 {b[-1]:.2f}bp")
        print(f"[배당·분배금 반영 후] 직전 PDF로 추정 {len(st)}일: 오차 중앙값 {q(a, .5):.2f}bp, 90% {q(a, .9):.2f}bp, 최대 {a[-1]:.2f}bp")
        for r in sorted(st, key=lambda r: -abs(r["err_bp"]))[:5]:
            print("  ", r["date"], "PDF", r["pdf_used"], f"{r['err_bp']:+.2f}bp", "분배기준일" if r["dist_basis_day"] else "")
    for r in rows:
        if r["dist_basis_day"]:
            print(" 분배 기준일", r["date"], f"{r['err_bp']:+.2f}bp", "분배금", dist[r["date"]], "원 =",
                  f"{dist[r['date']] / r['nav_pub'] * 10000:.1f}bp")


if __name__ == "__main__":
    main()
