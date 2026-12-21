"""실데이터 오류 주입 실험: 유형별 30회, 탐지율과 기준가 영향(bp)을 표로 남긴다."""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from fundnav.inject import ERROR_TYPES, run_experiment  # noqa: E402
from run_real import build  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 30

eng, book, divs, orders, cal = build()
trials, clean = run_experiment(book, divs, eng.weights, orders, cal[0], cal[-1], n_trials=N, seed=42)
out = ROOT / "reports"
out.mkdir(exist_ok=True)
with open(out / "injection_trials.csv", "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["오류유형", "주입일", "대상", "탐지규칙", "최초탐지규칙", "최초탐지일", "최대기준가오차_bp", "공고전탐지", "재공고판단기준초과(20bp)", "시정요구대상(30bp)"])
    for t in trials:
        w.writerow([t.etype, t.inject_day, t.target, "|".join(t.detected_by), "|".join(t.first_rules),
                    t.first_detect_day, round(t.max_nav_err_bp, 2), t.caught_before_publish, t.over_correction_limit, t.over_trustee_limit])
agg = defaultdict(list)
for t in trials:
    agg[t.etype].append(t)
print("오류 없는 실행의 경고:", len(clean))
print(f"{'유형':<16}탐지  공고전탐지  중앙bp  최대bp  재공고기준초과  최초탐지 규칙")
summary = []
for k, v in agg.items():
    det = sum(1 for t in v if t.detected_by)
    same = sum(1 for t in v if t.caught_before_publish)
    bps = sorted(t.max_nav_err_bp for t in v)
    med = bps[len(bps) // 2]
    corr = sum(1 for t in v if t.over_correction_limit)
    first = defaultdict(int)
    for t in v:
        for r in t.first_rules:
            first[r.split()[0]] += 1
    print(f"{k:<16}{det}/{len(v)}  {same}/{len(v)}  {med:7.1f} {bps[-1]:8.1f}  {corr}/{len(v)}  {dict(first)}")
    summary.append([k, ERROR_TYPES[k], f"{det}/{len(v)}", f"{same}/{len(v)}", round(med, 1), round(bps[-1], 1), f"{corr}/{len(v)}", dict(first)])
with open(out / "injection_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["오류유형", "설명", "탐지", "틀린기준가_공고전탐지", "중앙값_bp", "최대_bp", "재공고판단기준초과", "최초탐지규칙(횟수)"])
    w.writerows(summary)
