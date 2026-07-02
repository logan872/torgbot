"""
Генерация PNG-отчёта для отправки в Telegram.
Использует matplotlib с бэкендом Agg (без GUI — работает на VPS).

График состоит из двух панелей:
  1. Кривая баланса (equity) за день
  2. Столбчатый PnL по каждой закрытой сделке + накопленный PnL
"""
import io
import json
import logging
import os
from datetime import datetime
from typing import Optional

log = logging.getLogger("report")


def _load_json(path: str):
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as e:
        log.warning(f"Не удалось прочитать {path}: {e}")
        return None


def generate_report_image(state_path: str, trades_path: str) -> Optional[bytes]:
    """
    Возвращает PNG-картинку в виде bytes или None если данных нет.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")  # обязательно до импорта pyplot — иначе упадёт на VPS без дисплея
        import matplotlib.pyplot as plt
        import matplotlib.gridspec as gridspec
        from matplotlib.patches import Patch
    except ImportError:
        log.error("matplotlib не установлен. Запустите: pip install matplotlib")
        return None

    state = _load_json(state_path)
    trades_raw = _load_json(trades_path) or []
    closed = [t for t in trades_raw if t.get("pnl") is not None]
    closed.sort(key=lambda t: t.get("close_ts") or t["ts"])

    # ------------------------------------------------------------------ #
    # Подготовка данных
    # ------------------------------------------------------------------ #
    # Кривая баланса из снимков equity
    eq_times, eq_vals = [], []
    if state and state.get("equity_snapshots"):
        for s in state["equity_snapshots"]:
            eq_times.append(datetime.fromisoformat(s["ts"]))
            eq_vals.append(s["equity"])

    # PnL по сделкам
    trade_labels = [t["symbol"].replace("USDT", "") for t in closed]
    trade_pnls   = [t["pnl"] for t in closed]

    # Накопленный PnL
    cumulative = []
    acc = 0.0
    for p in trade_pnls:
        acc += p
        cumulative.append(acc)

    # ------------------------------------------------------------------ #
    # Стили
    # ------------------------------------------------------------------ #
    BG      = "#0d0f14"
    SURFACE = "#151820"
    BORDER  = "#1e2330"
    TEXT    = "#e2e8f0"
    MUTED   = "#64748b"
    GREEN   = "#22c55e"
    RED     = "#ef4444"
    BLUE    = "#3b82f6"
    ACCENT  = "#6366f1"

    plt.rcParams.update({
        "figure.facecolor": BG,
        "axes.facecolor":   SURFACE,
        "axes.edgecolor":   BORDER,
        "axes.labelcolor":  MUTED,
        "xtick.color":      MUTED,
        "ytick.color":      MUTED,
        "text.color":       TEXT,
        "grid.color":       BORDER,
        "grid.linestyle":   "--",
        "grid.alpha":       0.5,
        "font.family":      "monospace",
        "font.size":        9,
    })

    has_equity = len(eq_vals) >= 2
    has_trades = len(closed) > 0
    n_panels   = int(has_equity) + int(has_trades)

    if n_panels == 0:
        log.info("generate_report_image: нет данных для графика")
        return None

    fig = plt.figure(figsize=(10, 5 * n_panels), facecolor=BG)
    gs  = gridspec.GridSpec(n_panels, 1, hspace=0.45, figure=fig)

    panel = 0

    # ------------------------------------------------------------------ #
    # Панель 1: кривая баланса
    # ------------------------------------------------------------------ #
    if has_equity:
        ax1 = fig.add_subplot(gs[panel]); panel += 1
        start_eq  = eq_vals[0]
        end_eq    = eq_vals[-1]
        line_color = GREEN if end_eq >= start_eq else RED

        ax1.plot(eq_times, eq_vals, color=line_color, linewidth=1.8, zorder=3)
        ax1.fill_between(eq_times, eq_vals, min(eq_vals),
                         alpha=0.12, color=line_color)
        ax1.axhline(start_eq, color=MUTED, linewidth=0.8, linestyle=":")

        ax1.set_title("Кривая баланса (equity)", color=TEXT, fontsize=11,
                      fontweight="bold", pad=10, loc="left")
        ax1.set_ylabel("USDT", color=MUTED)
        ax1.grid(True, axis="y")
        ax1.tick_params(axis="x", rotation=30)

        pnl_day   = (state or {}).get("realized_pnl", acc)
        start_val = (state or {}).get("starting_equity", eq_vals[0])
        pnl_pct   = pnl_day / start_val * 100 if start_val else 0
        sign      = "+" if pnl_day >= 0 else ""
        ax1.set_xlabel(
            f"Начало дня: ${start_val:,.2f}   Сейчас: ${end_eq:,.2f}   "
            f"PnL за день: {sign}${pnl_day:,.2f} ({sign}{pnl_pct:.2f}%)",
            color=GREEN if pnl_day >= 0 else RED, fontsize=9,
        )

    # ------------------------------------------------------------------ #
    # Панель 2: PnL по сделкам + накопленный
    # ------------------------------------------------------------------ #
    if has_trades:
        ax2 = fig.add_subplot(gs[panel]); panel += 1
        x   = range(len(closed))
        colors = [GREEN if p >= 0 else RED for p in trade_pnls]

        bars = ax2.bar(x, trade_pnls, color=colors, alpha=0.85,
                       zorder=3, width=0.6)
        ax2.axhline(0, color=BORDER, linewidth=1)

        # Накопленный PnL на правой оси
        ax2r = ax2.twinx()
        ax2r.plot(x, cumulative, color=ACCENT, linewidth=1.6,
                  linestyle="--", marker="o", markersize=3, zorder=4)
        ax2r.set_ylabel("Накопленный PnL", color=ACCENT, fontsize=8)
        ax2r.tick_params(colors=ACCENT)
        ax2r.spines["right"].set_edgecolor(ACCENT)

        ax2.set_title("PnL по закрытым сделкам", color=TEXT,
                      fontsize=11, fontweight="bold", pad=10, loc="left")
        ax2.set_ylabel("PnL, USDT", color=MUTED)
        ax2.set_xticks(list(x))
        ax2.set_xticklabels(trade_labels, rotation=45, ha="right", fontsize=8)
        ax2.grid(True, axis="y")

        # Подпись значений над столбцами
        for bar, pnl in zip(bars, trade_pnls):
            sign = "+" if pnl >= 0 else ""
            ax2.text(
                bar.get_x() + bar.get_width() / 2,
                bar.get_height() + (max(trade_pnls) - min(trade_pnls)) * 0.02,
                f"{sign}{pnl:.2f}",
                ha="center", va="bottom", fontsize=7,
                color=GREEN if pnl >= 0 else RED,
            )

        wins      = sum(1 for p in trade_pnls if p > 0)
        winrate   = wins / len(trade_pnls) * 100
        total_pnl = sum(trade_pnls)
        sign      = "+" if total_pnl >= 0 else ""
        legend = [
            Patch(color=GREEN, label=f"Прибыльных: {wins}"),
            Patch(color=RED,   label=f"Убыточных:  {len(trade_pnls)-wins}"),
            Patch(color=ACCENT,label=f"Winrate: {winrate:.1f}%  |  Итого PnL: {sign}${total_pnl:.2f}"),
        ]
        ax2.legend(handles=legend, loc="upper left", fontsize=8,
                   framealpha=0.3, facecolor=SURFACE, edgecolor=BORDER)

    # ------------------------------------------------------------------ #
    # Заголовок всего отчёта
    # ------------------------------------------------------------------ #
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    fig.suptitle(f"Bybit Bot  ·  Ежедневный отчёт  ·  {now_str}",
                 color=TEXT, fontsize=12, fontweight="bold", y=0.98)

    # Рендер в bytes
    buf = io.BytesIO()
    plt.savefig(buf, format="png", dpi=130, bbox_inches="tight",
                facecolor=BG, edgecolor="none")
    plt.close(fig)
    buf.seek(0)
    return buf.read()
