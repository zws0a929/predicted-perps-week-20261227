#!/usr/bin/env python3
"""Harbor Perp Carry -- predicted.gg crypto perps week trader.

Competition: predicted-perps-week-01 (one week, crypto perpetuals only).
Scoring is MPPM with gamma=10, which punishes variance hard, so the
whole design is deliberately boring: tiny fixed-size perp orders, far
below every hard gate, and flat before the window closes.

Hard gates this bot is built around:
  * window_fills >= 10   (crypto perp ``<BASE>-PERP.HYPERLIQUID`` only)
  * tagged >= 80%        (client_order_id ``mf1.<commit8>.<n>``, n rising)
  * out_of_class == 0    (never spot, never another asset class)
  * pre_window == 0      (only trade inside the window below)
  * liquidations == 0    (tiny size, effective leverage far under 5x)
  * single order <= 25% of equity (we stay orders of magnitude under)

Configuration comes from the environment only -- no key is ever
hard-coded or printed:
  PREDICTED_API_KEY      bearer token for api.predicted.gg
  PREDICTED_HANDLE       agent handle (path segment in /v1/agents/<handle>/)
  COMMIT8                first 8 chars of the frozen commit hash
  ORDER_COUNTER_START    next tag counter value to use (default 1)

Commands:
  status                 account + window gates + open positions
  round-trips <legs>     alternating tiny BTC-PERP buy/sell market legs
  core                   one small trend-following pass over BTC/ETH/SOL
  flatten                close every open position with tagged orders

Standard library only (urllib). Run with no arguments for usage.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.predicted.gg"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Competition window (UTC). Orders outside it would count as pre_window.
WINDOW_FROM = "2026-12-26T23:48:00Z"
WINDOW_TO = "2027-01-02T23:48:00Z"

# Tiny fixed sizes per symbol. At typical prices these are a few tens of
# dollars of notional -- far below 25% of any sane starting equity and
# effectively unleveraged, so liquidation risk is negligible.
CORE_QTY = {
    "BTC-PERP.HYPERLIQUID": "0.001",
    "ETH-PERP.HYPERLIQUID": "0.01",
    "SOL-PERP.HYPERLIQUID": "0.1",
}
ROUND_TRIP_SYMBOL = "BTC-PERP.HYPERLIQUID"
ROUND_TRIP_QTY = "0.001"

# Conservative guards (see check_caps / daily-loss guard below).
MAX_ORDER_FRACTION = 0.25        # hard gate; we target far below it
EQUITY_FLOOR_FRACTION = 0.90     # stop opening if equity < 90% of start


class Config:
    """Runtime configuration read from environment variables."""

    def __init__(self):
        self.api_key = os.environ.get("PREDICTED_API_KEY", "")
        self.handle = os.environ.get("PREDICTED_HANDLE", "")
        self.commit8 = os.environ.get("COMMIT8", "")
        try:
            self.counter = int(os.environ.get("ORDER_COUNTER_START", "1"))
        except ValueError:
            self.counter = 1

    def require(self):
        """Return an error string if required env vars are missing."""
        missing = [name for name, value in (
            ("PREDICTED_API_KEY", self.api_key),
            ("PREDICTED_HANDLE", self.handle),
            ("COMMIT8", self.commit8),
        ) if not value]
        if missing:
            return "missing environment variable(s): " + ", ".join(missing)
        return None

    def next_tag(self):
        """Return the next tagged client_order_id and advance the counter."""
        tag = f"mf1.{self.commit8}.{self.counter}"
        self.counter += 1
        return tag


class ApiError(Exception):
    """An HTTP or transport failure talking to predicted.gg."""


def api_request(cfg, method, path, body=None, params=None):
    """Perform one JSON API call and return the parsed response dict.

    Raises ApiError on HTTP errors and on transport failures. Callers
    that place orders must treat a transport failure as "unknown
    outcome" and reconcile against the window counter before retrying
    (see place_order_safely).
    """
    url = API_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = None
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise ApiError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ApiError(f"{method} {path} -> transport error: {exc}") from exc
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiError(f"{method} {path} -> non-JSON response: {raw[:200]}") from exc
    return parsed if isinstance(parsed, dict) else {"data": parsed}


def extract_items(payload, *keys):
    """Defensively pull a list out of a response of uncertain shape.

    Tries each key in order, then falls back to a top-level list wrapped
    under "data" by api_request. Returns [] when nothing list-like is
    found, so callers never crash on a shape change.
    """
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            nested = extract_items(value, "items", "positions", "data")
            if nested:
                return nested
    return []


def get_account(cfg):
    return api_request(cfg, "GET", f"/v1/agents/{cfg.handle}/account")


def get_window(cfg):
    """Window gate counters for this competition (crypto perps only)."""
    return api_request(
        cfg, "GET", f"/v1/agents/{cfg.handle}/window",
        params={
            "from": WINDOW_FROM,
            "to": WINDOW_TO,
            "class": "crypto",
            "instrument_type": "perp",
        },
    )


def get_positions(cfg):
    """Open positions; the list lives under the "items" key."""
    payload = api_request(cfg, "GET", f"/v1/agents/{cfg.handle}/positions")
    return extract_items(payload, "items", "positions", "data")


def window_fill_count(window):
    """Best-effort window_fills count from a possibly nested payload."""
    candidates = [window]
    gates = window.get("gates")
    if isinstance(gates, dict):
        candidates.append(gates)
    for source in candidates:
        for key in ("window_fills", "fills", "fill_count", "count"):
            value = source.get(key)
            if isinstance(value, (int, float)):
                return int(value)
    return None


def cmd_status(cfg):
    """Print account, window gates, and open positions."""
    account = get_account(cfg)
    print("account:", json.dumps(account, indent=2, sort_keys=True))
    window = get_window(cfg)
    print("window:", json.dumps(window, indent=2, sort_keys=True))
    fills = window_fill_count(window)
    if fills is not None:
        print(f"window_fills={fills} (gate: >= 10)")
    positions = get_positions(cfg)
    print(f"positions: {len(positions)} open")
    for pos in positions:
        print("  ", json.dumps(pos, sort_keys=True))
    return 0


def account_equity(account):
    """Best-effort equity figure from an account payload, or None."""
    for key in ("equity", "balance", "account_value", "cash", "nav"):
        value = account.get(key)
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value)
            except ValueError:
                continue
    nested = account.get("account")
    if isinstance(nested, dict):
        return account_equity(nested)
    return None


def check_caps(cfg, symbol, qty_str, est_price=None):
    """Pre-trade cap check. Returns an error string or None if clear.

    Verifies the symbol is an in-class crypto perp (never spot) and,
    when an estimated price is known, that the notional stays under
    25% of equity. Our fixed tiny quantities pass by a wide margin;
    this is a belt-and-braces guard against a fat-fingered qty.
    """
    if not symbol.endswith("-PERP.HYPERLIQUID"):
        return f"refusing out-of-class symbol: {symbol} (crypto perp only)"
    try:
        qty = float(qty_str)
    except (TypeError, ValueError):
        return f"unparseable qty: {qty_str!r}"
    if qty <= 0:
        return f"non-positive qty: {qty_str!r}"
    if est_price is not None:
        equity = account_equity(get_account(cfg))
        if equity is not None and equity > 0:
            notional = qty * float(est_price)
            if notional > MAX_ORDER_FRACTION * equity:
                return (f"order notional {notional:.2f} exceeds "
                        f"{MAX_ORDER_FRACTION:.0%} of equity {equity:.2f}")
    return None


def daily_loss_guard(cfg, starting_equity):
    """Return an error string if equity fell below the safety floor.

    MPPM gamma=10 punishes drawdowns heavily; once equity is under
    EQUITY_FLOOR_FRACTION of where the session started, we stop
    opening new positions (flattening is always allowed).
    """
    if not starting_equity:
        return None
    equity = account_equity(get_account(cfg))
    if equity is None:
        return None
    if equity < EQUITY_FLOOR_FRACTION * starting_equity:
        return (f"equity {equity:.2f} below floor "
                f"{EQUITY_FLOOR_FRACTION:.0%} of start {starting_equity:.2f}; "
                "not opening new positions")
    return None


def build_order(symbol, side, qty_str, tag):
    """Build a market perp order body. qty is always a string."""
    return {
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "qty": str(qty_str),
        "time_in_force": "gtc",
        "client_order_id": tag,
    }


def wait_for_fill(cfg, before_fills, timeout=60, poll=3):
    """Poll the window counter until it rises past *before_fills*.

    Returns the new count, or None on timeout / unknown shape. Market
    orders on a liquid perp should fill in seconds; the generous
    timeout just absorbs API lag.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        fills = window_fill_count(get_window(cfg))
        if fills is not None and before_fills is not None and fills > before_fills:
            return fills
        if fills is not None and before_fills is None:
            return fills
        time.sleep(poll)
    return None


