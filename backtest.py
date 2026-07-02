"""
Простой бэктестер "по свечам" (bar-by-bar) для предварительной проверки
логики стратегий на исторических данных Bybit.

Это НЕ профессиональный бэктестинг-фреймворк (нет учёта проскальзывания,
частичных исполнений, funding rate для перпетуалов и т.п.) — он специально
сделан простым и прозрачным, чтобы вы могли прочитать и понять каждую
строчку и доверять результату хотя бы в первом приближении.

Использование:
    python backtest.py --symbol BTCUSDT --interval 15 --days 60

Запускайте на testnet или live (для исторических данных это не важно —
get_kline отдаёт реальную историю в обоих случаях), это только чтение.
"""
import argparse
from dataclasses import dataclass

import pandas as pd

from config import CONFIG
from exchange import BybitExchange
from risk_manager import RiskManager
from strategies import select_and_run_strategy


@dataclass
class Trade:
    symbol: str
    side: str
    entry_price: float
    exit_price: float
    qty: float
    pnl: float
    strategy: str
    regime: str


def fetch_extended_klines(exchange: BybitExchange, symbol: str, interval: str, total_candles: int) -> pd.DataFrame:
    """pybit отдаёт максимум ~1000 свечей за раз, поэтому для длинной истории
    нужно сделать несколько запросов и склеить их."""
    all_rows = []
    end_time = None
    remaining = total_candles

    while remaining > 0:
        limit = min(remaining, 1000)
        params = dict(category=exchange.category, symbol=symbol, interval=interval, limit=limit)
        if end_time:
            params["end"] = end_time
        resp = exchange._call(exchange.session.get_kline, **params)
        rows = resp["result"]["list"]
        if not rows:
            break
        all_rows.extend(rows)
        end_time = int(rows[-1][0]) - 1  # идём дальше в прошлое
        remaining -= len(rows)
        if len(rows) < limit:
            break

    df = pd.DataFrame(all_rows, columns=["timestamp", "open", "high", "low", "close", "volume", "turnover"])
    for col in ["open", "high", "low", "close", "volume", "turnover"]:
        df[col] = df[col].astype(float)
    df["timestamp"] = pd.to_datetime(df["timestamp"].astype("int64"), unit="ms")
    df = df.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    return df


def run_backtest(df: pd.DataFrame, symbol: str, starting_equity: float = 1000.0, warmup: int = 60):
    equity = starting_equity
    equity_curve = [equity]
    position = None  # dict: side, qty, entry_price, sl, tp, strategy, regime
    trades: list[Trade] = []

    for i in range(warmup, len(df)):
        window = df.iloc[: i + 1]
        signal, regime_info = select_and_run_strategy(window)
        price = float(window.iloc[-1]["close"])
        high = float(window.iloc[-1]["high"])
        low = float(window.iloc[-1]["low"])

        # -- Проверка срабатывания SL/TP для открытой позиции -- #
        if position:
            hit_sl = (position["side"] == "Buy" and low <= position["sl"]) or (
                position["side"] == "Sell" and high >= position["sl"]
            )
            hit_tp = (position["side"] == "Buy" and high >= position["tp"]) or (
                position["side"] == "Sell" and low <= position["tp"]
            )
            opposite_signal = (position["side"] == "Buy" and signal.action == "short") or (
                position["side"] == "Sell" and signal.action == "long"
            )

            if hit_sl or hit_tp or opposite_signal:
                exit_price = position["sl"] if hit_sl else (position["tp"] if hit_tp else price)
                direction = 1 if position["side"] == "Buy" else -1
                pnl = direction * (exit_price - position["entry_price"]) * position["qty"]
                equity += pnl
                trades.append(
                    Trade(symbol, position["side"], position["entry_price"], exit_price, position["qty"], pnl, position["strategy"], position["regime"])
                )
                position = None

        # -- Открытие новой позиции -- #
        if not position and signal.action in ("long", "short"):
            atr_val = signal.atr
            if atr_val <= 0:
                continue
            risk_amount = equity * (CONFIG.risk_per_trade_pct / 100)
            stop_distance = atr_val * CONFIG.atr_sl_multiplier
            qty = risk_amount / stop_distance if stop_distance > 0 else 0
            if qty * price < CONFIG.min_order_usdt:
                equity_curve.append(equity)
                continue

            side = "Buy" if signal.action == "long" else "Sell"
            sl, tp = RiskManager.calc_sl_tp(price, atr_val, side)
            position = dict(side=side, qty=qty, entry_price=price, sl=sl, tp=tp, strategy=signal.strategy, regime=regime_info.regime.value)

        equity_curve.append(equity)

    return trades, equity_curve


def print_report(trades: list[Trade], equity_curve: list[float], starting_equity: float):
    if not trades:
        print("Сделок не было — попробуйте увеличить период истории или ослабить условия стратегий.")
        return

    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    total_pnl = sum(t.pnl for t in trades)
    final_equity = starting_equity + total_pnl

    peak = starting_equity
    max_dd = 0.0
    for eq in equity_curve:
        peak = max(peak, eq)
        dd = (peak - eq) / peak * 100 if peak > 0 else 0
        max_dd = max(max_dd, dd)

    print("=" * 50)
    print(f"Всего сделок:        {len(trades)}")
    print(f"Прибыльных:          {len(wins)} ({100*len(wins)/len(trades):.1f}%)")
    print(f"Убыточных:           {len(losses)} ({100*len(losses)/len(trades):.1f}%)")
    print(f"Итоговый PnL:        {total_pnl:.2f} USDT")
    print(f"Начальный капитал:   {starting_equity:.2f} USDT")
    print(f"Итоговый капитал:    {final_equity:.2f} USDT ({100*total_pnl/starting_equity:+.1f}%)")
    print(f"Макс. просадка:      {max_dd:.2f}%")
    print("-" * 50)
    print("По стратегиям:")
    by_strategy = {}
    for t in trades:
        by_strategy.setdefault(t.strategy, []).append(t.pnl)
    for strat, pnls in by_strategy.items():
        print(f"  {strat:22s} сделок={len(pnls):4d}  PnL={sum(pnls):9.2f}  winrate={100*sum(1 for p in pnls if p>0)/len(pnls):.1f}%")
    print("=" * 50)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Бэктест стратегий бота на истории Bybit")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--interval", default=CONFIG.timeframe)
    parser.add_argument("--candles", type=int, default=3000, help="Количество свечей истории")
    parser.add_argument("--equity", type=float, default=1000.0, help="Начальный капитал для теста, USDT")
    args = parser.parse_args()

    exchange = BybitExchange()
    print(f"Загружаю историю {args.symbol} ({args.interval}m), {args.candles} свечей...")
    df = fetch_extended_klines(exchange, args.symbol, args.interval, args.candles)
    print(f"Загружено {len(df)} свечей: с {df.iloc[0]['timestamp']} по {df.iloc[-1]['timestamp']}")

    trades, equity_curve = run_backtest(df, args.symbol, starting_equity=args.equity)
    print_report(trades, equity_curve, args.equity)
