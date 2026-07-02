"""
Риск-менеджмент.

Размер позиции теперь считается от % equity (POSITION_SIZE_PCT), а не через
ATR-формулу. ATR по-прежнему используется для SL/TP. Это убирает проблему
"аномально малый ATR → qty в миллионы монет".

При equity=1000 и POSITION_SIZE_PCT=15:
  notional = 1000 * 0.15 = $150 (на это покупаем, например, 0.00143 BTC)
  С плечом 2x маржа = $75. SL/TP рассчитываются от ATR как раньше.
"""
import json
import logging
import os
from dataclasses import dataclass, asdict, field
from datetime import date, datetime
from typing import Optional, List

from config import CONFIG

log = logging.getLogger("risk_manager")


@dataclass
class TradeRecord:
    ts: str
    symbol: str
    side: str
    qty: float
    entry_price: float
    notional: float
    sl: float
    tp: float
    strategy: str
    pnl: Optional[float] = None
    close_ts: Optional[str] = None
    close_price: Optional[float] = None


@dataclass
class DailyState:
    day: str
    starting_equity: float
    realized_pnl: float = 0.0
    equity_snapshots: List[dict] = field(default_factory=list)

    def drawdown_pct(self) -> float:
        if self.starting_equity <= 0:
            return 0.0
        return -100 * self.realized_pnl / self.starting_equity


class RiskManager:
    def __init__(self, exchange):
        self.exchange = exchange
        self.state_path = CONFIG.state_file
        self.trades_path = CONFIG.trades_file
        self.daily_state: Optional[DailyState] = None
        self._load_or_init_state()
        self._ensure_trades_file()

    # ------------------------------------------------------------------ #
    def _ensure_trades_file(self):
        os.makedirs(os.path.dirname(self.trades_path), exist_ok=True)
        if not os.path.exists(self.trades_path):
            with open(self.trades_path, "w") as f:
                json.dump([], f)

    def _load_or_init_state(self):
        today = str(date.today())
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path) as f:
                    data = json.load(f)
                if data.get("day") == today:
                    # equity_snapshots может отсутствовать в старых state.json
                    data.setdefault("equity_snapshots", [])
                    self.daily_state = DailyState(**data)
                    return
            except Exception as e:
                log.warning(f"Не удалось прочитать state файл, пересоздаю: {e}")

        equity = self.exchange.get_equity_usdt()
        self.daily_state = DailyState(day=today, starting_equity=equity)
        self._save_state()

    def _save_state(self):
        with open(self.state_path, "w") as f:
            json.dump(asdict(self.daily_state), f, default=str)

    def _roll_day_if_needed(self):
        today = str(date.today())
        if self.daily_state.day != today:
            equity = self.exchange.get_equity_usdt()
            self.daily_state = DailyState(day=today, starting_equity=equity)
            self._save_state()

    # ------------------------------------------------------------------ #
    def record_equity_snapshot(self, equity: float):
        """Сохраняем снимок equity с таймстампом — для кривой баланса на дашборде."""
        self._roll_day_if_needed()
        self.daily_state.equity_snapshots.append({
            "ts": datetime.utcnow().isoformat(),
            "equity": equity,
        })
        # Держим не более 1440 снимков в день (по одному в минуту)
        if len(self.daily_state.equity_snapshots) > 1440:
            self.daily_state.equity_snapshots = self.daily_state.equity_snapshots[-1440:]
        self._save_state()

    def register_trade_open(self, trade: TradeRecord):
        """Записываем открытую сделку в файл истории."""
        trades = self._load_trades()
        trades.append(asdict(trade))
        self._save_trades(trades)

    def register_trade_close(self, symbol: str, pnl: float, close_price: float):
        """Закрываем последнюю открытую сделку по символу — добавляем PnL."""
        self._roll_day_if_needed()
        self.daily_state.realized_pnl += pnl
        self._save_state()

        trades = self._load_trades()
        # Находим последнюю незакрытую сделку по этому символу
        for t in reversed(trades):
            if t["symbol"] == symbol and t["pnl"] is None:
                t["pnl"] = pnl
                t["close_ts"] = datetime.utcnow().isoformat()
                t["close_price"] = close_price
                break
        self._save_trades(trades)

    def register_realized_pnl(self, pnl: float):
        self._roll_day_if_needed()
        self.daily_state.realized_pnl += pnl
        self._save_state()

    def _load_trades(self) -> list:
        try:
            with open(self.trades_path) as f:
                return json.load(f)
        except Exception:
            return []

    def _save_trades(self, trades: list):
        with open(self.trades_path, "w") as f:
            json.dump(trades, f, default=str, indent=2)

    # ------------------------------------------------------------------ #
    def trading_allowed(self) -> bool:
        self._roll_day_if_needed()
        dd = self.daily_state.drawdown_pct()
        if dd >= CONFIG.max_daily_drawdown_pct:
            log.warning(f"Дневная просадка {dd:.2f}% >= лимита {CONFIG.max_daily_drawdown_pct}% — торговля приостановлена")
            return False
        return True

    # ------------------------------------------------------------------ #
    def calc_position_size(self, equity: float, entry_price: float, atr_value: float) -> float:
        """
        Размер позиции (в монетах) от % equity.
        notional = equity * position_size_pct / 100
        qty      = notional / entry_price

        ATR нужен только для SL/TP, не для размера позиции.
        """
        if entry_price <= 0:
            log.warning(f"calc_position_size: некорректная цена {entry_price}")
            return 0.0

        notional = equity * (CONFIG.position_size_pct / 100)

        if notional < CONFIG.min_order_usdt:
            log.info(
                f"calc_position_size: notional={notional:.2f} USDT < min_order={CONFIG.min_order_usdt} "
                f"(equity={equity:.2f}, position_size_pct={CONFIG.position_size_pct})"
            )
            return 0.0

        qty = notional / entry_price
        log.info(
            f"calc_position_size: equity={equity:.2f}, {CONFIG.position_size_pct}% → "
            f"notional={notional:.2f} USDT, qty={qty:.6f} @ {entry_price}"
        )
        return qty

    @staticmethod
    def calc_sl_tp(entry_price: float, atr_value: float, side: str) -> tuple[float, float]:
        sl_dist = atr_value * CONFIG.atr_sl_multiplier
        tp_dist = atr_value * CONFIG.atr_tp_multiplier
        if side == "Buy":
            return entry_price - sl_dist, entry_price + tp_dist
        else:
            return entry_price + sl_dist, entry_price - tp_dist