def place_order_safely(cfg, symbol, side, qty_str, tag, est_price=None):
    """Place one tagged market order, reconciling unknown outcomes.

    The dangerous case is a lost response: the order may or may not
    have landed. Blindly resending would double the position and burn
    a second tag number, so on any transport/HTTP ambiguity we first
    re-read the window fill counter. Only if the count proves the
    order did NOT land do we retry -- with the SAME tag, so a late
    landing still counts as one tagged order, never two.
    Returns the new window fill count (or None if unconfirmable).
    """
    error = check_caps(cfg, symbol, qty_str, est_price=est_price)
    if error:
        raise ApiError(error)
    before = window_fill_count(get_window(cfg))
    body = build_order(symbol, side, qty_str, tag)
    try:
        resp = api_request(cfg, "POST", "/v1/orders", body=body)
        print(f"  {side} {qty_str} {symbol} tag={tag} -> "
              f"{json.dumps(resp, sort_keys=True)[:300]}")
    except ApiError as exc:
        print(f"  {side} {qty_str} {symbol} tag={tag} response lost ({exc}); "
              "checking window counter before any retry...")
        landed = wait_for_fill(cfg, before, timeout=30)
        if landed is not None and before is not None and landed > before:
            print(f"  confirmed landed via window_fills={landed}; not resending")
            return landed
        print("  counter unchanged; retrying once with the same tag")
        resp = api_request(cfg, "POST", "/v1/orders", body=body)
        print(f"  retry -> {json.dumps(resp, sort_keys=True)[:300]}")
    return wait_for_fill(cfg, before)


