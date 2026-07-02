"""
Отправка уведомлений и отчётов в Telegram.
Использует прямые HTTP-запросы к Bot API без сторонних библиотек.
"""
import logging
from typing import Optional

import requests

from config import CONFIG

log = logging.getLogger("telegram")


class TelegramNotifier:
    def __init__(self):
        self.token    = CONFIG.telegram_token
        self.chat_id  = CONFIG.telegram_chat_id
        self.enabled  = bool(self.token and self.chat_id)
        if not self.enabled:
            log.warning("Telegram не настроен — уведомления отключены")

    # ------------------------------------------------------------------ #
    # Базовые методы
    # ------------------------------------------------------------------ #
    def send(self, text: str, silent: bool = False):
        if not self.enabled:
            log.info(f"[Telegram выкл] {text[:120]}")
            return
        try:
            requests.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                json={
                    "chat_id":              self.chat_id,
                    "text":                 text,
                    "parse_mode":           "HTML",
                    "disable_notification": silent,
                },
                timeout=10,
            )
        except Exception as e:
            log.error(f"Telegram sendMessage: {e}")

    def send_photo(self, image_bytes: bytes, caption: str = "", silent: bool = False):
        """Отправляет PNG-картинку в Telegram-чат."""
        if not self.enabled:
            log.info("[Telegram выкл] send_photo пропущен")
            return
        try:
            requests.post(
                f"https://api.telegram.org/bot{self.token}/sendPhoto",
                data={
                    "chat_id":              self.chat_id,
                    "caption":              caption,
                    "parse_mode":           "HTML",
                    "disable_notification": str(silent).lower(),
                },
                files={"photo": ("report.png", image_bytes, "image/png")},
                timeout=30,
            )
        except Exception as e:
            log.error(f"Telegram sendPhoto: {e}")

    # ------------------------------------------------------------------ #
    # Шаблоны сообщений
    # ------------------------------------------------------------------ #
    def notify_trade_opened(self, symbol, side, qty, price, sl, tp, strategy, regime):
        emoji = "🟢" if side == "Buy" else "🔴"
        self.send(
            f"{emoji} <b>Открыта позиция</b>\n"
            f"Пара: <code>{symbol}</code>\n"
            f"Сторона: {side}  |  Qty: {qty}\n"
            f"Вход: <b>${price:,.4f}</b>\n"
            f"SL: <code>${sl:,.4f}</code>  |  TP: <code>${tp:,.4f}</code>\n"
            f"Стратегия: {strategy}  |  Режим: {regime}"
        )

    def notify_trade_closed(self, symbol, side, qty, pnl, reason=""):
        emoji = "✅" if pnl >= 0 else "❌"
        sign  = "+" if pnl >= 0 else ""
        self.send(
            f"{emoji} <b>Закрыта позиция</b>\n"
            f"Пара: <code>{symbol}</code>  |  {side}  |  Qty: {qty}\n"
            f"PnL: <b>{sign}${pnl:.2f}</b>\n"
            + (f"📝 {reason}" if reason else "")
        )

    def notify_daily_report_text(
        self,
        equity: float,
        starting_equity: float,
        pnl: float,
        drawdown_pct: float,
        open_positions: int,
        total_trades: int,
        wins: int,
    ):
        """Текстовая часть ежедневного отчёта (отправляется вместе с картинкой)."""
        sign    = "+" if pnl >= 0 else ""
        pnl_pct = pnl / starting_equity * 100 if starting_equity else 0
        winrate = wins / total_trades * 100 if total_trades else 0
        emoji   = "📈" if pnl >= 0 else "📉"
        dd_emoji= "🟢" if drawdown_pct < 3 else ("🟡" if drawdown_pct < 5 else "🔴")
        return (
            f"{emoji} <b>Ежедневный отчёт</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"💰 Equity:     <b>${equity:,.2f}</b>\n"
            f"📊 PnL за день: <b>{sign}${pnl:.2f}</b> ({sign}{pnl_pct:.2f}%)\n"
            f"📉 Просадка:   {dd_emoji} {drawdown_pct:.2f}%\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"🔄 Сделок:     {total_trades}  (W:{wins} / L:{total_trades-wins})\n"
            f"🎯 Winrate:    {winrate:.1f}%\n"
            f"📂 Открыто:    {open_positions}\n"
        )

    def notify_error(self, text: str):
        self.send(f"⚠️ <b>Ошибка бота</b>\n<code>{text[:400]}</code>")

    def notify_startup(self, symbols, testnet: bool, demo: bool = False):
        if testnet:
            mode = "🔧 TESTNET"
        elif demo:
            mode = "🎮 DEMO (живые цены, виртуальный баланс)"
        else:
            mode = "⚠️ LIVE — РЕАЛЬНЫЕ ДЕНЬГИ"
        self.send(
            f"🚀 <b>Бот запущен</b>\n"
            f"Режим: {mode}\n"
            f"Пары ({len(symbols)}): <code>{', '.join(symbols)}</code>"
        )
