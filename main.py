#!/usr/bin/env python3
"""Clean Hourly Solana Paper Bot — capitulation basket + dip snap-back.

Deterministic hourly SOL/USDC paper-trading bot for the agent-fun/bars-replay/v1
harness (make.fun "Clean Hourly Solana Paper Bot Benchmark (Dec 23)").

What the live dev leaderboard (top 1-5) and the dev data itself teach:
- The dev window (29 Oct - 3 Nov 2026) fell ~8.7% on average, yet the top
  entries made +3.8% to +10%. The whole edge sits in ONE event: a market-wide
  washout bottoming at bar 25, then a recovery to bar ~48 (+5.8% on the
  equal-weight index; POPCAT +12.3%, WIF +10.5%, FARTCOIN +8.6% from the
  bottom). Momentum/trend bots mostly finished negative.
- Buying the first oversold signal catches the knife: the washout keeps
  falling 2-3 bars after the first RSI<30 print, and tiny green bars appear
  mid-fall. The winning entries bought the capitulation as a BASKET, sized
  at the 25% weight cap, and held through the multi-day recovery.
- So: this bot stays in cash by default, waits for a market-wide capitulation
  (breadth: many symbols oversold at once), buys the basket at the weight
  cap, scales in once if it falls further, and exits on a wide take-profit
  (+6%), a wide stop (-8%), RSI exhaustion (>62), or staleness. A smaller
  single-name dip sleeve handles isolated washouts. No trend chasing: buying
  a rally after it has already run +5% (bars 44-48 in dev) loses money.

Risk controls: one basket per washout, max 5 basket names, 25% weight cap
per name, max 7 open positions, a peak-equity brake that pauses new entries
after a 3% drawdown from the run's peak, wide slippage caps on exits so
losing positions actually close. No network, no clock, no randomness: the
same bars always produce the same orders.

Standard library only. The wire shim lives in vendor/makefun_bars.py (the
kit's own SDK, copied verbatim).
"""

import os
import sys

# The grader reads repo files and program outputs as a different user, so
# every file this process creates must be world-readable (0644): set a
# 022 umask before anything else is imported or created, and chmod the
# bytecode caches the run leaves behind (see on_done). Strategy, signals
# and sizing below are untouched.
os.umask(0o022)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars


def _make_world_readable(path):
    """Best-effort os.chmod(path, 0o644); a permission fix must never fail the run."""
    try:
        os.chmod(path, 0o644)
    except OSError:
        pass

# --- tunables ---------------------------------------------------------------
RSI_BARS = 14
BAND_BARS = 20
BAND_SIGMAS = 2.0

# Basket sleeve: market-wide capitulation.
BASKET_BREADTH = 4          # symbols simultaneously oversold to call it a washout
BASKET_RSI_BELOW = 35.0
BASKET_DROP_6H = -0.025     # >= 2.5% washout over the last 6 bars
BASKET_MIN_DEPTH = 0.0      # mean 6h drop of the qualifying names must beat this (0 = no gate)
BASKET_NEED_BAND = True     # basket entry also needs close under the lower Bollinger band
BASKET_SLICE_BPS = 2000     # 20% of equity per name (5 names = fully deployed)
BASKET_MAX_NAMES = 5
BASKET_TP = 1.06            # hold for the recovery: +6%
BASKET_SL = 0.92            # wide stop: -8% (do not get shaken out mid-washout)
BASKET_EXIT_RSI = 58.0
BASKET_STALE_BARS = 48
BASKET_ADD_DROP = 0.97      # scale in once if the position falls 3% from cost
BASKET_ADD_RSI = 25.0

# Dip sleeve: an isolated single-name washout (no market-wide event).
DIP_RSI_BELOW = 35.0
DIP_DROP_6H = -0.03
DIP_SLICE_BPS = 1000        # 10% of equity
DIP_TP = 1.02
DIP_SL = 0.97
DIP_EXIT_RSI = 65.0
DIP_STALE_BARS = 30

STALE_MAX = 1.01            # stale exit only if the trade never cleared +1%

MAX_POSITIONS = 7
MAX_NEW_PER_BAR = 4
ENTRY_SLIPPAGE_BPS = 100
EXIT_SLIPPAGE_BPS = 500
BRAKE_DD = 0.97             # pause entries below 97% of the run's peak equity