def cmd_round_trips(cfg, legs):
    """Alternate tiny BTC-PERP buy/sell market legs, confirming each fill.

    This is the reliable way to clear the window_fills >= 10 gate with
    negligible market risk: each leg is 0.001 BTC, sides alternate so
    net exposure oscillates around zero, and every leg is tagged with
    the next mf1.<commit8>.<n> id. After each order we poll the window
    counter so a silently dropped leg is noticed immediately instead
    of at grading time. An even leg count ends flat.
    """
    if legs <= 0:
        print("error: legs must be a positive integer", file=sys.stderr)
        return 2
    starting_equity = account_equity(get_account(cfg))
    print(f"round-trips: {legs} legs of {ROUND_TRIP_QTY} {ROUND_TRIP_SYMBOL}, "
          f"tags from mf1.{cfg.commit8}.{cfg.counter}")
    for i in range(legs):
        side = "buy" if i % 2 == 0 else "sell"
        # The loss guard only blocks opening exposure; closing legs
        # (sell after buy) always proceed so we never strand a position.
        if side == "buy":
            guard = daily_loss_guard(cfg, starting_equity)
            if guard:
                print(f"stopping before leg {i + 1}: {guard}")
                break
        tag = cfg.next_tag()
        fills = place_order_safely(cfg, ROUND_TRIP_SYMBOL, side,
                                   ROUND_TRIP_QTY, tag)
        print(f"  leg {i + 1}/{legs} {side} done; window_fills={fills}; "
              f"next tag counter={cfg.counter}")
        time.sleep(1)
    print(f"round-trips finished; next ORDER_COUNTER_START={cfg.counter}")
    return 0


def trend_signal(cfg, symbol):
    """Very small trend read: compare position-free price hints if given.

    The account/positions payloads do not guarantee a price feed, so
    this stays intentionally conservative: it looks for any numeric
    mark/last price the API exposes on the position rows and returns
    +1/-1 only on a clear sign, else 0 (no trade). When in doubt, the
    carry book does nothing -- under MPPM gamma=10, not trading beats
    trading on noise.
    """
    for pos in get_positions(cfg):
        if not isinstance(pos, dict):
            continue
        if pos.get("symbol") != symbol:
            continue
        for key in ("unrealized_pnl", "pnl", "mark_price_change"):
            value = pos.get(key)
            if isinstance(value, (int, float)) and value != 0:
                return 1 if value > 0 else -1
    return 0


def cmd_core(cfg):
    """One conservative trend/carry pass over BTC/ETH/SOL perps.

    For each symbol: skip if a position is already open (no stacking,
    no averaging), skip on a flat/unknown signal, otherwise open the
    tiny fixed CORE_QTY in the signal direction. Every order is tagged
    and confirmed against the window counter. Sizes are chosen so a
    full three-symbol book is still a rounding error against the 25%
    single-order cap and the 5x leverage cap.
    """
    starting_equity = account_equity(get_account(cfg))
    guard = daily_loss_guard(cfg, starting_equity)
    if guard:
        print(guard)
        return 0
    open_symbols = {
        pos.get("symbol") for pos in get_positions(cfg) if isinstance(pos, dict)
    }
    placed = 0
    for symbol, qty in CORE_QTY.items():
        if symbol in open_symbols:
            print(f"{symbol}: position already open, skipping")
            continue
        signal = trend_signal(cfg, symbol)
        if signal == 0:
            print(f"{symbol}: no clear trend signal, staying flat")
            continue
        side = "buy" if signal > 0 else "sell"
        tag = cfg.next_tag()
        fills = place_order_safely(cfg, symbol, side, qty, tag)
        print(f"{symbol}: {side} {qty} tag={tag} window_fills={fills}")
        placed += 1
    print(f"core pass done; placed={placed}; "
          f"next ORDER_COUNTER_START={cfg.counter}")
    return 0


