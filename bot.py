"""
Главный цикл торгового бота.

Каждую итерацию (CONFIG.loop_interval_sec) для каждого символа:
  1. Получаем свечи.
  2. Определяем режим рынка и сигнал стратегии.
  3. Если есть открытая позиция — проверяем встречный сигнал.
  4. Если позиции нет, торговля разрешена и сигнал — открываем.

Запуск: python bot.py
"""
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler

from config import CONFIG
from exchange import BybitExchange
from report_generator import generate_report_image
from risk_manager import RiskManager, TradeRecord
from strategies import select_and_run_strategy
from telegram_notifier import TelegramNotifier

log_dir = os.path.dirname(CONFIG.log_file)
if log_dir:
    os.makedirs(log_dir, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        RotatingFileHandler(CONFIG.log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("bot")

_running = True


def _handle_shutdown(signum, frame):
    global _running
    log.info(f"Получен сигнал {signum}, завершаю работу...")
    _running = False


signal.signal(signal.SIGINT, _handle_shutdown)
signal.signal(signal.SIGTERM, _handle_shutdown)


class TradingBot:
    def __init__(self):
        if not CONFIG.api_key or not CONFIG.api_secret:
            raise RuntimeError("BYBIT_API_KEY/BYBIT_API_SECRET не заданы.")
        if CONFIG.testnet and CONFIG.demo:
            raise RuntimeError("BYBIT_TESTNET и BYBIT_DEMO не могут быть true одновременно.")

        self.exchange = BybitExchange()
        self.risk     = RiskManager(self.exchange)
        self.tg       = TelegramNotifier()
        self._last_daily_report_day = None

        for symbol in CONFIG.symbols:
            self.exchange.set_leverage(symbol, CONFIG.leverage)

    # ------------------------------------------------------------------ #
    def run(self):
        self.tg.notify_startup(CONFIG.symbols, CONFIG.testnet, CONFIG.demo)
        log.info(f"Бот запущен. testnet={CONFIG.testnet} demo={CONFIG.demo}")

        while _running:
            try:
                self._tick()
            except Exception as e:
                log.exception("Ошибка в основном цикле")
                self.tg.notify_error(str(e))
            time.sleep(CONFIG.loop_interval_sec)

        log.info("Бот остановлен.")

    # ------------------------------------------------------------------ #
    def _tick(self):
        open_positions = {p["symbol"]: p for p in self.exchange.get_open_positions()}
        equity         = self.exchange.get_equity_usdt()
        available      = self.exchange.get_available_balance_usdt()

        self.risk.record_equity_snapshot(equity)

        for symbol in CONFIG.symbols:
            try:
                self._process_symbol(symbol, open_positions, equity, available)
            except Exception as e:
                log.exception(f"Ошибка обработки {symbol}")
                self.tg.notify_error(f"{symbol}: {e}")

        self._maybe_send_daily_report(equity, open_positions)

    # ------------------------------------------------------------------ #
    def _process_symbol(self, symbol, open_positions, equity, available):
        df = self.exchange.get_klines(symbol, CONFIG.timeframe, CONFIG.candles_lookback)
        if len(df) < 60:
            log.warning(f"{symbol}: недостаточно свечей ({len(df)})")
            return

        signal, regime_info = select_and_run_strategy(df)
        position = open_positions.get(symbol)

        log.info(
            f"{symbol}: режим={regime_info.regime.value} adx={regime_info.adx:.1f} "
            f"сигнал={signal.action} ({signal.strategy}) — {signal.reason}"
        )

        if position:
            self._maybe_close_on_opposite_signal(symbol, position, signal)
            return

        if not self.risk.trading_allowed():
            return

        if len(open_positions) >= CONFIG.max_open_positions:
            log.info(f"Лимит позиций ({CONFIG.max_open_positions}), пропускаю {symbol}")
            return

        if signal.action in ("long", "short"):
            self._open_position(symbol, signal, equity, available)

    # ------------------------------------------------------------------ #
    def _open_position(self, symbol, signal, equity, available):
        side        = "Buy" if signal.action == "long" else "Sell"
        entry_price = self.exchange.get_last_price(symbol)

        qty = self.risk.calc_position_size(equity, entry_price, signal.atr)
        if qty <= 0:
            log.info(f"{symbol}: размер позиции слишком мал, пропускаю")
            return

        instrument = self.exchange.get_instrument_info(symbol)
        qty_step   = float(instrument["lotSizeFilter"]["qtyStep"])
        qty        = self._round_step(qty, qty_step)
        if qty <= 0:
            return

        notional        = qty * entry_price
        required_margin = (notional / max(CONFIG.leverage, 1)) * 1.05
        if required_margin > available:
            log.info(
                f"{symbol}: маржа недостаточна "
                f"(нужно ~{required_margin:.2f}, доступно {available:.2f} USDT)"
            )
            return

        sl, tp = self.risk.calc_sl_tp(entry_price, signal.atr, side)
        log.info(f"{symbol}: ордер side={side} qty={qty} price={entry_price} sl={sl:.4f} tp={tp:.4f}")

        order = self.exchange.place_market_order(symbol, side, qty, stop_loss=sl, take_profit=tp)
        log.info(f"{symbol}: открыт {order['result']}")

        trade = TradeRecord(
            ts=datetime.utcnow().isoformat(),
            symbol=symbol, side=side, qty=qty,
            entry_price=entry_price, notional=notional,
            sl=sl, tp=tp, strategy=signal.strategy,
        )
        self.risk.register_trade_open(trade)
        self.tg.notify_trade_opened(
            symbol, side, qty, entry_price, sl, tp, signal.strategy, signal.action
        )

    def _maybe_close_on_opposite_signal(self, symbol, position, signal):
        pos_side = position["side"]
        opposite = (pos_side == "Buy" and signal.action == "short") or (
                    pos_side == "Sell" and signal.action == "long")
        if not opposite:
            return

        qty         = float(position["size"])
        pnl         = float(position.get("unrealisedPnl", 0))
        close_price = float(position.get("markPrice", 0))

        self.exchange.close_position(symbol, pos_side, qty)
        self.risk.register_trade_close(symbol, pnl, close_price)
        self.tg.notify_trade_closed(symbol, pos_side, qty, pnl, "Закрыто по встречному сигналу")
        log.info(f"{symbol}: позиция закрыта, PnL={pnl:.2f}")

    # ------------------------------------------------------------------ #
    def _maybe_send_daily_report(self, equity: float, open_positions: dict):
        now       = datetime.now()
        today_key = now.date()

        if now.hour < 21 or self._last_daily_report_day == today_key:
            return

        log.info("Генерирую ежедневный отчёт...")
        self._last_daily_report_day = today_key

        # Собираем статистику из файла сделок
        trades_raw = []
        try:
            with open(CONFIG.trades_file) as f:
                trades_raw = json.load(f)
        except Exception:
            pass

        closed      = [t for t in trades_raw if t.get("pnl") is not None]
        wins        = sum(1 for t in closed if t["pnl"] > 0)
        total_pnl   = self.risk.daily_state.realized_pnl
        drawdown    = self.risk.daily_state.drawdown_pct()
        start_eq    = self.risk.daily_state.starting_equity

        # Генерируем картинку
        img_bytes = generate_report_image(CONFIG.state_file, CONFIG.trades_file)

        caption = self.tg.notify_daily_report_text(
            equity         = equity,
            starting_equity= start_eq,
            pnl            = total_pnl,
            drawdown_pct   = drawdown,
            open_positions = len(open_positions),
            total_trades   = len(closed),
            wins           = wins,
        )

        if img_bytes:
            self.tg.send_photo(img_bytes, caption=caption)
            log.info("Ежедневный отчёт с графиком отправлен в Telegram")
        else:
            # Если matplotlib недоступен или данных нет — шлём текст
            self.tg.send(caption)
            log.info("Ежедневный отчёт (текст) отправлен в Telegram")

    @staticmethod
    def _round_step(value: float, step: float) -> float:
        if step <= 0:
            return value
        precision = max(0, len(str(step).split(".")[-1])) if "." in str(step) else 0
        return float(round(int(value / step) * step, precision))


if __name__ == "__main__":
    bot = TradingBot()
    bot.run()
