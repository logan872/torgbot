"""
Конфигурация торгового бота.
Все секретные данные (ключи API, токен телеграма) читаются из переменных
окружения / файла .env — НИКОГДА не хардкодьте их в коде.
"""
import os
from dataclasses import dataclass, field
from typing import List

from dotenv import load_dotenv

load_dotenv()


def _get_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    # ---- Доступ к Bybit ----
    api_key: str = os.getenv("BYBIT_API_KEY", "")
    api_secret: str = os.getenv("BYBIT_API_SECRET", "")
    testnet: bool = _get_bool("BYBIT_TESTNET", True)
    # Demo Trading — режим на основном контуре Bybit с реальными ценами,
    # но виртуальным балансом. Надёжнее testnet для проверки стратегий.
    # API-ключ создаётся отдельно в режиме Demo Trading на bybit.com.
    # testnet и demo взаимоисключающие.
    demo: bool = _get_bool("BYBIT_DEMO", False)

    # ---- Telegram ----
    telegram_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")

    # ---- Торговые параметры ----
    symbols: List[str] = field(default_factory=lambda: (
        os.getenv("SYMBOLS", "BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,ADAUSDT,AVAXUSDT,LINKUSDT,TONUSDT,SUIUSDT,DOTUSDT")
        .replace(" ", "")
        .split(",")
    ))
    category: str = os.getenv("TRADE_CATEGORY", "linear")
    timeframe: str = os.getenv("TIMEFRAME", "15")
    leverage: float = float(os.getenv("LEVERAGE", "2"))

    # ---- Риск-менеджмент ----
    # Размер одной позиции в % от equity (notional = equity * position_size_pct / 100).
    # При equity=1000 и position_size_pct=15 → каждая позиция = $150 notional.
    # С плечом 2x маржа на позицию = $75. Диапазон 10-20% — разумный.
    # ATR по-прежнему используется для SL/TP, но НЕ для размера позиции —
    # это устраняет проблему "малый ATR → позиция в миллион долларов".
    position_size_pct: float = float(os.getenv("POSITION_SIZE_PCT", "15"))
    max_daily_drawdown_pct: float = float(os.getenv("MAX_DAILY_DRAWDOWN_PCT", "6.0"))
    max_open_positions: int = int(os.getenv("MAX_OPEN_POSITIONS", "6"))
    atr_sl_multiplier: float = float(os.getenv("ATR_SL_MULTIPLIER", "1.5"))
    atr_tp_multiplier: float = float(os.getenv("ATR_TP_MULTIPLIER", "3.0"))
    min_order_usdt: float = float(os.getenv("MIN_ORDER_USDT", "5"))

    # ---- Цикл бота ----
    loop_interval_sec: int = int(os.getenv("LOOP_INTERVAL_SEC", "60"))
    candles_lookback: int = int(os.getenv("CANDLES_LOOKBACK", "200"))

    # ---- Состояние/файлы ----
    state_file: str = os.getenv("STATE_FILE", "state.json")
    log_file: str = os.getenv("LOG_FILE", "logs/bot.log")
    trades_file: str = os.getenv("TRADES_FILE", "logs/trades.json")


CONFIG = Config()
