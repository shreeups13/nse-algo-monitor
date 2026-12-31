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
    min_turnover_cr: float = 30.0,
) -> tuple[list[str], str]:
    """Fetches liquid NSE stocks with strong daily turnover for fast execution."""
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
            return tickers, f"NSE Bhavcopy ({bhav_date}) - {len(tickers)} liquid stocks"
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


@st.cache_data(ttl=55, show_spinner=False)
def get_nifty_regime() -> tuple[str, float, float]:
    """Checks live Nifty 50 (^NSEI) direction so you never trade against the market."""
    try:
        n = yf.download("^NSEI", interval="5m", period="5d", progress=False, auto_adjust=True)
        if n.empty or len(n) < 25:
            return "NEUTRAL", 0.0, 0.0
        if isinstance(n.columns, pd.MultiIndex):
            n.columns = n.columns.get_level_values(0)
        n = n.dropna(subset=["Close"])
        ist_idx = n.index.tz_convert(IST) if n.index.tz is not None else n.index.tz_localize(IST)
        today_n = n[ist_idx.date == ist_idx.date[-1]]
        prev_n = n[ist_idx.date != ist_idx.date[-1]]
        if today_n.empty:
            return "NEUTRAL", 0.0, 0.0

        cmp_n = float(n["Close"].iloc[-1])
        prev_close_n = float(prev_n["Close"].iloc[-1]) if not prev_n.empty else float(today_n["Open"].iloc[0])
        day_pct = ((cmp_n - prev_close_n) / prev_close_n) * 100.0

        ema9 = float(n["Close"].ewm(span=9, adjust=False).mean().iloc[-1])
        ema21 = float(n["Close"].ewm(span=21, adjust=False).mean().iloc[-1])
        move_20m = ((cmp_n - float(n["Close"].iloc[-5])) / float(n["Close"].iloc[-5])) * 100.0

        if day_pct >= 0.15 and ema9 > ema21 and move_20m >= -0.05:
            return "BULLISH", round(cmp_n, 1), round(day_pct, 2)
        elif day_pct <= -0.15 and ema9 < ema21 and move_20m <= 0.05:
            return "BEARISH", round(cmp_n, 1), round(day_pct, 2)
        return "SIDEWAYS", round(cmp_n, 1), round(day_pct, 2)
    except Exception:
        return "NEUTRAL", 0.0, 0.0


def get_nearest_support_resistance(df: pd.DataFrame, current_price: float, lookback: int = 50) -> tuple[float, float]:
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


