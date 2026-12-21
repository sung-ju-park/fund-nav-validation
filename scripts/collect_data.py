"""공공데이터포털(금융위원회) API로 주식 종가와 ETF 시세(NAV 포함)를 받아 CSV로 저장합니다.

사용법
  1) 프로젝트 폴더에 .env 파일을 만들고 한 줄을 넣습니다.
       DATA_GO_KR_KEY=공공데이터포털_일반_인증키(Decoding)
  2) python scripts/collect_data.py

- 외부 라이브러리 없이 파이썬 표준 라이브러리만 씁니다.
- 받은 원본은 data/raw/ 에 저장되며, 저장소를 가볍게 하고 누구나 최신 자료로 다시 받을 수 있도록 Git에는 올리지 않습니다(.gitignore).
- 요청 사이에 쉬는 시간을 두어 서버에 부담을 주지 않습니다.
"""
import csv
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

BEGIN = "20260601"
END_EXCLUSIVE = "20261220"  # API의 endBasDt는 '이 날짜보다 작은' 데이터를 줍니다

# KODEX 은행 ETF와 2026-12-18 구성종목(PDF 기준)
ETF_ISIN = {"091170": "KR7091170001"}
STOCK_ISIN = {
    "086790": "KR7086790003",  # 하나금융지주
    "316140": "KR7316140003",  # 우리금융지주
    "105560": "KR7105560007",  # KB금융
    "055550": "KR7055550008",  # 신한지주
    "323410": "KR7323410001",  # 카카오뱅크
    "024110": "KR7024110009",  # 기업은행
    "175330": "KR7175330000",  # JB금융지주
    "138930": "KR7138930003",  # BNK금융지주
    "139130": "KR7139130009",  # iM금융지주
    "279570": "KR7279570006",  # 케이뱅크
}

ENDPOINTS = {
    "stock": [
        # 2026-12 기준 V3만 동작(구버전·V2는 '등록되지 않은 서비스키' 오류)
        "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V3/getStockPriceInfo_V3",
    ],
    "etf": [
        "https://apis.data.go.kr/1160100/GetSecuritiesProductInfoService_V3/getETFPriceInfo_V3",
    ],
}


def load_key() -> str:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DATA_GO_KR_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    key = os.environ.get("DATA_GO_KR_KEY", "")
    if not key:
        sys.exit("인증키가 없습니다. 프로젝트 폴더의 .env 에 DATA_GO_KR_KEY=... 를 넣어 주세요.")
    return key


def call(url: str, params: dict) -> dict:
    q = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    with urllib.request.urlopen(f"{url}?{q}", timeout=30) as r:
        body = r.read().decode("utf-8")
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise RuntimeError(f"JSON이 아닌 응답: {body[:200]}")


def fetch_all(kind: str, isin: str, key: str) -> list[dict]:
    last_err = None
    for url in ENDPOINTS[kind]:
        rows, page = [], 1
        try:
            while True:
                data = call(url, {
                    "serviceKey": key, "resultType": "json", "numOfRows": 500, "pageNo": page,
                    "isinCd": isin, "beginBasDt": BEGIN, "endBasDt": END_EXCLUSIVE,
                })
                body = data["response"]["body"]
                items = body.get("items", {}) or {}
                item = items.get("item", []) if isinstance(items, dict) else []
                if isinstance(item, dict):
                    item = [item]
                rows.extend(item)
                if page * 500 >= int(body.get("totalCount", 0)):
                    break
                page += 1
                time.sleep(0.5)
            return rows
        except Exception as e:  # 다음 주소로 재시도
            last_err = e
            time.sleep(1)
    raise RuntimeError(f"{kind} {isin} 수집 실패: {last_err}")


def save(path: Path, rows: list[dict]) -> None:
    if not rows:
        print(f"  (빈 결과) {path.name}")
        return
    cols = sorted({k for r in rows for k in r})
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    print(f"  저장: {path.relative_to(ROOT)} ({len(rows)}행)")


def main() -> None:
    key = load_key()
    stock_rows, etf_rows = [], []
    for code, isin in STOCK_ISIN.items():
        print(f"주식 {code} 수집 중...")
        stock_rows += fetch_all("stock", isin, key)
        time.sleep(1)
    for code, isin in ETF_ISIN.items():
        print(f"ETF {code} 수집 중...")
        etf_rows += fetch_all("etf", isin, key)
    save(RAW / "stock_prices.csv", stock_rows)
    save(RAW / "etf_prices.csv", etf_rows)
    print("완료. 출처: 금융위원회, 공공데이터포털(공공누리 제1유형: 출처표시)")


if __name__ == "__main__":
    main()
