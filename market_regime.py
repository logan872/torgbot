"""
Определение режима рынка по последним свечам.

Логика простая и прозрачная (важно, чтобы можно было её проверить
и доверять решениям бота):

- ADX > TREND_THRESHOLD                  -> "trend"
- ADX <= TREND_THRESHOLD и низкая vol     -> "range" (флэт)
- Текущая волатильность намного выше своей средней -> "volatile"

Это не научное открытие, а разумная инженерная эвристика. На реальных
данных стоит откалибровать пороги под конкретные пары/таймфрейм.
"""
from dataclasses import dataclass
from enum import Enum

import pandas as pd

import indicators as ind


class MarketRegime(str, Enum):
    TREND_UP = "trend_up"
    TREND_DOWN = "trend_down"
    RANGE = "range"
    VOLATILE = "volatile"


@dataclass
class RegimeInfo:
    regime: MarketRegime
    adx: float
    volatility: float
    volatility_avg: float


TREND_ADX_THRESHOLD = 25.0
VOLATILITY_SPIKE_RATIO = 1.8  # текущая vol / средняя vol -> считаем "volatile"


def detect_regime(df: pd.DataFrame) -> RegimeInfo:
    df = df.copy()
    df["adx"] = ind.adx(df, period=14)
    df["vol"] = ind.realized_volatility(df["close"], period=20)
    df["ema_fast"] = ind.ema(df["close"], 20)
    df["ema_slow"] = ind.ema(df["close"], 50)

    last = df.iloc[-1]
    adx_val = float(last["adx"])
    vol_now = float(last["vol"]) if pd.notna(last["vol"]) else 0.0
    vol_avg = float(df["vol"].tail(100).mean()) if df["vol"].notna().any() else 0.0

    if vol_avg > 0 and vol_now > vol_avg * VOLATILITY_SPIKE_RATIO:
        regime = MarketRegime.VOLATILE
    elif adx_val > TREND_ADX_THRESHOLD:
        regime = MarketRegime.TREND_UP if last["ema_fast"] > last["ema_slow"] else MarketRegime.TREND_DOWN
    else:
        regime = MarketRegime.RANGE

    return RegimeInfo(regime=regime, adx=adx_val, volatility=vol_now, volatility_avg=vol_avg)
