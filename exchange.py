"""
Обёртка над pybit.unified_trading.HTTP — изолирует весь код бота от деталей
конкретного API. Если Bybit поменяет что-то в API, нужно будет править
только этот файл.
"""
import logging
import time
from typing import List, Optional

import pandas as pd
from pybit.unified_trading import HTTP

from config import CONFIG

log = logging.getLogger("exchange")


class BybitExchange:
    def __init__(self):
        self.session = HTTP(
            testnet=CONFIG.testnet,
            demo=CONFIG.demo,
            api_key=CONFIG.api_key,
            api_secret=CONFIG.api_secret,
        )
        self.category = CONFIG.category

    # ---------------------------------------------------------------- #
    # Рыночные данные
    # ---------------------------------------------------------------- #
    def get_klines(self, symbol: str, interval: str, limit: int = 200) -> pd.DataFrame:
        """Возвращает свечи в виде DataFrame, отсортированные по времени (старые -> новые)."""
        resp = self._call(
            self.session.get_kline,
            category=self.category,
            symbol=symbol,
            interval=interval,
            limit=limit,
        )
        rows = resp["result"]["list"]
        df = pd.DataFrame(
            rows,
            columns=["timestamp", "open", "high", "low", "close", "volume", "turnover"],
        )
        for col in ["open", "high", "low", "close", "volume", "turnover"]:
            df[col] = df[col].astype(float)
        df["timestamp"] = pd.to_datetime(df["timestamp"].astype("int64"), unit="ms")
        df = df.sort_values("timestamp").reset_index(drop=True)
        return df

    def get_last_price(self, symbol: str) -> float:
        resp = self._call(self.session.get_tickers, category=self.category, symbol=symbol)
        return float(resp["result"]["list"][0]["lastPrice"])

    def get_instrument_info(self, symbol: str) -> dict:
        """Шаг цены/количества и минимальный размер ордера для символа."""
        resp = self._call(self.session.get_instruments_info, category=self.category, symbol=symbol)
        return resp["result"]["list"][0]

    # ---------------------------------------------------------------- #
    # Аккаунт
    # ---------------------------------------------------------------- #
    def get_equity_usdt(self) -> float:
        """Текущий баланс (equity) в USDT для unified-аккаунта."""
        resp = self._call(self.session.get_wallet_balance, accountType="UNIFIED")
        coins = resp["result"]["list"][0]["coin"]
        for c in coins:
            if c["coin"] == "USDT":
                return float(c["equity"] or 0)
        return 0.0

    def get_available_balance_usdt(self) -> float:
        """
        Свободный баланс (после вычета маржи под уже открытые позиции),
        который реально доступен для открытия НОВОЙ позиции. В отличие от
        equity, это не учитывает капитал, уже занятый под существующие
        позиции — критично при нескольких открытых позициях одновременно.
        """
        resp = self._call(self.session.get_wallet_balance, accountType="UNIFIED")
        account = resp["result"]["list"][0]
        # Сначала пробуем общий показатель аккаунта (учитывает все монеты как маржу)
        total_avail = account.get("totalAvailableBalance")
        if total_avail not in (None, ""):
            return float(total_avail)
        # Фоллбэк: показатель по конкретной монете USDT
        for c in account["coin"]:
            if c["coin"] == "USDT":
                val = c.get("availableToWithdraw") or c.get("availableBalance")
                if val not in (None, ""):
                    return float(val)
        return 0.0

    def get_open_positions(self) -> List[dict]:
        resp = self._call(self.session.get_positions, category=self.category, settleCoin="USDT")
        return [p for p in resp["result"]["list"] if float(p.get("size", 0)) != 0]

    def set_leverage(self, symbol: str, leverage: float):
        if self.category != "linear":
            return
        try:
            self._call(
                self.session.set_leverage,
                category=self.category,
                symbol=symbol,
                buyLeverage=str(leverage),
                sellLeverage=str(leverage),
            )
        except Exception as e:
            # Часто бывает "leverage not modified" если уже выставлено — это не ошибка
            log.info(f"set_leverage({symbol}): {e}")

    # ---------------------------------------------------------------- #
    # Ордера
    # ---------------------------------------------------------------- #
    def place_market_order(
        self,
        symbol: str,
        side: str,  # "Buy" / "Sell"
        qty: float,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        reduce_only: bool = False,
    ) -> dict:
        params = dict(
            category=self.category,
            symbol=symbol,
            side=side,
            orderType="Market",
            qty=str(qty),
            reduceOnly=reduce_only,
        )
        if stop_loss is not None:
            params["stopLoss"] = str(stop_loss)
        if take_profit is not None:
            params["takeProfit"] = str(take_profit)
        return self._call(self.session.place_order, **params)

    def close_position(self, symbol: str, side: str, qty: float) -> dict:
        """side — сторона ТЕКУЩЕЙ позиции; ордер на закрытие будет противоположным."""
        close_side = "Sell" if side == "Buy" else "Buy"
        return self.place_market_order(symbol, close_side, qty, reduce_only=True)

    # ---------------------------------------------------------------- #
    # Внутреннее: retry-обёртка вокруг вызовов pybit
    # ---------------------------------------------------------------- #
    @staticmethod
    def _call(func, retries: int = 3, delay: float = 1.5, **kwargs):
        last_exc = None
        for attempt in range(1, retries + 1):
            try:
                resp = func(**kwargs)
                if resp.get("retCode") != 0:
                    raise RuntimeError(f"Bybit API error: {resp.get('retMsg')} (code={resp.get('retCode')})")
                return resp
            except Exception as e:
                last_exc = e
                log.warning(f"Попытка {attempt}/{retries} вызова {func.__name__} не удалась: {e}")
                time.sleep(delay * attempt)
        raise last_exc