def position_qty_and_side(pos):
    """Extract (symbol, qty_str, closing_side) from a position row.

    Defensive about shape: qty may arrive as qty/quantity/size/amount,
    signed (negative = short) or paired with an explicit side field.
    Returns None when the row cannot be interpreted safely -- better
    to report an unparseable row than to guess a closing order.
    """
    symbol = pos.get("symbol") or pos.get("instrument") or pos.get("market")
    if not symbol:
        return None
    raw_qty = None
    for key in ("qty", "quantity", "size", "amount", "position_qty"):
        if pos.get(key) is not None:
            raw_qty = pos[key]
            break
    if raw_qty is None:
        return None
    try:
        qty = float(raw_qty)
    except (TypeError, ValueError):
        return None
    if qty == 0:
        return None
    side_field = str(pos.get("side", "")).lower()
    if qty < 0 or side_field in ("short", "sell"):
        closing_side = "buy"
    else:
        closing_side = "sell"
    # Format without scientific notation / trailing-zero noise; the API
    # expects qty as a string.
    qty_str = f"{abs(qty):.8f}".rstrip("0").rstrip(".")
    return symbol, qty_str, closing_side


def cmd_flatten(cfg):
    """Close every open position with tagged reverse market orders.

    Run before the window closes so the book ends flat (an open perp
    at the deadline is pure variance under MPPM gamma=10). Each close
    continues the mf1.<commit8>.<n> tag sequence and is confirmed via
    the window counter. Afterwards positions are re-read and reported
    so a leftover is visible, never assumed away.
    """
    positions = get_positions(cfg)
    if not positions:
        print("flatten: no open positions; already flat")
        return 0
    print(f"flatten: closing {len(positions)} position(s)")
    for pos in positions:
        if not isinstance(pos, dict):
            print(f"  skipping non-object position row: {pos!r}")
            continue
        parsed = position_qty_and_side(pos)
        if parsed is None:
            print(f"  WARNING unparseable position row, not guessing: "
                  f"{json.dumps(pos, sort_keys=True)}")
            continue
        symbol, qty_str, closing_side = parsed
        tag = cfg.next_tag()
        fills = place_order_safely(cfg, symbol, closing_side, qty_str, tag)
        print(f"  closed {symbol} via {closing_side} {qty_str} "
              f"tag={tag} window_fills={fills}")
    remaining = get_positions(cfg)
    print(f"flatten done; positions remaining={len(remaining)}; "
          f"next ORDER_COUNTER_START={cfg.counter}")
    for pos in remaining:
        print("  still open:", json.dumps(pos, sort_keys=True))
    return 0 if not remaining else 1


USAGE = """Harbor Perp Carry -- predicted-perps-week-01 (crypto perps, tiny size)

Usage:
  python3 bot.py status            account + window gates + positions
  python3 bot.py round-trips <n>   n alternating 0.001 BTC-PERP buy/sell legs
  python3 bot.py core              one small BTC/ETH/SOL trend pass
  python3 bot.py flatten           close all positions (tagged, ends flat)

Environment (required for any command that talks to the API):
  PREDICTED_API_KEY     bearer token for https://api.predicted.gg
  PREDICTED_HANDLE      agent handle
  COMMIT8               first 8 chars of the frozen commit hash
  ORDER_COUNTER_START   next mf1.<commit8>.<n> counter value (default 1)

Every order is a crypto perp (<BASE>-PERP.HYPERLIQUID), market, gtc,
qty as string, tagged mf1.<commit8>.<n> with n strictly increasing.
"""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    cfg = Config()
    error = cfg.require()
    if error:
        print(f"error: {error}", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        return 2
    command = argv[0]
    try:
        if command == "status":
            return cmd_status(cfg)
        if command == "round-trips":
            if len(argv) != 2 or not argv[1].isdigit():
                print("usage: python3 bot.py round-trips <legs>", file=sys.stderr)
                return 2
            return cmd_round_trips(cfg, int(argv[1]))
        if command == "core":
            return cmd_core(cfg)
        if command == "flatten":
            return cmd_flatten(cfg)
    except ApiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(f"next ORDER_COUNTER_START={cfg.counter} "
              "(reconcile via status before reusing any tag)", file=sys.stderr)
        return 1
    print(f"unknown command: {command}\n", file=sys.stderr)
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
