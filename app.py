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

    # Fallback list if NSE archive is temporarily unreachable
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


def get_nearest_support_resistance(df: pd.DataFrame, current_price: float, lookback: int = 40) -> tuple[float, float]:
    """Finds nearest support (floor) and resistance (ceiling) to check if there is room for a 1% move."""
    recent = df.tail(lookback)
    if len(recent) < 5:
        return np.nan, np.nan

    highs = recent["High"].to_numpy()
    lows = recent["Low"].to_numpy()

    swing_highs = highs[1:-1][(highs[1:-1] >= highs[:-2]) & (highs[1:-1] >= highs[2:])]
    swing_lows = lows[1:-1][(lows[1:-1] <= lows[:-2]) & (lows[1:-1] <= lows[2:])]

    above = swing_highs[swing_highs > current_price]
    below = swing_lows[swing_lows < current_price]

    resistance = float(above.min()) if above.size > 0 else float(highs.max())
    support = float(below.max()) if below.size > 0 else float(lows.min())

    rng = float(highs.max() - lows.min())
    if resistance <= current_price:
        resistance = current_price + max(rng, current_price * 0.015)
    if support >= current_price:
        support = current_price - max(rng, current_price * 0.015)

    return support, resistance


def analyze_for_1pct_move(
    df: pd.DataFrame,
    min_price: float,
    max_price: float,
    min_strength_score: float = 55.0,
) -> dict | None:
    """
    Automated check behind the scenes:
    1. Stock has high sudden volume (big players are active).
    2. Stock is moving cleanly in one direction (above/below average price).
    3. Stock has enough volatility & clear space to hit a 1% target.
    """
    if df is None or df.empty or "Close" not in df.columns:
        return None

    data = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
    if len(data) < 30 or not isinstance(data.index, pd.DatetimeIndex):
        return None

    latest = data.iloc[-1]
    cmp_val = float(latest["Close"])
    if not (min_price <= cmp_val <= max_price):
        return None

    # Short-term speed check (last 4 candles = 20 mins on 5m chart)
    past_close = float(data["Close"].iloc[-5])
    if past_close <= 0 or np.isnan(past_close):
        return None
    recent_move_pct = ((cmp_val - past_close) / past_close) * 100.0
    if abs(recent_move_pct) < 0.35:
        return None

    # Session calculations (Indian Standard Time)
    ist_idx = data.index.tz_convert(IST) if data.index.tz is not None else data.index.tz_localize(IST)
    session_dates = ist_idx.date
    latest_date = session_dates[-1]
    today_df = data[session_dates == latest_date]

    if len(today_df) < 3:
        return None

    prev_days_df = data[session_dates != latest_date]
    prev_day_close = float(prev_days_df["Close"].iloc[-1]) if not prev_days_df.empty else float(today_df["Open"].iloc[0])
    day_move_pct = ((cmp_val - prev_day_close) / prev_day_close) * 100.0

    # Ignore dead stocks (<0.6% move) and already exhausted stocks (>8% move)
    if not (0.60 <= abs(day_move_pct) <= 8.0):
        return None

    # Volume Activity vs Normal (RVOL)
    bars_elapsed = len(today_df)
    today_cum_vol = float(today_df["Volume"].sum())
    prior_cum_vols = [
        float(grp["Volume"].iloc[:bars_elapsed].sum())
        for _, grp in prev_days_df.groupby(ist_idx[session_dates != latest_date].date)
        if len(grp) >= min(bars_elapsed, 3)
    ]
    tod_rvol = (today_cum_vol / float(np.mean(prior_cum_vols))) if (prior_cum_vols and np.mean(prior_cum_vols) > 0) else 1.0
    avg_bar_vol = float(data["Volume"].iloc[-21:-1].mean())
    bar_rvol = (float(latest["Volume"]) / avg_bar_vol) if avg_bar_vol > 0 else 1.0
    rvol = max(tod_rvol, bar_rvol)

    if rvol < 1.3:
        return None

    # Intraday Fair Value (VWAP)
    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    pv = typical_price * data["Volume"]
    vwap = float(
        (pv.groupby(session_dates).cumsum() / data["Volume"].groupby(session_dates).cumsum().replace(0, np.nan)).iloc[-1]
    )

    # Opening range (first 15 mins = 3 candles of 5m)
    open_high = float(today_df["High"].iloc[:3].max())
    open_low = float(today_df["Low"].iloc[:3].min())

    # Candle closing strength (did buyers/sellers hold control?)
    bar_range = float(latest["High"] - latest["Low"])
    clv = ((cmp_val - float(latest["Low"])) / bar_range) if bar_range > 0 else 0.5

    # Volatility check (can this stock actually move 1%?)
    prev_close = data["Close"].shift(1)
    tr = pd.concat(
        [data["High"] - data["Low"], (data["High"] - prev_close).abs(), (data["Low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr_val = float(tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().iloc[-1])
    atr_pct = (atr_val / cmp_val) * 100.0
    if atr_pct < 0.25 or np.isnan(vwap):
        return None

    # Momentum check (RSI)
    delta = data["Close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rsi = float((100.0 - (100.0 / (1.0 + (gain / loss.replace(0, np.nan))))).iloc[-1])

    # Clear Space to 1% Target
    support, resistance = get_nearest_support_resistance(data.iloc[:-1], cmp_val)
    room_up_pct = ((resistance - cmp_val) / cmp_val) * 100.0
    room_down_pct = ((cmp_val - support) / cmp_val) * 100.0

    # Simple 0–100 Strength Score
    vol_score = min(rvol / 3.0, 1.0) * 35.0
    speed_score = min(abs(recent_move_pct) / 1.0, 1.0) * 40.0
    move_power_score = min(atr_pct / 0.7, 1.0) * 25.0
    strength_score = round(vol_score + speed_score + move_power_score, 1)

    if strength_score < min_strength_score:
        return None

    # Clear BUY or SELL rules
    is_buy = (
        recent_move_pct >= 0.35
        and day_move_pct >= 0.60
        and cmp_val > vwap
        and cmp_val > open_high
        and clv >= 0.55
        and rsi >= 54
    )
    is_sell = (
        recent_move_pct <= -0.35
        and day_move_pct <= -0.60
        and cmp_val < vwap
        and cmp_val < open_low
        and clv <= 0.45
        and rsi <= 46
    )

    if is_buy:
        action = "BUY"
        entry = open_high
        target_1pct = cmp_val * 1.01
        stop_loss = max(support, cmp_val - (atr_val * 1.2))
        clear_room = room_up_pct
        reason = "Strong buying + high volume above average price"
    elif is_sell:
        action = "SELL"
        entry = open_low
        target_1pct = cmp_val * 0.99
        stop_loss = min(resistance, cmp_val + (atr_val * 1.2))
        clear_room = room_down_pct
        reason = "Strong selling + high volume below average price"
    else:
        return None

    # Easy-to-read rating for beginners
    if strength_score >= 75 and clear_room >= 0.9:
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
        "Buy/Sell Above/Below": round(entry, 2),
        "1% Target (₹)": round(target_1pct, 2),
        "Safety Stop Loss (₹)": round(stop_loss, 2),
        "Today's Move %": round(day_move_pct, 2),
        "Volume Activity": f"{round(rvol, 1)}x normal",
        "Clear Room to Target %": round(clear_room, 2),
        "Why Picked": reason,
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
    """Colors BUY rows soft green and SELL rows soft red so you can spot them instantly."""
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
            "Buy/Sell Above/Below": "₹{:.2f}",
            "1% Target (₹)": "₹{:.2f}",
            "Safety Stop Loss (₹)": "₹{:.2f}",
            "Today's Move %": "{:+.2f}%",
            "Clear Room to Target %": "{:.2f}%",
        }
    )


def to_excel_or_csv(df: pd.DataFrame) -> tuple[bytes, str, str]:
    ts = datetime.now(IST).strftime("%Y%m%d_%H%M")
    try:
        buf = BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="1Pct_Picks")
        return buf.getvalue(), f"easy_1pct_picks_{ts}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except ModuleNotFoundError:
        return df.to_csv(index=False).encode("utf-8"), f"easy_1pct_picks_{ts}.csv", "text/csv"


# -------------------- SIMPLE UI FOR BEGINNERS --------------------
st.set_page_config(page_title="Simple 1% Stock Scanner", layout="wide")
st.title("Simple 1% Stock Picker (NSE Live)")
st.markdown("Automatically finds stocks with **strong buying or selling momentum** aimed at a **1% quick move**.")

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
            "No strong 1% movers right now. Either the market is closed, or stocks are moving slowly. "
            "Try changing **Pick Quality** in the left sidebar to **Show More Stocks (Score 45+)**."
        )
        return

    if direction == "BUY Only (Going Up)":
        df_show = df_all[df_all["Action"] == "BUY"].reset_index(drop=True)
    elif direction == "SELL Only (Going Down)":
        df_show = df_all[df_all["Action"] == "SELL"].reset_index(drop=True)
    else:
        df_show = df_all.copy()

    # Quick summary numbers at the top
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Strong Stocks Found", len(df_show))
    c2.metric("BUY Signals (Up)", int((df_show["Action"] == "BUY").sum()))
    c3.metric("SELL Signals (Down)", int((df_show["Action"] == "SELL").sum()))
    c4.metric("Strongest Pick", df_show.iloc[0]["Stock"] if not df_show.empty else "—")

    # Quick plain-English guide
    with st.expander("📖 How to read this table (Beginner Guide)"):
        st.markdown(
            """
            - **Rating:** Look for **🔥 VERY STRONG** first — these have high volume and clear space to move 1%.
            - **Action:** **BUY** means the stock is shooting up; **SELL** means it is falling fast (short-selling).
            - **1% Target (₹):** The automatic exit price for a 1% profit from the current price.
            - **Safety Stop Loss (₹):** Exit immediately if the price hits this level to protect your money.
            - **Clear Room to Target %:** Shows how far the stock can move before hitting a hurdle. Above **0.9%** is ideal.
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

