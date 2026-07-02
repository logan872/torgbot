"""
Стратегии и логика выбора стратегии в зависимости от режима рынка.

Каждая стратегия — чистая функция (DataFrame -> Signal), не имеющая
побочных эффектов и не знающая об ордерах/бирже. Это упрощает тестирование
и бэктестинг отдельно от торгового цикла.

Signal.action: "long" | "short" | "close" | "hold"
"""
from dataclasses import dataclass
from typing import Optional

import pandas as pd

import indicators as ind
from market_regime import MarketRegime, RegimeInfo, detect_regime


@dataclass
class Signal:
    action: str  # "long" / "short" / "close" / "hold"
    strategy: str
    reason: str
    atr: float = 0.0


# --------------------------------------------------------------------- #
# 1. Трендовая стратегия: EMA crossover + подтверждение ADX
# --------------------------------------------------------------------- #
def strategy_trend_following(df: pd.DataFrame) -> Signal:
    df = df.copy()
    df["ema_fast"] = ind.ema(df["close"], 20)
    df["ema_slow"] = ind.ema(df["close"], 50)
    df["atr"] = ind.atr(df, 14)

    prev, last = df.iloc[-2], df.iloc[-1]
    atr_val = float(last["atr"])

    crossed_up = prev["ema_fast"] <= prev["ema_slow"] and last["ema_fast"] > last["ema_slow"]
    crossed_down = prev["ema_fast"] >= prev["ema_slow"] and last["ema_fast"] < last["ema_slow"]

    if crossed_up:
        return Signal("long", "trend_following", "EMA20 пересекла EMA50 снизу вверх", atr_val)
    if crossed_down:
        return Signal("short", "trend_following", "EMA20 пересекла EMA50 сверху вниз", atr_val)
    return Signal("hold", "trend_following", "Нет пересечения EMA", atr_val)


# --------------------------------------------------------------------- #
# 2. Флэтовая стратегия: возврат к среднему через RSI
# --------------------------------------------------------------------- #
def strategy_mean_reversion(df: pd.DataFrame) -> Signal:
    df = df.copy()
    df["rsi"] = ind.rsi(df["close"], 14)
    df["atr"] = ind.atr(df, 14)

    last = df.iloc[-1]
    atr_val = float(last["atr"])
    rsi_val = float(last["rsi"])

    if rsi_val < 30:
        return Signal("long", "mean_reversion", f"RSI={rsi_val:.1f} — перепродан", atr_val)
    if rsi_val > 70:
        return Signal("short", "mean_reversion", f"RSI={rsi_val:.1f} — перекуплен", atr_val)
    return Signal("hold", "mean_reversion", f"RSI={rsi_val:.1f} — нейтрально", atr_val)


# --------------------------------------------------------------------- #
# 3. Волатильная стратегия: пробой полос Боллинджера
# --------------------------------------------------------------------- #
def strategy_volatility_breakout(df: pd.DataFrame) -> Signal:
    df = df.copy()
    upper, mid, lower = ind.bollinger_bands(df["close"], 20, 2.0)
    df["bb_upper"], df["bb_lower"] = upper, lower
    df["atr"] = ind.atr(df, 14)

    prev, last = df.iloc[-2], df.iloc[-1]
    atr_val = float(last["atr"])

    breakout_up = prev["close"] <= prev["bb_upper"] and last["close"] > last["bb_upper"]
    breakout_down = prev["close"] >= prev["bb_lower"] and last["close"] < last["bb_lower"]

    if breakout_up:
        return Signal("long", "volatility_breakout", "Пробой верхней полосы Боллинджера", atr_val)
    if breakout_down:
        return Signal("short", "volatility_breakout", "Пробой нижней полосы Боллинджера", atr_val)
    return Signal("hold", "volatility_breakout", "Цена внутри полос", atr_val)


# --------------------------------------------------------------------- #
# 4. Защитная стратегия для "trend_down" — короткие позиции на падении
#    (фактически это та же EMA-стратегия, но явно прописана отдельно
#    для прозрачности и возможности независимо настраивать)
# --------------------------------------------------------------------- #
def strategy_downtrend_short(df: pd.DataFrame) -> Signal:
    sig = strategy_trend_following(df)
    sig.strategy = "downtrend_short"
    return sig


