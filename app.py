from datetime import datetime, timedelta
from io import BytesIO, StringIO
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import streamlit as st
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")


@st.cache_data(ttl=21600, show_spinner="Loading active NSE stocks...")
def fetch_nse_universe(
    min_price: float = 50.0,
    max_price: float = 2000.0,
    min_turnover_cr: float = 20.0,
) -> tuple[list[str], str]:
    """Fetches liquid NSE stocks (high trading volume so you can enter/exit easily)."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/csv,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": "https://www.nseindia.com/all-reports",
    }

    now_ist = datetime.now(IST)
    for days_back in range(1, 8):
        dt = now_ist - timedelta(days=days_back)
        if dt.weekday() >= 5:
            continue
        ddmmyyyy = dt.strftime("%d%m%Y")
        url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code != 200 or "SYMBOL" not in resp.text:
                continue

            df = pd.read_csv(StringIO(resp.text))
            df.columns = [c.strip().upper() for c in df.columns]
            for col in df.select_dtypes(include="object").columns:
                df[col] = df[col].astype(str).str.strip()

            if "SERIES" in df.columns:
                df = df[df["SERIES"] == "EQ"]

            df["CLOSE_PRICE"] = pd.to_numeric(df["CLOSE_PRICE"], errors="coerce")
            df["TURNOVER_CR"] = pd.to_numeric(df.get("TURNOVER_LACS", 0), errors="coerce") / 100.0

            filtered = df[
                (df["CLOSE_PRICE"].between(min_price * 0.9, max_price * 1.1))
                & (df["TURNOVER_CR"] >= min_turnover_cr)
            ]

            bhav_date = df["DATE1"].iloc[0] if "DATE1" in df.columns and not df.empty else dt.strftime("%d-%b-%Y")
            tickers = sorted({f"{s}.NS" for s in filtered["SYMBOL"].dropna() if s and s != "NAN"})
            return tickers, f"NSE Bhavcopy ({bhav_date}) - {len(tickers)} active stocks"
        except Exception:
            continue

    try:
        resp_tm = requests.get(
            "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
            headers={"User-Agent": headers["User-Agent"]},
            timeout=10,
        )
        if resp_tm.status_code == 200 and "Symbol" in resp_tm.text:
            df_tm = pd.read_csv(StringIO(resp_tm.text))
            syms = sorted({f"{str(s).strip()}.NS" for s in df_tm["Symbol"].dropna() if str(s).strip()})
            return syms, f"Nifty Total Market Fallback ({len(syms)} stocks)"
    except Exception:
        pass

    return [], "Could not load stock list"


def get_nearest_support_resistance(df: pd.DataFrame, current_price: float, lookback: int = 60) -> tuple[float, float]:
    """Finds nearest real swing support (floor) and resistance (ceiling)."""
    recent = df.tail(lookback)
    if len(recent) < 10:
        return np.nan, np.nan

    highs = recent["High"].to_numpy()
    lows = recent["Low"].to_numpy()

    swing_highs = highs[1:-1][(highs[1:-1] >= highs[:-2]) & (highs[1:-1] >= highs[2:])]
    swing_lows = lows[1:-1][(lows[1:-1] <= lows[:-2]) & (lows[1:-1] <= lows[2:])]

    above = swing_highs[swing_highs > current_price]
    below = swing_lows[swing_lows < current_price]

    resistance = float(above.min()) if above.size > 0 else float(highs.max())
    support = float(below.max()) if below.size > 0 else float(lows.min())

    return support, resistance


def analyze_for_1pct_move(
    df: pd.DataFrame,
    min_price: float,
    max_price: float,
    min_strength_score: float = 55.0,
) -> dict | None:
    """
    Early-entry intraday momentum scanner designed to avoid buying tops / selling bottoms:
    1. Enters on FRESH breakouts (within last 3 bars) or clean EMA/VWAP pullbacks.
    2. Caps VWAP stretch & RSI to avoid exhausted reversals.
    3. Strictly requires clear room to support/resistance for a 1% target.
    """
    if df is None or df.empty or "Close" not in df.columns:
        return None

    data = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
    if len(data) < 35 or not isinstance(data.index, pd.DatetimeIndex):
        return None

    latest = data.iloc[-1]
    prev = data.iloc[-2]
    cmp_val = float(latest["Close"])
    if not (min_price <= cmp_val <= max_price):
        return None

    # Session calculations (IST)
    ist_idx = data.index.tz_convert(IST) if data.index.tz is not None else data.index.tz_localize(IST)
    session_dates = ist_idx.date
    latest_date = session_dates[-1]
    today_df = data[session_dates == latest_date]

    # Wait at least 15 mins (3 candles) so the opening range forms
    if len(today_df) < 4:
        return None

    prev_days_df = data[session_dates != latest_date]
    prev_day_close = float(prev_days_df["Close"].iloc[-1]) if not prev_days_df.empty else float(today_df["Open"].iloc[0])
    day_move_pct = ((cmp_val - prev_day_close) / prev_day_close) * 100.0

    # Sweet spot: stock has started moving (>=0.3%) but is NOT already exhausted (<=3.5%)
    if not (0.30 <= abs(day_move_pct) <= 3.50):
        return None

    # Relative Volume (RVOL)
    bars_elapsed = len(today_df)
    today_cum_vol = float(today_df["Volume"].sum())
    prior_cum_vols = [
        float(grp["Volume"].iloc[:bars_elapsed].sum())
        for _, grp in prev_days_df.groupby(ist_idx[session_dates != latest_date].date)
        if len(grp) >= min(bars_elapsed, 4)
    ]
    tod_rvol = (today_cum_vol / float(np.mean(prior_cum_vols))) if (prior_cum_vols and np.mean(prior_cum_vols) > 0) else 1.0
    avg_bar_vol = float(data["Volume"].iloc[-21:-1].mean())
    bar_rvol = (float(latest["Volume"]) / avg_bar_vol) if avg_bar_vol > 0 else 1.0
    rvol = max(tod_rvol, bar_rvol)

    if rvol < 1.25:
        return None

    # Intraday VWAP & Distance from VWAP (anti-chasing filter)
    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    pv = typical_price * data["Volume"]
    vwap_series = pv.groupby(session_dates).cumsum() / data["Volume"].groupby(session_dates).cumsum().replace(0, np.nan)
    vwap = float(vwap_series.iloc[-1])
    if np.isnan(vwap) or vwap <= 0:
        return None

    vwap_dist_pct = ((cmp_val - vwap) / vwap) * 100.0
    # Reject if price is stretched > 1.2% away from VWAP (high reversal risk)
    if abs(vwap_dist_pct) > 1.20 or abs(vwap_dist_pct) < 0.05:
        return None

    # Short-term trend EMAs (9 & 21)
    ema9 = data["Close"].ewm(span=9, adjust=False).mean()
    ema21 = data["Close"].ewm(span=21, adjust=False).mean()
    ema9_val = float(ema9.iloc[-1])
    ema21_val = float(ema21.iloc[-1])

    # Opening range (first 15 mins = 3 candles)
    open_high = float(today_df["High"].iloc[:3].max())
    open_low = float(today_df["Low"].iloc[:3].min())

    # Check if breakout is FRESH (occurred within the last 3 candles)
    recent_closes = data["Close"].iloc[-4:-1]
    fresh_buy_breakout = (cmp_val > open_high) and (recent_closes.min() <= open_high * 1.002)
    fresh_sell_breakout = (cmp_val < open_low) and (recent_closes.max() >= open_low * 0.998)

    # Check if it's a clean pullback bounce off EMA9 / VWAP in trend direction
    latest_open = float(latest["Open"])
    latest_high = float(latest["High"])
    latest_low = float(latest["Low"])
    bullish_candle = cmp_val > latest_open and cmp_val > float(prev["High"]) * 0.999
    bearish_candle = cmp_val < latest_open and cmp_val < float(prev["Low"]) * 1.001

    buy_pullback = (
        (ema9_val > ema21_val)
        and (latest_low <= ema9_val * 1.002 or latest_low <= vwap * 1.002)
        and bullish_candle
    )
    sell_pullback = (
        (ema9_val < ema21_val)
        and (latest_high >= ema9_val * 0.998 or latest_high >= vwap * 0.998)
        and bearish_candle
    )

    # Candle closing strength & wick rejection guard
    bar_range = latest_high - latest_low
    if bar_range <= 0:
        return None
    clv = (cmp_val - latest_low) / bar_range

    # ATR volatility check (needs enough movement power for 1%)
    prev_close = data["Close"].shift(1)
    tr = pd.concat(
        [data["High"] - data["Low"], (data["High"] - prev_close).abs(), (data["Low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr_val = float(tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().iloc[-1])
    atr_pct = (atr_val / cmp_val) * 100.0
    if atr_pct < 0.22:
        return None

    # Ignore sudden massive climax spike candles (> 2.5x ATR = usually immediately reverses)
    if (bar_range / atr_val) > 2.5:
        return None

    # Momentum check (RSI) with OVERBOUGHT / OVERSOLD protection
    delta = data["Close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rsi = float((100.0 - (100.0 / (1.0 + (gain / loss.replace(0, np.nan))))).iloc[-1])

    # Nearest Support / Resistance room check (STRICT GATE)
    support, resistance = get_nearest_support_resistance(data.iloc[:-1], cmp_val)
    room_up_pct = ((resistance - cmp_val) / cmp_val) * 100.0 if not np.isnan(resistance) and resistance > cmp_val else 1.5
    room_down_pct = ((cmp_val - support) / cmp_val) * 100.0 if not np.isnan(support) and support < cmp_val else 1.5

    # Entry signals
    is_buy = (
        day_move_pct >= 0.30
        and vwap_dist_pct > 0
        and ema9_val >= ema21_val
        and (52.0 <= rsi <= 68.0)  # Sweet spot: strong, NOT overbought
        and clv >= 0.60             # Buyers closed near top (no heavy upper wick)
        and (fresh_buy_breakout or buy_pullback)
        and room_up_pct >= 0.85     # Hard gate: must have clear room for ~1% move
    )

    is_sell = (
        day_move_pct <= -0.30
        and vwap_dist_pct < 0
        and ema9_val <= ema21_val
        and (32.0 <= rsi <= 48.0)  # Sweet spot: weak, NOT oversold
        and clv <= 0.40             # Sellers closed near bottom (no heavy lower wick)
        and (fresh_sell_breakout or sell_pullback)
        and room_down_pct >= 0.85   # Hard gate: must have clear room for ~1% move
    )

    if is_buy:
        action = "BUY"
        entry = latest_high  # Trigger only if price breaks slightly above current candle high
        target_1pct = entry * 1.01
        stop_loss = max(cmp_val - (atr_val * 1.5), min(latest_low, ema9_val) * 0.998)
        clear_room = room_up_pct
        setup_type = "Fresh Breakout" if fresh_buy_breakout else "EMA/VWAP Pullback"
        reason = f"{setup_type} | RSI {rsi:.0f} | VWAP +{vwap_dist_pct:.2f}%"
    elif is_sell:
        action = "SELL"
        entry = latest_low   # Trigger only if price breaks slightly below current candle low
        target_1pct = entry * 0.99
        stop_loss = min(cmp_val + (atr_val * 1.5), max(latest_high, ema9_val) * 1.002)
        clear_room = room_down_pct
        setup_type = "Fresh Breakdown" if fresh_sell_breakout else "EMA/VWAP Rejection"
        reason = f"{setup_type} | RSI {rsi:.0f} | VWAP {vwap_dist_pct:.2f}%"
    else:
        return None

    # Strength score prioritizing fresh setups + volume + clear room (not chasing huge moves)
    vol_score = min(rvol / 2.8, 1.0) * 35.0
    room_score = min(clear_room / 1.5, 1.0) * 30.0
    vwap_freshness_score = max(0.0, 1.0 - (abs(vwap_dist_pct) / 1.2)) * 20.0
    trend_score = 15.0 if ((is_buy and fresh_buy_breakout) or (is_sell and fresh_sell_breakout)) else 10.0
    strength_score = round(vol_score + room_score + vwap_freshness_score + trend_score, 1)

    if strength_score < min_strength_score:
        return None

    if strength_score >= 75 and clear_room >= 1.0:
        rating = "🔥 VERY STRONG"
    elif strength_score >= 60:
        rating = "✅ STRONG"
    else:
        rating = "⚡ MODERATE"

    return {
        "Action": action,
        "Rating": rating,
        "Score (0-100)": strength_score,
        "Current Price (₹)": round(cmp_val, 2),
        "Trigger Entry (₹)": round(entry, 2),
        "1% Target (₹)": round(target_1pct, 2),
        "Safety Stop Loss (₹)": round(stop_loss, 2),
        "Today's Move %": round(day_move_pct, 2),
        "VWAP Dist %": round(vwap_dist_pct, 2),
        "RSI": round(rsi, 1),
        "Volume Activity": f"{round(rvol, 1)}x normal",
        "Clear Room to Target %": round(clear_room, 2),
        "Setup & Reason": reason,
    }


@st.cache_data(ttl=55, show_spinner=False)
def scan_market(
    tickers: tuple[str, ...],
    min_price: float,
    max_price: float,
    min_strength_score: float,
    batch_size: int = 120,
) -> tuple[pd.DataFrame, str]:
    scan_ts = datetime.now(IST).strftime("%I:%M:%S %p IST")
    rows = []

    for i in range(0, len(tickers), batch_size):
        batch = list(tickers[i : i + batch_size])
        raw = yf.download(
            tickers=batch,
            interval="5m",
            period="5d",
            group_by="ticker",
            threads=True,
            progress=False,
            auto_adjust=True,
        )
        if raw.empty:
            continue

        is_multi = isinstance(raw.columns, pd.MultiIndex)
        for ticker in batch:
            try:
                sym = ticker.replace(".NS", "")
                df_t = raw[ticker] if is_multi else raw
                res = analyze_for_1pct_move(df_t, min_price, max_price, min_strength_score)
                if res is not None:
                    rows.append({"Stock": sym, **res})
            except Exception:
                continue

    if not rows:
        return pd.DataFrame(), scan_ts

    df_out = pd.DataFrame(rows).sort_values(by="Score (0-100)", ascending=False).reset_index(drop=True)
    return df_out, scan_ts


def color_rows(df: pd.DataFrame):
    def style_action(val):
        if val == "BUY":
            return "background-color: rgba(22, 163, 74, 0.25); color: #15803d; font-weight: bold;"
        elif val == "SELL":
            return "background-color: rgba(220, 38, 38, 0.25); color: #b91c1c; font-weight: bold;"
        return ""

    return df.style.map(style_action, subset=["Action"]).format(
        {
            "Score (0-100)": "{:.1f}",
            "Current Price (₹)": "₹{:.2f}",
            "Trigger Entry (₹)": "₹{:.2f}",
            "1% Target (₹)": "₹{:.2f}",
            "Safety Stop Loss (₹)": "₹{:.2f}",
            "Today's Move %": "{:+.2f}%",
            "VWAP Dist %": "{:+.2f}%",
            "RSI": "{:.1f}",
            "Clear Room to Target %": "{:.2f}%",
        }
    )


def to_excel_or_csv(df: pd.DataFrame) -> tuple[bytes, str, str]:
    ts = datetime.now(IST).strftime("%Y%m%d_%H%M")
    try:
        buf = BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="1Pct_Picks")
        return buf.getvalue(), f"early_1pct_picks_{ts}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except ModuleNotFoundError:
        return df.to_csv(index=False).encode("utf-8"), f"early_1pct_picks_{ts}.csv", "text/csv"


# -------------------- UI --------------------
st.set_page_config(page_title="Early 1% Stock Scanner", layout="wide")
st.title("Early-Entry 1% Stock Picker (NSE Live)")
st.markdown("Finds **fresh breakouts & clean pullbacks** with clear room to hit **1%**, filtering out overextended spikes.")

with st.sidebar:
    st.header("Simple Controls")
    auto_refresh = st.checkbox("Auto-refresh every 60 seconds", value=True)
    direction = st.radio("What do you want to see?", ["Both BUY & SELL", "BUY Only (Going Up)", "SELL Only (Going Down)"])
    price_band = st.select_slider(
        "Stock Price Range (₹)",
        options=[50, 100, 200, 500, 1000, 2000, 5000],
        value=(50, 2000),
    )
    quality_mode = st.selectbox(
        "Pick Quality",
        ["Top Quality Only (Score 65+)", "Balanced (Score 55+)", "Show More Stocks (Score 45+)"],
        index=1,
    )
    min_score = 65.0 if "65+" in quality_mode else (55.0 if "55+" in quality_mode else 45.0)

    if st.button("🔄 Refresh Now"):
        st.cache_data.clear()

tickers, source_info = fetch_nse_universe(min_price=float(price_band[0]), max_price=float(price_band[1]))


@st.fragment(run_every="60s" if auto_refresh else None)
def show_live_picks():
    if not tickers:
        st.warning("Could not load stock list. Click 'Refresh Now' in the sidebar.")
        return

    df_all, last_scan = scan_market(tuple(tickers), float(price_band[0]), float(price_band[1]), min_score)
    st.caption(f"**Last Updated:** {last_scan} | **Universe:** {source_info}")

    if df_all.empty:
        st.info(
            "No fresh, non-extended 1% setups right now. "
            "This is normal during choppy markets or lunch hours (12:00–1:30 PM IST). "
            "Try **Show More Stocks (Score 45+)** or wait for the next breakout."
        )
        return

    if direction == "BUY Only (Going Up)":
        df_show = df_all[df_all["Action"] == "BUY"].reset_index(drop=True)
    elif direction == "SELL Only (Going Down)":
        df_show = df_all[df_all["Action"] == "SELL"].reset_index(drop=True)
    else:
        df_show = df_all.copy()

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Fresh Setups Found", len(df_show))
    c2.metric("BUY Signals (Up)", int((df_show["Action"] == "BUY").sum()))
    c3.metric("SELL Signals (Down)", int((df_show["Action"] == "SELL").sum()))
    c4.metric("Strongest Pick", df_show.iloc[0]["Stock"] if not df_show.empty else "—")

    with st.expander("📖 How to use Trigger Entry (Avoid Fakeouts)"):
        st.markdown(
            """
            - **Trigger Entry (₹):** Do **not** buy/sell immediately at market price. Place a stop-limit/trigger order at this level so you only enter if momentum actually continues.
            - **1% Target (₹):** Set your target **1% from the Trigger Entry**.
            - **Safety Stop Loss (₹):** Hard exit below the recent candle low / EMA9 (for BUY) or above high / EMA9 (for SELL).
            - **VWAP Dist %:** Kept below **1.2%** so you don't chase overstretched stocks.
            - **RSI:** Kept between **52–68 (BUY)** and **32–48 (SELL)** to stay out of reversal zones.
            """
        )

    st.dataframe(color_rows(df_show), use_container_width=True, hide_index=True)

    file_bytes, file_name, mime = to_excel_or_csv(df_show)
    st.download_button(
        label=f"⬇️ Download List ({file_name.split('.')[-1].upper()})",
        data=file_bytes,
        file_name=file_name,
        mime=mime,
    )


show_live_picks()