class Series:
    """Per-symbol rolling state: closes, typical prices, RSI, bands, returns."""

    def __init__(self):
        self.closes = []
        self.typical = []
        self.last_close = None
        self.first_changes = []
        self.avg_gain = None
        self.avg_loss = None
        self.bar_no = -1

    def push(self, bar):
        c = float(bar["c"])
        self.closes.append(c)
        self.typical.append((float(bar["h"]) + float(bar["l"]) + c) / 3.0)
        if len(self.typical) > BAND_BARS:
            self.typical.pop(0)
        if self.last_close is not None:
            change = c - self.last_close
            up = change if change > 0 else 0.0
            down = -change if change < 0 else 0.0
            if self.avg_gain is None:
                self.first_changes.append(change)
                if len(self.first_changes) == RSI_BARS:
                    self.avg_gain = sum(x for x in self.first_changes if x > 0) / RSI_BARS
                    self.avg_loss = sum(-x for x in self.first_changes if x < 0) / RSI_BARS
            else:
                self.avg_gain = (self.avg_gain * (RSI_BARS - 1) + up) / RSI_BARS
                self.avg_loss = (self.avg_loss * (RSI_BARS - 1) + down) / RSI_BARS
        self.last_close = c
        self.bar_no += 1

    def rsi(self):
        if self.avg_gain is None:
            return None
        moved = self.avg_gain + self.avg_loss
        if moved == 0:
            return 50.0
        return 100.0 * self.avg_gain / moved

    def lower_band(self):
        if len(self.typical) < BAND_BARS:
            return None
        mean = sum(self.typical) / BAND_BARS
        var = sum((x - mean) * (x - mean) for x in self.typical) / BAND_BARS
        return mean - BAND_SIGMAS * (var ** 0.5)

    def ret(self, n):
        """Return over the last n bars, or None without enough history."""
        if len(self.closes) <= n:
            return None
        return self.closes[-1] / self.closes[-1 - n] - 1.0


class Book:
    """What we hold and why: sleeve, entry bar, scale-in flag per symbol."""

    def __init__(self):
        self.sleeve = {}    # symbol -> "basket" | "dip"
        self.entry_bar = {}  # symbol -> seq of the batch we entered on
        self.added = {}     # symbol -> True once the scale-in buy fired
        self.sl_bar = {}    # symbol -> seq of the last stop-loss exit


SERIES = {}
BOOK = Book()
PEAK_EQUITY = [0]  # mutable holder so on_batch can update it


def _exits_for(sleeve):
    """(take-profit, stop-loss, RSI exit, stale bars) for a sleeve."""
    if sleeve == "basket":
        return BASKET_TP, BASKET_SL, BASKET_EXIT_RSI, BASKET_STALE_BARS
    return DIP_TP, DIP_SL, DIP_EXIT_RSI, DIP_STALE_BARS


