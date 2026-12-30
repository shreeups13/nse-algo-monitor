from datetime import datetime, timedelta
from io import BytesIO, StringIO
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import streamlit as st
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")


@st.cache_data(ttl=21600, show_spinner="Fetching latest NSE Bhavcopy universe...")
def fetch_nse_universe(
    min_price: float = 30.0,
    max_price: float = 1000.0,
    min_turnover_cr: float = 10.0,
) -> tuple[list[str], dict[str, dict], str]:
    """Downloads latest NSE Full Bhavcopy and filters EQ stocks by price band and turnover."""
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
            ].copy()

            bhav_date = df["DATE1"].iloc[0] if "DATE1" in df.columns and not df.empty else dt.strftime("%d-%b-%Y")
            meta_map: dict[str, dict] = {}
            tickers: list[str] = []

            for _, row in filtered.iterrows():
                sym = row["SYMBOL"]
                if not sym or sym == "NAN":
                    continue
                yf_sym = f"{sym}.NS"
                tickers.append(yf_sym)
                meta_map[sym] = {
                    "Prev_Close": round(float(row["CLOSE_PRICE"]), 2),
                    "Turnover_Cr": round(float(row["TURNOVER_CR"]), 1),
                }

            return sorted(set(tickers)), meta_map, f"Bhavcopy {bhav_date} ({len(tickers)} stocks)"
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
            return syms, {}, f"Nifty Total Market Fallback ({len(syms)} stocks)"
    except Exception:
        pass

    return [], {}, "Failed to fetch NSE universe"


def detect_demand_supply_zones(df: pd.DataFrame, current_price: float, lookback: int = 40) -> tuple[float, float]:
    recent = df.tail(lookback)
    if len(recent) < 5:
        return np.nan, np.nan

    highs = recent["High"].to_numpy()
    lows = recent["Low"].to_numpy()

    swing_highs = highs[1:-1][(highs[1:-1] >= highs[:-2]) & (highs[1:-1] >= highs[2:])]
    swing_lows = lows[1:-1][(lows[1:-1] <= lows[:-2]) & (lows[1:-1] <= lows[2:])]

    above = swing_highs[swing_highs > current_price]
    below = swing_lows[swing_lows < current_price]

    supply = float(above.min()) if above.size > 0 else float(highs.max())
    demand = float(below.max()) if below.size > 0 else float(lows.min())

    rng = float(highs.max() - lows.min())
    if supply <= current_price:
        supply = current_price + max(rng, current_price * 0.018)
    if demand >= current_price:
        demand = current_price - max(rng, current_price * 0.018)

    return demand, supply


