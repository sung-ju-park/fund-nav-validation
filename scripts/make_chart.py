"""README 그래프: KODEX 은행 재현 오차가 원인 반영 단계별로 줄어든 모습 (reports/etf_replication.csv 필요)."""
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm

ROOT = Path(__file__).resolve().parents[1]
for name in ["Malgun Gothic", "AppleGothic", "Noto Sans CJK KR", "Noto Sans CJK JP", "NanumGothic"]:
    if any(name in f.name for f in fm.fontManager.ttflist):
        plt.rcParams["font.family"] = name
        break

rows = [r for r in csv.DictReader(open(ROOT / "reports" / "etf_replication.csv", encoding="utf-8-sig"))
        if r["exact_pdf"] == "False"]


def p90(vals):
    a = sorted(abs(v) for v in vals)
    return a[int(len(a) * 0.9)] / 100   # bp → %


# 2단계(배당만 반영)는 분배금 차감을 되돌려 계산: 배당만 반영 = 최종 오차 + 분배금 차감분
import json
j = json.load(open(ROOT / "data" / "raw" / "kodex_bank_pdf.json", encoding="utf-8"))
step1 = p90([float(r["err_no_div_bp"]) for r in rows])
step3 = p90([float(r["err_bp"]) for r in rows])
cal = [r["date"] for r in csv.DictReader(open(ROOT / "reports" / "etf_replication.csv", encoding="utf-8-sig"))]
dist = {b: a for b, _, a in j["distributions"]}
step2_vals = []
for r in rows:
    t, k = r["date"], r["pdf_used"]
    k_hold = cal[cal.index(k) - 1] if k in cal else k
    paid = sum(a for b, a in dist.items() if b in cal and k_hold < cal[cal.index(b) - 2] <= t)
    step2_vals.append(float(r["err_bp"]) + paid / float(r["nav_pub"]) * 10000)
step2 = p90(step2_vals)

vals = [step1, step2, step3]
labels = ["구성종목만\n그대로 사용", "+ 은행 배당\n반영", "+ 월 분배금\n반영"]
fig, ax = plt.subplots(figsize=(7, 4.2), dpi=150)
bars = ax.bar(labels, vals, width=0.5, color="#257de0")
for rect, v in zip(bars, vals):
    ax.text(rect.get_x() + rect.get_width() / 2, v + 0.012, f"{v:.2f}%", ha="center", va="bottom", fontsize=12, color="#191919")
ax.set_ylim(0, max(vals) * 1.2)
ax.set_ylabel("공시 기준가와의 차이 (%)", color="#666666", fontsize=10)
ax.set_title("KODEX 은행 기준가 재현 오차가 줄어든 과정\n(구성종목 자료가 없는 114일 중 차이가 큰 날 상위 10% 기준)",
             fontsize=12, color="#191919", loc="left")
for side in ["top", "right"]:
    ax.spines[side].set_visible(False)
for side in ["left", "bottom"]:
    ax.spines[side].set_color("#cccccc")
ax.tick_params(colors="#666666", labelsize=10)
ax.yaxis.grid(True, color="#eeeeee")
ax.set_axisbelow(True)
plt.tight_layout()
(ROOT / "docs").mkdir(exist_ok=True)
plt.savefig(ROOT / "docs" / "replication_error.png")
print("저장:", ROOT / "docs" / "replication_error.png", [round(v, 2) for v in vals])