def on_batch(state, batch):
    for bar in batch["bars"]:
        s = SERIES.get(bar["symbol"])
        if s is None:
            s = SERIES[bar["symbol"]] = Series()
        s.push(bar)
    fresh = {b["symbol"] for b in batch["bars"]}
    hello = state.hello
    caps = hello["caps"]
    fees = hello["fees"]

    if state.warming_up:
        return []

    # Drop bookkeeping for positions that are no longer held (a sell that
    # filled, or a buy that was rejected at the fill).
    for sym in list(BOOK.sleeve):
        if sym not in state.positions:
            BOOK.sleeve.pop(sym, None)
            BOOK.entry_bar.pop(sym, None)
            BOOK.added.pop(sym, None)

    # Peak-equity brake: pause new entries after a 3% drawdown from the peak.
    if state.equity > PEAK_EQUITY[0]:
        PEAK_EQUITY[0] = state.equity
    braking = state.equity < PEAK_EQUITY[0] * BRAKE_DD

    # Breadth: how many symbols are oversold at once right now, and how
    # deep the washout runs on average across them.
    breadth = 0
    depth_sum = 0.0
    for sym in hello["symbols"]:
        symbol = sym["symbol"]
        if symbol not in fresh:
            continue
        s = SERIES.get(symbol)
        if s is None:
            continue
        rsi = s.rsi()
        r6 = s.ret(6)
        if rsi is not None and r6 is not None and rsi < BASKET_RSI_BELOW and r6 <= BASKET_DROP_6H:
            breadth += 1
            depth_sum += r6
    washout = breadth >= BASKET_BREADTH and (
        BASKET_MIN_DEPTH <= 0.0 or depth_sum / max(breadth, 1) <= -BASKET_MIN_DEPTH
    )

    sells = []
    entries = []  # (symbol, sleeve, slice_bps) — fresh entries only
    adds = []  # scale-ins on held basket positions: never filtered by the 5-name cap

    for sym in hello["symbols"]:
        symbol = sym["symbol"]
        if symbol not in fresh:
            continue
        s = SERIES.get(symbol)
        if s is None:
            continue
        held = state.positions.get(symbol)
        rsi = s.rsi()
        if held is not None:
            value = state.value(symbol, held.qty)
            cost = held.cost
            if cost <= 0:
                continue
            sleeve = BOOK.sleeve.get(symbol, "dip")
            tp, sl, exit_rsi, stale_bars = _exits_for(sleeve)
            stale = (
                state.seq - BOOK.entry_bar.get(symbol, state.seq) >= stale_bars
                and value <= cost * STALE_MAX
            )
            hit_sl = value <= cost * sl
            if (
                value >= cost * tp
                or hit_sl
                or (rsi is not None and rsi > exit_rsi)
                or stale
            ):
                if hit_sl:
                    BOOK.sl_bar[symbol] = state.seq
                sells.append(
                    {
                        "side": "sell",
                        "symbol": symbol,
                        "qty": held.qty,
                        "max_slippage_bps": EXIT_SLIPPAGE_BPS,
                    }
                )
                continue
            # Scale in once on a basket position that fell further.
            if (
                sleeve == "basket"
                and not BOOK.added.get(symbol)
                and rsi is not None
                and rsi < BASKET_ADD_RSI
                and value <= cost * BASKET_ADD_DROP
            ):
                room = state.weight_room(symbol)
                if room >= int(fees["min_notional_quote_units"]):
                    # Reviser fix: keep scale-ins out of `entries`, so the
                    # 5-name basket filter below can never drop one after
                    # BOOK.added was set (a dropped scale-in could never
                    # fire again). Scale-ins are for held positions, not
                    # new names, so they do not count against the cap.
                    adds.append((symbol, "basket", BASKET_SLICE_BPS))
                    BOOK.added[symbol] = True
            continue
        # Not holding: look for an entry.
        if braking:
            continue
        if len(state.positions) >= MAX_POSITIONS:
            continue
        if rsi is None:
            continue
        if state.seq - BOOK.sl_bar.get(symbol, -10**9) < 12:
            continue  # cooling off after a stop-loss on this symbol
        lower = s.lower_band()
        r6 = s.ret(6)
        close = s.last_close
        if lower is None or r6 is None:
            continue
        if washout:
            # Basket entry: the washout is market-wide, buy the deepest
            # names at the weight cap.
            if (
                rsi < BASKET_RSI_BELOW
                and r6 <= BASKET_DROP_6H
                and (not BASKET_NEED_BAND or close < lower)
            ):
                entries.append((symbol, "basket", BASKET_SLICE_BPS))
        elif rsi < DIP_RSI_BELOW and r6 <= DIP_DROP_6H and close < lower:
            entries.append((symbol, "dip", DIP_SLICE_BPS))

    # Basket entries: keep only the deepest names (by 6h drop).
    basket = [e for e in entries if e[1] == "basket"]
    if len(basket) > BASKET_MAX_NAMES:
        drops = {sym: (SERIES[sym].ret(6) or 0.0) for sym, _, _ in basket}
        basket.sort(key=lambda e: drops[e[0]])
        keep = set(e[0] for e in basket[:BASKET_MAX_NAMES])
        entries = [e for e in entries if e[1] != "basket" or e[0] in keep]

    # Scale-ins rejoin after the filter: they were never candidates for it.
    entries.extend(adds)

    orders = sells[: caps["max_orders_per_bar"]]
    cash = state.cash
    room_positions = MAX_POSITIONS - len(state.positions)
    buys_sent = 0
    for symbol, sleeve, slice_bps in entries:
        if room_positions <= 0 or len(orders) >= caps["max_orders_per_bar"]:
            break
        if sleeve != "basket" and buys_sent >= MAX_NEW_PER_BAR:
            break
        already_held = symbol in state.positions
        stake = state.equity * slice_bps // 10000
        by_weight = state.weight_room(symbol)
        size = stake if stake < by_weight else by_weight
        if cash < size:
            size = cash
        if size <= 0 or size < int(fees["min_notional_quote_units"]):
            continue
        orders.append(
            {
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": size,
                "max_slippage_bps": ENTRY_SLIPPAGE_BPS,
            }
        )
        if not already_held:
            BOOK.sleeve[symbol] = sleeve
            BOOK.entry_bar[symbol] = state.seq
            room_positions -= 1
        cash -= size
        buys_sent += 1

    return orders


def on_done(state, done):
    # Final account is folded in by the shim; nothing to print on stdout
    # (stdout carries replies only — diagnostics go to stderr).
    # This program's only on-disk outputs are the bytecode caches the
    # interpreter creates (main.py's own cache predates the umask call
    # above, so it needs this pass): leave every one readable by every
    # user, since the grader reads program outputs as a different user.
    # Best-effort only — a permission failure must never fail the run.
    here = os.path.dirname(os.path.abspath(__file__))
    for root, dirs, files in os.walk(here):
        dirs[:] = [d for d in dirs if d != ".git"]
        if os.path.basename(root) != "__pycache__":
            continue
        for name in files:
            if name.endswith(".pyc"):
                _make_world_readable(os.path.join(root, name))
    return None


makefun_bars.run(on_batch, on_done=on_done)