def analyze_fast_1pct(
    df: pd.DataFrame,
    min_price: float,
    max_price: float,
    nifty_regime: str,
    follow_nifty: bool = True,
    min_atr_pct: float = 0.40,
) -> dict | None:
    """
    Finds FAST-MOVING stocks capable of hitting 1% within ~20-30 minutes:
    - High ATR% (>= 0.40% per 5m candle) so slow grinders are completely removed.
    - Strong sudden volume surge (RVOL >= 1.8x).
    - Accelerating right now (last 15m move >= 0.35%).
    - Aligned with live Nifty 50 direction.
    - Hard clear room >= 0.90% before hitting resistance/support.
    """
    if df is None or df.empty or "Close" not in df.columns:
        return None

    data = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
    if len(data) < 35 or not isinstance(data.index, pd.DatetimeIndex):
        return None

    latest = data.iloc[-1]
    cmp_val = float(latest["Close"])
    if not (min_price <= cmp_val <= max_price):
        return None

    ist_idx = data.index.tz_convert(IST) if data.index.tz is not None else data.index.tz_localize(IST)
    session_dates = ist_idx.date
    latest_date = session_dates[-1]
    today_df = data[session_dates == latest_date]
    if len(today_df) < 4:
        return None

    prev_days_df = data[session_dates != latest_date]
    prev_day_close = float(prev_days_df["Close"].iloc[-1]) if not prev_days_df.empty else float(today_df["Open"].iloc[0])
    day_move_pct = ((cmp_val - prev_day_close) / prev_day_close) * 100.0

    # Ignore dead stocks (<0.5%) and already-exhausted rockets (>4.5%)
    if not (0.50 <= abs(day_move_pct) <= 4.50):
        return None

    # 1. VOLATILITY SPEED CHECK (the key fix for slow trades)
    prev_close = data["Close"].shift(1)
    tr = pd.concat(
        [data["High"] - data["Low"], (data["High"] - prev_close).abs(), (data["Low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr_val = float(tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().iloc[-1])
    atr_pct = (atr_val / cmp_val) * 100.0
    if atr_pct < min_atr_pct:
        return None

    # Estimated bars needed to travel 1% at current candle speed
    est_mins_to_1pct = int(round((1.0 / (atr_pct * 0.85)) * 5))
    est_mins_to_1pct = max(10, min(est_mins_to_1pct, 45))

    # 2. SHORT-TERM ACCELERATION (last 3 candles = 15 mins)
    close_3_ago = float(data["Close"].iloc[-4])
    if close_3_ago <= 0:
        return None
    speed_15m_pct = ((cmp_val - close_3_ago) / close_3_ago) * 100.0
    if abs(speed_15m_pct) < 0.35:
        return None

    # 3. VOLUME SURGE CHECK (real institutional/momentum push)
    avg_bar_vol = float(data["Volume"].iloc[-21:-1].mean())
    bar_rvol = (float(latest["Volume"]) / avg_bar_vol) if avg_bar_vol > 0 else 1.0
    bars_elapsed = len(today_df)
    today_cum_vol = float(today_df["Volume"].sum())
    prior_cum_vols = [
        float(grp["Volume"].iloc[:bars_elapsed].sum())
        for _, grp in prev_days_df.groupby(ist_idx[session_dates != latest_date].date)
        if len(grp) >= min(bars_elapsed, 4)
    ]
    tod_rvol = (today_cum_vol / float(np.mean(prior_cum_vols))) if (prior_cum_vols and np.mean(prior_cum_vols) > 0) else 1.0
    rvol = max(bar_rvol, tod_rvol)
    if rvol < 1.8:
        return None

    # 4. VWAP & ANTI-STRETCH CHECK
    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    pv = typical_price * data["Volume"]
    vwap_series = pv.groupby(session_dates).cumsum() / data["Volume"].groupby(session_dates).cumsum().replace(0, np.nan)
    vwap = float(vwap_series.iloc[-1])
    if np.isnan(vwap) or vwap <= 0:
        return None
    vwap_dist_pct = ((cmp_val - vwap) / vwap) * 100.0
    if abs(vwap_dist_pct) > 1.80:  # Don't buy extreme tops / sell extreme bottoms
        return None

    # 5. EMA ALIGNMENT & CANDLE CONTROL
    ema9 = float(data["Close"].ewm(span=9, adjust=False).mean().iloc[-1])
    ema21 = float(data["Close"].ewm(span=21, adjust=False).mean().iloc[-1])
    latest_high = float(latest["High"])
    latest_low = float(latest["Low"])
    bar_range = latest_high - latest_low
    if bar_range <= 0:
        return None
    clv = (cmp_val - latest_low) / bar_range

    # 6. RSI MOMENTUM ZONE (strong, not exhausted)
    delta = data["Close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rsi = float((100.0 - (100.0 / (1.0 + (gain / loss.replace(0, np.nan))))).iloc[-1])

    # 7. CLEAR ROOM CHECK
    support, resistance = get_nearest_support_resistance(data.iloc[:-1], cmp_val)
    room_up_pct = ((resistance - cmp_val) / cmp_val) * 100.0 if not np.isnan(resistance) and resistance > cmp_val else 1.5
    room_down_pct = ((cmp_val - support) / cmp_val) * 100.0 if not np.isnan(support) and support < cmp_val else 1.5

    is_buy = (
        speed_15m_pct >= 0.35
        and day_move_pct >= 0.50
        and cmp_val > vwap
        and ema9 > ema21
        and clv >= 0.65
        and (55.0 <= rsi <= 72.0)
        and room_up_pct >= 0.90
    )
    is_sell = (
        speed_15m_pct <= -0.35
        and day_move_pct <= -0.50
        and cmp_val < vwap
        and ema9 < ema21
        and clv <= 0.35
        and (28.0 <= rsi <= 45.0)
        and room_down_pct >= 0.90
    )

    # Apply live Nifty 50 filter
    if follow_nifty:
        if nifty_regime == "BULLISH" and is_sell:
            return None
        if nifty_regime == "BEARISH" and is_buy:
            return None

    if is_buy:
        action = "BUY"
        entry = latest_high
        target_1pct = entry * 1.01
        stop_loss = entry * 0.994  # Tight 0.6% max stop loss
        clear_room = room_up_pct
    elif is_sell:
        action = "SELL"
        entry = latest_low
        target_1pct = entry * 0.99
        stop_loss = entry * 1.006  # Tight 0.6% max stop loss
        clear_room = room_down_pct
    else:
        return None

    # Speed Score (0-100): heavily rewards high ATR% + volume surge + 15m acceleration
    speed_score = round(
        min(atr_pct / 0.8, 1.0) * 35.0
        + min(rvol / 3.5, 1.0) * 35.0
        + min(abs(speed_15m_pct) / 1.0, 1.0) * 30.0,
        1,
    )

    return {
        "Action": action,
        "Speed Score": speed_score,
        "Est. Time to 1%": f"~{est_mins_to_1pct} min",
        "Current Price (₹)": round(cmp_val, 2),
        "Trigger Entry (₹)": round(entry, 2),
        "1% Target (₹)": round(target_1pct, 2),
        "Stop Loss (0.6%)": round(stop_loss, 2),
        "15m Speed %": round(speed_15m_pct, 2),
        "ATR% (5m)": round(atr_pct, 2),
        "Volume": f"{round(rvol, 1)}x normal",
        "Clear Room %": round(clear_room, 2),
    }


@st.cache_data(ttl=55, show_spinner=False)
def scan_market(
    tickers: tuple[str, ...],
    min_price: float,
    max_price: float,
    nifty_regime: str,
    follow_nifty: bool,
    min_atr_pct: float,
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
                res = analyze_fast_1pct(df_t, min_price, max_price, nifty_regime, follow_nifty, min_atr_pct)
                if res is not None:
                    rows.append({"Stock": sym, **res})
            except Exception:
                continue

    if not rows:
        return pd.DataFrame(), scan_ts

    # Show only the TOP 5 fastest setups so you never overtrade 10 stocks at once
    df_out = pd.DataFrame(rows).sort_values(by="Speed Score", ascending=False).head(5).reset_index(drop=True)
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
            "Speed Score": "{:.1f}",
            "Current Price (₹)": "₹{:.2f}",
            "Trigger Entry (₹)": "₹{:.2f}",
            "1% Target (₹)": "₹{:.2f}",
            "Stop Loss (0.6%)": "₹{:.2f}",
            "15m Speed %": "{:+.2f}%",
            "ATR% (5m)": "{:.2f}%",
            "Clear Room %": "{:.2f}%",
        }
    )


def to_excel_or_csv(df: pd.DataFrame) -> tuple[bytes, str, str]:
    ts = datetime.now(IST).strftime("%Y%m%d_%H%M")
    try:
        buf = BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Fast_1Pct_Picks")
        return buf.getvalue(), f"fast_1pct_picks_{ts}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except ModuleNotFoundError:
        return df.to_csv(index=False).encode("utf-8"), f"fast_1pct_picks_{ts}.csv", "text/csv"


# -------------------- UI --------------------
st.set_page_config(page_title="Fast 1% Momentum Scanner", layout="wide")
st.title("Fast 1% Momentum Scanner (Top 5 High-Speed Picks)")
st.markdown("Only shows **high-velocity stocks** aligned with **Nifty 50** that can hit **1% fast** — slow grinders are blocked.")

with st.sidebar:
    st.header("Scanner Controls")
    auto_refresh = st.checkbox("Auto-refresh every 60 seconds", value=True)
    follow_nifty = st.checkbox("Only trade WITH Nifty 50 direction", value=True)
    min_atr_pct = st.slider("Min Speed (5m ATR%)", min_value=0.25, max_value=0.80, value=0.40, step=0.05)
    price_band = st.select_slider(
        "Stock Price Range (₹)",
        options=[50, 100, 200, 500, 1000, 2000, 5000],
        value=(50, 2000),
    )
    if st.button("🔄 Refresh Now"):
        st.cache_data.clear()

tickers, source_info = fetch_nse_universe(min_price=float(price_band[0]), max_price=float(price_band[1]))


@st.fragment(run_every="60s" if auto_refresh else None)
def show_live_picks():
    regime, nifty_price, nifty_pct = get_nifty_regime()
    c_n1, c_n2, c_n3 = st.columns(3)
    c_n1.metric("Nifty 50 Live", f"{nifty_price}", f"{nifty_pct:+.2f}%")
    c_n2.metric("Market Regime", regime)
    c_n3.metric("Max Concurrent Trades", "2–3 max")

    if regime == "SIDEWAYS":
        st.warning("Nifty 50 is moving sideways right now — fast 1% moves are less reliable. Wait for a clear Nifty trend.")

    if not tickers:
        st.warning("Could not load stock list. Click 'Refresh Now'.")
        return

    df_show, last_scan = scan_market(tuple(tickers), float(price_band[0]), float(price_band[1]), regime, follow_nifty, min_atr_pct)
    st.caption(f"**Last Updated:** {last_scan} | **Universe:** {source_info}")

    if df_show.empty:
        st.info(
            "No high-speed 1% setups right now. That is a GOOD thing — it keeps you out of slow, losing trades. "
            "If you want slightly slower candidates, lower **Min Speed (5m ATR%)** to `0.35` in the sidebar."
        )
        return

    st.dataframe(color_rows(df_show), use_container_width=True, hide_index=True)

    with st.expander("⏱️ Fast 1% Rules (To Avoid Getting Stuck)"):
        st.markdown(
            """
            - **Never hold 10 stocks at once.** Pick only the top **1–2** rows with the highest `Speed Score`.
            - **Trigger Entry (₹):** Enter only if price actually crosses this level on your broker's live chart.
            - **Time-Stop:** If the trade hasn't moved **+0.5%** within the `Est. Time to 1%` window, exit it so capital stays free.
            - **Stop Loss (0.6%):** Fixed risk smaller than the 1% reward.
            """
        )

    file_bytes, file_name, mime = to_excel_or_csv(df_show)
    st.download_button(
        label=f"⬇️ Download Top 5 ({file_name.split('.')[-1].upper()})",
        data=file_bytes,
        file_name=file_name,
        mime=mime,
    )


show_live_picks()

