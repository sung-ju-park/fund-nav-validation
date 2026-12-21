"""실무 규정과 이 프로젝트의 가정을 한곳에 모은 파일.

법령·규정에서 온 숫자는 출처를 주석으로 남기고, 프로젝트가 정한 가정은 '가정'이라고 표시한다.
"""
from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN

# ── 기준가격 ─────────────────────────────────────────────
# 기준가격 = 전날 재무상태표상 (자산총액 - 부채총액) / 전날 총좌수 x 1,000
# 1,000좌 단위로 원 미만 셋째 자리에서 4사5입하여 둘째 자리까지 계산 (공모펀드 투자설명서 공통 기재 방식)
NAV_UNIT = Decimal(1000)
NAV_QUANT = Decimal("0.01")
INITIAL_NAV = Decimal("1000.00")


def round_nav(x: Decimal) -> Decimal:
    return x.quantize(NAV_QUANT, rounding=ROUND_HALF_UP)


def floor_won(x: Decimal) -> Decimal:
    """원 미만 절사 (환매대금·설정금액 계산에 쓰는 가정)."""
    return x.quantize(Decimal(1), rounding=ROUND_DOWN)


# ── 기준가격 변경 후 재공고 판단 기준 (자본시장법 시행령 제262조 제1항) ──
# 기준가격 계산에 오류가 확인되면 기준가격을 변경한다. 변경 전후 차이가 아래 비율을
# 넘으면 변경한 기준가격을 다시 공고해야 한다. (이 비율 안이면 고치지 않아도 된다는 뜻이 아니다)
CORRECTION_LIMIT = {
    "domestic_equity": Decimal("0.002"),   # 국내 증권시장 지분증권에 투자: 1천분의 2
    "foreign_equity": Decimal("0.003"),    # 해외 지분증권 등: 1천분의 3
    "mmf": Decimal("0.0005"),              # 단기금융(MMF): 1만분의 5
    "other": Decimal("0.001"),             # 그 밖의 집합투자기구: 1천분의 1
}

# ── 신탁업자 기준가격 확인 (자본시장법 시행규칙 제24조 제2항) ──
# 운용사가 산정한 기준가격과 신탁업자가 산정한 기준가격의 편차가 1,000분의 3 이내면 적정,
# 초과하면 지체 없이 시정 요구.
TRUSTEE_TOLERANCE = Decimal("0.003")

# ── 설정·환매 기준가 적용일 (국내주식형 공모펀드의 일반적인 약관) ──
# 매입: 15:30 이전 신청 → 제2영업일 기준가 / 이후 → 제3영업일 기준가
# 환매: 15:30 이전 신청 → 제2영업일 기준가로 계산, 제4영업일 지급 / 이후 → 제3영업일 기준가, 제5영업일 지급
# (영업일은 신청일을 제1영업일로 센다)
CUTOFF = "15:30"
SUB_NAV_DAY = {True: 2, False: 3}       # key: 마감 전 신청 여부
RED_NAV_DAY = {True: 2, False: 3}
RED_PAY_DAY = {True: 4, False: 5}

# ── 매매 결제 ──
EQUITY_SETTLEMENT_LAG = 2  # 국내 주식 T+2 결제

# ── 보수 (가정: 국내주식형 C클래스 수준) ──
FEE_RATES = {                       # 연율
    "운용보수": Decimal("0.0045"),
    "판매보수": Decimal("0.0030"),
    "수탁보수": Decimal("0.0003"),
    "사무관리보수": Decimal("0.0002"),
}
FEE_DAY_COUNT = Decimal(365)        # 가정: 전일 순자산 x 연율 x 경과 달력일수 / 365
FEE_PAY_MONTHS = (3, 6, 9, 12)      # 가정: 3개월마다 해당 월 마지막 영업일에 지급

# ── 거래비용 (가정, 파라미터로 바꿀 수 있음) ──
COMMISSION_RATE = Decimal("0.0002")     # 위탁수수료 0.02%
SELL_TAX_RATE = Decimal("0.0020")       # 매도 시 증권거래세(농특세 포함) 가정치

# ── 현금 운용 (가정) ──
CASH_RATE = Decimal("0.025")            # 콜론·예금 연 2.5%, 매월 말 이자 수취