# --------------------------------------------------------------------- #
# 5. Вход по уже сформировавшемуся тренду, БЕЗ ожидания пересечения EMA.
#
#    Идея: strategy_trend_following пропускает сильные, давно идущие
#    тренды, потому что ждёт точного момента кроссовера, который уже
#    позади. Эта стратегия входит по направлению тренда (EMA20 относительно
#    EMA50, плюс наклон EMA20 в ту же сторону), с защитой от "купил на
#    самом верху" через RSI-фильтр перегретости/перепроданности.
#
#    Важно: расстояние цены до EMA20 НЕ используется как фильтр "откат
#    к среднему" — при устойчивом тренде цена систематически находится
#    заметно выше/ниже своей EMA (это математическое свойство сглаживания
#    при ненулевом наклоне, а не сигнал о развороте), так что требование
#    "цена рядом с EMA" почти никогда не выполнялось бы именно тогда,
#    когда тренд сильнее всего. Вместо этого используется RSI: умеренный
#    RSI внутри тренда — нормальное продолжение движения, экстремальный —
#    сигнал, что вход рискованнее обычного.
# --------------------------------------------------------------------- #
RSI_OVERHEATED_MAX = 80.0  # выше — не открываем long, тренд экстремально перегрет
RSI_OVERSOLD_MIN = 20.0    # ниже — не открываем short, тренд экстремально перепродан


def strategy_trend_position(df: pd.DataFrame) -> Signal:
    df = df.copy()
    df["ema_fast"] = ind.ema(df["close"], 20)
    df["ema_slow"] = ind.ema(df["close"], 50)
    df["rsi"] = ind.rsi(df["close"], 14)
    df["atr"] = ind.atr(df, 14)

    last = df.iloc[-1]
    prev = df.iloc[-2]
    atr_val = float(last["atr"])
    rsi_val = float(last["rsi"])
    ema_fast = float(last["ema_fast"])
    ema_slow = float(last["ema_slow"])
    ema_fast_prev = float(prev["ema_fast"])

    is_uptrend = ema_fast > ema_slow and ema_fast > ema_fast_prev
    is_downtrend = ema_fast < ema_slow and ema_fast < ema_fast_prev

    if is_uptrend:
        if rsi_val > RSI_OVERHEATED_MAX:
            return Signal("hold", "trend_position", f"Тренд вверх, но RSI={rsi_val:.1f} — экстремальный перегрев, вход пропущен", atr_val)
        return Signal("long", "trend_position", f"Тренд вверх (EMA20>EMA50, EMA20 растёт), RSI={rsi_val:.1f}", atr_val)

    if is_downtrend:
        if rsi_val < RSI_OVERSOLD_MIN:
            return Signal("hold", "trend_position", f"Тренд вниз, но RSI={rsi_val:.1f} — экстремальная перепроданность, вход пропущен", atr_val)
        return Signal("short", "trend_position", f"Тренд вниз (EMA20<EMA50, EMA20 падает), RSI={rsi_val:.1f}", atr_val)

    return Signal("hold", "trend_position", "EMA20/EMA50 не дают чёткого направления", atr_val)


# --------------------------------------------------------------------- #
# Роутер: выбор стратегии по режиму рынка
# --------------------------------------------------------------------- #
# strategy_trend_position входит по направлению уже сформировавшегося
# тренда (EMA20 относительно EMA50 + наклон EMA20), не дожидаясь момента
# пересечения линий — это даёт сигналы на сильных длинных трендах, которые
# strategy_trend_following пропускает, но входы возможны на любой стадии
# движения, а не только у его начала. Защита от входа на самом пике/дне —
# RSI-фильтр экстремальных значений (см. strategy_trend_position).
# Если хотите вернуть более консервативный вход "только по кроссоверу",
# замените strategy_trend_position на strategy_trend_following /
# strategy_downtrend_short ниже.
STRATEGY_MAP = {
    MarketRegime.TREND_UP: strategy_trend_position,
    MarketRegime.TREND_DOWN: strategy_trend_position,
    MarketRegime.RANGE: strategy_mean_reversion,
    MarketRegime.VOLATILE: strategy_volatility_breakout,
}


def select_and_run_strategy(df: pd.DataFrame) -> tuple[Signal, RegimeInfo]:
    """Определяет режим рынка и запускает соответствующую стратегию."""
    regime_info = detect_regime(df)
    strategy_func = STRATEGY_MAP[regime_info.regime]
    signal = strategy_func(df)
    return signal, regime_info