def analyze_stock(
    df: pd.DataFrame,
    interval: str,
    min_price: float,
    max_price: float,
    rvol_min: float,
    roc_threshold: float,
    roc_period: int,
    min_day_move_pct: float,
    max_day_move_pct: float,
    atr_pct_min: float,
    base_bars: int,
    min_room_pct: float,
    max_vwap_stretch_pct: float = 1.25,
    max_chase_pct: float = 0.85,
    strict_zone_filter: bool = False,
    only_today_data: bool = False,
) -> dict | None:
    if df is None or df.empty or "Close" not in df.columns:
        return None

    data = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
    min_bars = max(25, roc_period + 5)
    if len(data) < min_bars:
        return None

    latest = data.iloc[-1]
    prev_bar = data.iloc[-2]
    cmp_val = float(latest["Close"])
    if not (min_price <= cmp_val <= max_price):
        return None

    # Short-burst ROC (captures active acceleration right now)
    past_close = float(data["Close"].iloc[-1 - roc_period])
    if past_close <= 0 or np.isnan(past_close):
        return None
    roc_val = ((cmp_val - past_close) / past_close) * 100.0
    if abs(roc_val) < roc_threshold:
        return None

    # Session & Time-of-Day Adjusted RVOL
    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    if interval != "1d" and isinstance(data.index, pd.DatetimeIndex):
        ist_idx = data.index.tz_convert(IST) if data.index.tz is not None else data.index.tz_localize(IST)
        session_dates = ist_idx.date
        latest_date = session_dates[-1]

        now_ist = datetime.now(IST)
        if only_today_data and now_ist.weekday() < 5 and latest_date < now_ist.date():
            return None

        today_mask = session_dates == latest_date
        today_df = data[today_mask]
        if len(today_df) < max(2, base_bars):
            return None

        day_open = float(today_df["Open"].iloc[0])
        prev_days_df = data[~today_mask]
        prev_day_close = float(prev_days_df["Close"].iloc[-1]) if not prev_days_df.empty else day_open
        day_move_pct = ((cmp_val - prev_day_close) / prev_day_close) * 100.0

        # Cumulative volume up to current bar vs prior days up to same bar count
        bars_elapsed = len(today_df)
        today_cum_vol = float(today_df["Volume"].sum())
        prior_cum_vols = [
            float(grp["Volume"].iloc[:bars_elapsed].sum())
            for _, grp in prev_days_df.groupby(ist_idx[~today_mask].date)
            if len(grp) >= min(bars_elapsed, 3)
        ]
        if prior_cum_vols and np.mean(prior_cum_vols) > 0:
            tod_rvol = today_cum_vol / float(np.mean(prior_cum_vols))
        else:
            avg_bar_vol = float(data["Volume"].iloc[-21:-1].mean())
            tod_rvol = (float(latest["Volume"]) / avg_bar_vol) if avg_bar_vol > 0 else 0.0

        # Current bar spike RVOL
        avg_bar_vol = float(data["Volume"].iloc[-21:-1].mean())
        bar_rvol = (float(latest["Volume"]) / avg_bar_vol) if avg_bar_vol > 0 else 0.0
        rvol_val = max(tod_rvol, bar_rvol)

        pv = typical_price * data["Volume"]
        vwap_val = float(
            (pv.groupby(session_dates).cumsum() / data["Volume"].groupby(session_dates).cumsum().replace(0, np.nan)).iloc[-1]
        )
        base_slice = today_df.iloc[:base_bars]
    else:
        # 1d fallback: normalize today's partial volume by fraction of NSE session elapsed (09:15 - 15:30 = 375 mins)
        now_ist = datetime.now(IST)
        mins_open = max(15, min(375, (now_ist.hour * 60 + now_ist.minute) - (9 * 60 + 15)))
        session_frac = (mins_open / 375.0) if (9 <= now_ist.hour <= 15 and now_ist.weekday() < 5) else 1.0
        avg_vol_20 = float(data["Volume"].iloc[-21:-1].mean())
        rvol_val = (float(latest["Volume"]) / session_frac) / avg_vol_20 if avg_vol_20 > 0 else 0.0

        prev_day_close = float(data["Close"].iloc[-2])
        day_move_pct = ((cmp_val - prev_day_close) / prev_day_close) * 100.0
        rolling_pv = (typical_price * data["Volume"]).rolling(20).sum()
        rolling_v = data["Volume"].rolling(20).sum().replace(0, np.nan)
        vwap_val = float((rolling_pv / rolling_v).iloc[-1])
        base_slice = data.iloc[-2:-1]

    # Filter out dead stocks (< min_day_move_pct) AND already-exhausted stocks (> max_day_move_pct)
    if not (min_day_move_pct <= abs(day_move_pct) <= max_day_move_pct):
        return None
    if rvol_val < rvol_min or np.isnan(vwap_val) or base_slice.empty:
        return None

    base_high = float(base_slice["High"].max())
    base_low = float(base_slice["Low"].min())

    # Candle Close Strength (CLV)
    bar_range = float(latest["High"] - latest["Low"])
    clv = ((cmp_val - float(latest["Low"])) / bar_range) if bar_range > 0 else 0.5

    # RSI (14)
    delta = data["Close"].diff()
    avg_gain = delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi_val = float((100.0 - (100.0 / (1.0 + rs))).iloc[-1])

    # ATR (14) & ATR %
    prev_close = data["Close"].shift(1)
    tr = pd.concat(
        [
            data["High"] - data["Low"],
            (data["High"] - prev_close).abs(),
            (data["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr_val = float(tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().iloc[-1])
    atr_pct_val = (atr_val / cmp_val) * 100.0

    effective_atr_min = max(atr_pct_min, 1.5) if interval == "1d" else atr_pct_min
    if np.isnan(rsi_val) or np.isnan(atr_pct_val) or atr_pct_val < effective_atr_min:
        return None

    demand_zone, supply_zone = detect_demand_supply_zones(data.iloc[:-1], cmp_val, lookback=40)
    room_to_supply_pct = ((supply_zone - cmp_val) / cmp_val) * 100.0
    room_to_demand_pct = ((cmp_val - demand_zone) / cmp_val) * 100.0

    # Anti-reversal trend, stretch & candle confirmation
    ema9_val = float(data["Close"].ewm(span=9, adjust=False).mean().iloc[-1])
    ema21_val = float(data["Close"].ewm(span=21, adjust=False).mean().iloc[-1])
    vwap_dist_pct = ((cmp_val - vwap_val) / vwap_val) * 100.0

    latest_open = float(latest["Open"])
    is_green_candle = cmp_val > latest_open
    is_red_candle = cmp_val < latest_open
    higher_close = cmp_val > float(prev_bar["Close"])
    lower_close = cmp_val < float(prev_bar["Close"])

    dist_from_base_buy = ((cmp_val - base_high) / base_high) * 100.0 if base_high > 0 else 0.0
    dist_from_base_sell = ((base_low - cmp_val) / base_low) * 100.0 if base_low > 0 else 0.0

    # Impulse Velocity Score (0 - 100): prioritizes live acceleration + RVOL
    rvol_score = min(rvol_val / 3.0, 1.0) * 35.0
    roc_score = min(abs(roc_val) / (roc_threshold * 2.0), 1.0) * 40.0
    atr_score = min(atr_pct_val / (effective_atr_min * 2.5), 1.0) * 25.0
    strength_score = round(rvol_score + roc_score + atr_score, 1)

    if strength_score >= 70:
        strength_label = f"Strong ({strength_score})"
    elif strength_score >= 45:
        strength_label = f"Moderate ({strength_score})"
    else:
        strength_label = f"Weak ({strength_score})"

    room_buy_ok = (room_to_supply_pct >= min_room_pct) if strict_zone_filter else True
    room_sell_ok = (room_to_demand_pct >= min_room_pct) if strict_zone_filter else True

    is_buy = (
        (roc_val >= roc_threshold)
        and (day_move_pct >= min_day_move_pct)
        and (cmp_val > vwap_val)
        and (0.0 < vwap_dist_pct <= max_vwap_stretch_pct)
        and (ema9_val > ema21_val)
        and (0.0 <= dist_from_base_buy <= max_chase_pct)
        and is_green_candle
        and higher_close
        and (clv >= 0.60)
        and (54.0 <= rsi_val <= 72.0)
        and room_buy_ok
    )
    is_sell = (
        (roc_val <= -roc_threshold)
        and (day_move_pct <= -min_day_move_pct)
        and (cmp_val < vwap_val)
        and (-max_vwap_stretch_pct <= vwap_dist_pct < 0.0)
        and (ema9_val < ema21_val)
        and (0.0 <= dist_from_base_sell <= max_chase_pct)
        and is_red_candle
        and lower_close
        and (clv <= 0.40)
        and (28.0 <= rsi_val <= 46.0)
        and room_sell_ok
    )

    if is_buy:
        signal = "BUY"
        entry = base_high
        target_1pct = cmp_val * 1.01
        stop_loss = max(demand_zone, cmp_val - atr_val * 1.2)
        room_pct = room_to_supply_pct
    elif is_sell:
        signal = "SELL"
        entry = base_low
        target_1pct = cmp_val * 0.99
        stop_loss = min(supply_zone, cmp_val + atr_val * 1.2)
        room_pct = room_to_demand_pct
    else:
        return None

    return {
        "Signal": signal,
        "Strength": strength_label,
        "Strength_Score": strength_score,
        "CMP": round(cmp_val, 2),
        "Day_Move_%": round(day_move_pct, 2),
        "ROC_%": round(roc_val, 2),
        "RVOL": round(rvol_val, 2),
        "VWAP_Dist_%": round(vwap_dist_pct, 2),
        "Base_Range": f"{round(base_low, 2)} - {round(base_high, 2)}",
        "Entry_Trigger": round(entry, 2),
        "Target_1%": round(target_1pct, 2),
        "Stop_Loss": round(stop_loss, 2),
        "Demand_Zone": round(demand_zone, 2),
        "Supply_Zone": round(supply_zone, 2),
        "Clear_Room_%": round(room_pct, 2),
        "VWAP": round(vwap_val, 2),
        "RSI_14": round(rsi_val, 1),
        "ATR_%": round(atr_pct_val, 2),
    }


@st.cache_data(ttl=55, show_spinner=False)
def run_scanner(
    tickers: tuple[str, ...],
    interval: str,
    period: str,
    min_price: float,
    max_price: float,
    rvol_min: float,
    roc_threshold: float,
    roc_period: int,
    min_day_move_pct: float,
    max_day_move_pct: float,
    atr_pct_min: float,
    base_bars: int,
    min_room_pct: float,
    max_vwap_stretch_pct: float,
    max_chase_pct: float,
    strict_zone_filter: bool,
    only_today_data: bool,
    batch_size: int = 120,
) -> tuple[pd.DataFrame, str]:
    scan_ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    rows = []

    for i in range(0, len(tickers), batch_size):
        batch = list(tickers[i : i + batch_size])
        raw = yf.download(
            tickers=batch,
            interval=interval,
            period=period,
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
                res = analyze_stock(
                    df_t,
                    interval=interval,
                    min_price=min_price,
                    max_price=max_price,
                    rvol_min=rvol_min,
                    roc_threshold=roc_threshold,
                    roc_period=roc_period,
                    min_day_move_pct=min_day_move_pct,
                    max_day_move_pct=max_day_move_pct,
                    atr_pct_min=atr_pct_min,
                    base_bars=base_bars,
                    min_room_pct=min_room_pct,
                    max_vwap_stretch_pct=max_vwap_stretch_pct,
                    max_chase_pct=max_chase_pct,
                    strict_zone_filter=strict_zone_filter,
                    only_today_data=only_today_data,
                )
                if res is not None:
                    rows.append({"Scanned_At_IST": scan_ts, "Symbol": sym, **res})
            except Exception:
                continue

    if not rows:
        return pd.DataFrame(), scan_ts

    df_out = (
        pd.DataFrame(rows)
        .sort_values(by=["Strength_Score", "RVOL"], ascending=[False, False])
        .reset_index(drop=True)
    )
    return df_out, scan_ts


def style_entry_column(df: pd.DataFrame):
    """Color Entry_Trigger green if CMP > Entry_Trigger, red if CMP < Entry_Trigger."""
    def highlight_entry(col: pd.Series) -> list[str]:
        styles = []
        for idx in col.index:
            cmp_val = df.loc[idx, "CMP"]
            entry_val = df.loc[idx, "Entry_Trigger"]
            if cmp_val > entry_val:
                styles.append("background-color: rgba(22, 163, 74, 0.22); color: #15803d; font-weight: 600;")
            elif cmp_val < entry_val:
                styles.append("background-color: rgba(220, 38, 38, 0.22); color: #b91c1c; font-weight: 600;")
            else:
                styles.append("")
        return styles

    return df.style.apply(highlight_entry, subset=["Entry_Trigger"]).format(
        {
            "CMP": "{:.2f}",
            "Day_Move_%": "{:.2f}",
            "ROC_%": "{:.2f}",
            "RVOL": "{:.2f}",
            "VWAP_Dist_%": "{:.2f}",
            "Entry_Trigger": "{:.2f}",
            "Target_1%": "{:.2f}",
            "Stop_Loss": "{:.2f}",
            "Demand_Zone": "{:.2f}",
            "Supply_Zone": "{:.2f}",
            "Clear_Room_%": "{:.2f}",
            "VWAP": "{:.2f}",
            "RSI_14": "{:.1f}",
            "ATR_%": "{:.2f}",
        }
    )


def build_download_payload(df: pd.DataFrame) -> tuple[bytes, str, str]:
    ts = datetime.now(IST).strftime("%Y%m%d_%H%M")
    try:
        buf = BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="1Pct_Setups")
        return buf.getvalue(), f"nse_1pct_setups_{ts}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except ModuleNotFoundError:
        return df.to_csv(index=False).encode("utf-8"), f"nse_1pct_setups_{ts}.csv", "text/csv"


st.set_page_config(page_title="NSE Live Moving Stock Scanner", layout="wide")
st.subheader("NSE Live Moving Stock Scanner (±1% Momentum Engine)")

auto_refresh = st.sidebar.checkbox("Auto-refresh every 60s", value=True)
interval = st.sidebar.selectbox("Candle Interval", ["5m", "15m", "1d"], index=0)
period = "6mo" if interval == "1d" else "5d"

col_p1, col_p2 = st.sidebar.columns(2)
min_price = col_p1.number_input("Min Price (₹)", min_value=1.0, max_value=10000.0, value=30.0, step=10.0)
max_price = col_p2.number_input("Max Price (₹)", min_value=50.0, max_value=50000.0, value=1000.0, step=50.0)

min_turnover_cr = st.sidebar.number_input("Min Prev Day Turnover (₹ Cr)", min_value=0.0, max_value=1000.0, value=15.0, step=5.0)

col_m1, col_m2 = st.sidebar.columns(2)
min_day_move_pct = col_m1.number_input("Min Day Move (%)", min_value=0.1, max_value=10.0, value=0.50, step=0.1)
max_day_move_pct = col_m2.number_input("Max Day Move (%)", min_value=1.0, max_value=20.0, value=15.00, step=0.25)

roc_threshold = st.sidebar.number_input("Burst ROC Threshold (±%)", min_value=0.1, max_value=15.0, value=0.35, step=0.05)
roc_period = st.sidebar.slider("ROC Lookback Bars", min_value=2, max_value=20, value=4)
rvol_min = st.sidebar.slider("Min Time-Adjusted RVOL", min_value=1.0, max_value=5.0, value=1.2, step=0.1)
base_bars = st.sidebar.slider("Opening Base Candles", min_value=1, max_value=6, value=3)
min_room_pct = st.sidebar.number_input("Min Clear Room to Zone (%)", min_value=0.5, max_value=5.0, value=0.80, step=0.1)
max_vwap_stretch_pct = st.sidebar.number_input("Max VWAP Stretch (%)", min_value=0.25, max_value=5.0, value=1.25, step=0.05)
max_chase_pct = st.sidebar.number_input("Max Breakout Chase (%)", min_value=0.1, max_value=5.0, value=0.85, step=0.05)
atr_pct_min = st.sidebar.number_input("Min ATR %", min_value=0.1, max_value=10.0, value=0.25, step=0.05)
strict_zone_filter = st.sidebar.checkbox("Strict Demand/Supply Room Filter", value=False)
only_today_data = st.sidebar.checkbox("Require Today's Live Candles Only", value=False)
signal_filter = st.sidebar.radio("Signal Filter", ["All Signals", "BUY Only", "SELL Only"], index=0)

if st.sidebar.button("Refresh Now"):
    st.cache_data.clear()

filtered_tickers, _, universe_source = fetch_nse_universe(
    min_price=float(min_price),
    max_price=float(max_price),
    min_turnover_cr=float(min_turnover_cr),
)


@st.fragment(run_every="60s" if auto_refresh else None)
def render_live_scanner():
    if not filtered_tickers:
        st.warning("No stocks matched the current price/turnover filter. Adjust filters or click Refresh Now.")
        return

    df_signals, last_scan_ist = run_scanner(
        tickers=tuple(filtered_tickers),
        interval=interval,
        period=period,
        min_price=float(min_price),
        max_price=float(max_price),
        rvol_min=float(rvol_min),
        roc_threshold=float(roc_threshold),
        roc_period=int(roc_period),
        min_day_move_pct=float(min_day_move_pct),
        max_day_move_pct=float(max_day_move_pct),
        atr_pct_min=float(atr_pct_min),
        base_bars=int(base_bars),
        min_room_pct=float(min_room_pct),
        max_vwap_stretch_pct=float(max_vwap_stretch_pct),
        max_chase_pct=float(max_chase_pct),
        strict_zone_filter=bool(strict_zone_filter),
        only_today_data=bool(only_today_data),
    )

    status_label = "AUTO-REFRESH ON (60s)" if auto_refresh else "AUTO-REFRESH OFF"
    st.caption(
        f"Last Scan: **{last_scan_ist}** | TF: **{interval}** | Day Move Window: **±{min_day_move_pct:.2f}% to ±{max_day_move_pct:.2f}%** | "
        f"Burst ROC({roc_period}): **±{roc_threshold:.2f}%** | VWAP Cap: **±{max_vwap_stretch_pct:.2f}%** | Status: **{status_label}** | Universe: **{universe_source}**"
    )

    if df_signals.empty:
        st.info(
            f"Scanned {len(filtered_tickers)} stocks — none are currently breaking out inside the "
            f"±{min_day_move_pct:.2f}% to ±{max_day_move_pct:.2f}% expansion window with anti-reversal confirmation."
        )
    else:
        if signal_filter == "BUY Only":
            filtered = df_signals[df_signals["Signal"] == "BUY"].reset_index(drop=True)
        elif signal_filter == "SELL Only":
            filtered = df_signals[df_signals["Signal"] == "SELL"].reset_index(drop=True)
        else:
            filtered = df_signals.reset_index(drop=True)

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Active Movers", len(filtered))
        m2.metric("BUY / SELL", f"{(filtered['Signal'] == 'BUY').sum()} / {(filtered['Signal'] == 'SELL').sum()}")
        m3.metric("Top Strength", f"{filtered['Strength_Score'].max():.1f}/100" if not filtered.empty else "—")
        m4.metric("Top Time-RVOL", f"{filtered['RVOL'].max():.2f}x" if not filtered.empty else "—")

        display_cols = [
            "Scanned_At_IST",
            "Symbol",
            "Signal",
            "Strength",
            "CMP",
            "Day_Move_%",
            "ROC_%",
            "RVOL",
            "VWAP_Dist_%",
            "Base_Range",
            "Entry_Trigger",
            "Target_1%",
            "Stop_Loss",
            "Demand_Zone",
            "Supply_Zone",
            "Clear_Room_%",
            "VWAP",
            "RSI_14",
            "ATR_%",
        ]
        view_df = filtered[display_cols].copy()
        st.dataframe(style_entry_column(view_df), use_container_width=True, hide_index=True)

        if not view_df.empty:
            file_bytes, file_name, mime_type = build_download_payload(view_df)
            st.download_button(
                label=f"Download Movers ({file_name.split('.')[-1].upper()})",
                data=file_bytes,
                file_name=file_name,
                mime=mime_type,
            )


render_live_scanner()

