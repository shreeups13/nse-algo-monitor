from datetime import datetime
from io import BytesIO, StringIO
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import streamlit as st
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")


@st.cache_data(ttl=86400, show_spinner="Fetching full NSE equity symbol list...")
def fetch_all_nse_symbols() -> tuple[list[str], str]:
    """Fetch all active EQ-series symbols from NSE official master CSV, with fallback."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/csv,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/market-data/securities-available-for-trading",
    }

    # 1. Official NSE Equity Master (~2,000+ active EQ stocks)
    try:
        session = requests.Session()
        session.get("https://www.nseindia.com", headers=headers, timeout=8)
        resp = session.get(
            "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
            headers=headers,
            timeout=12,
        )
        if resp.status_code == 200 and "SYMBOL" in resp.text:
            df_eq = pd.read_csv(StringIO(resp.text))
            df_eq.columns = [c.strip().upper() for c in df_eq.columns]
            if "SERIES" in df_eq.columns:
                df_eq = df_eq[df_eq["SERIES"].astype(str).str.strip() == "EQ"]
            symbols = [
                f"{str(s).strip()}.NS"
                for s in df_eq["SYMBOL"].dropna().unique()
                if str(s).strip()
            ]
            if len(symbols) > 500:
                return sorted(symbols), f"NSE All-Equity Master ({len(symbols)} stocks)"
    except Exception:
        pass

    # 2. Fallback: Nifty Total Market 750 CSV (hosted on niftyindices.com)
    try:
        resp_tm = requests.get(
            "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
            headers={"User-Agent": headers["User-Agent"]},
            timeout=12,
        )
        if resp_tm.status_code == 200 and "Symbol" in resp_tm.text:
            df_tm = pd.read_csv(StringIO(resp_tm.text))
            symbols = [
                f"{str(s).strip()}.NS"
                for s in df_tm["Symbol"].dropna().unique()
                if str(s).strip()
            ]
            if symbols:
                return sorted(symbols), f"Nifty Total Market ({len(symbols)} stocks)"
    except Exception:
        pass

    return [], "Failed to load NSE symbol list"


def detect_demand_supply_zones(df: pd.DataFrame, current_price: float, lookback: int = 40) -> tuple[float, float]:
    """Identify nearest overhead Supply Zone (resistance) and underlying Demand Zone (support)."""
    recent = df.tail(lookback)
    if len(recent) < 5:
        return np.nan, np.nan

    swing_highs = recent["High"][
        (recent["High"] >= recent["High"].shift(1)) & (recent["High"] >= recent["High"].shift(-1))
    ]
    swing_lows = recent["Low"][
        (recent["Low"] <= recent["Low"].shift(1)) & (recent["Low"] <= recent["Low"].shift(-1))
    ]

    above_supply = swing_highs[swing_highs > current_price]
    below_demand = swing_lows[swing_lows < current_price]

    nearest_supply = float(above_supply.min()) if not above_supply.empty else float(recent["High"].max())
    nearest_demand = float(below_demand.max()) if not below_demand.empty else float(recent["Low"].min())

    if nearest_supply <= current_price:
        rng = float(recent["High"].max() - recent["Low"].min())
        nearest_supply = current_price + max(rng, current_price * 0.015)

    if nearest_demand >= current_price:
        rng = float(recent["High"].max() - recent["Low"].min())
        nearest_demand = current_price - max(rng, current_price * 0.015)

    return nearest_demand, nearest_supply


def analyze_stock(
    df: pd.DataFrame,
    interval: str = "5m",
    rvol_min: float = 1.5,
    atr_pct_min: float = 0.4,
    base_bars: int = 3,
    min_room_pct: float = 1.15,
    atr_period: int = 14,
    rsi_period: int = 14,
    rvol_period: int = 20,
) -> dict | None:
    data = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
    if len(data) < max(atr_period, rsi_period, rvol_period) + 2:
        return None

    # 1. Baseline & Base Range
    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3
    if interval == "1d":
        data["VWAP"] = (typical_price * data["Volume"]).rolling(20).sum() / data["Volume"].rolling(20).sum().replace(0, np.nan)
        base_slice = data.iloc[-2:-1]
    elif isinstance(data.index, pd.DatetimeIndex):
        ist_index = data.index.tz_convert(IST) if data.index.tz is not None else data.index.tz_localize(IST)
        session_dates = ist_index.date
        latest_date = session_dates[-1]
        today_df = data[session_dates == latest_date]

        cum_pv = (typical_price * data["Volume"]).groupby(session_dates).cumsum()
        cum_vol = data["Volume"].groupby(session_dates).cumsum().replace(0, np.nan)
        data["VWAP"] = cum_pv / cum_vol
        base_slice = today_df.iloc[: min(base_bars, len(today_df))]
    else:
        data["VWAP"] = (typical_price * data["Volume"]).cumsum() / data["Volume"].cumsum().replace(0, np.nan)
        base_slice = data.iloc[-2:-1]

    base_high = float(base_slice["High"].max())
    base_low = float(base_slice["Low"].min())
    base_mid = (base_high + base_low) / 2.0

    # 2. RSI (14)
    delta = data["Close"].diff()
    avg_gain = delta.clip(lower=0).ewm(alpha=1 / rsi_period, min_periods=rsi_period, adjust=False).mean()
    avg_loss = (-delta.clip(upper=0)).ewm(alpha=1 / rsi_period, min_periods=rsi_period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    data["RSI_14"] = 100 - (100 / (1 + rs))

    # 3. RVOL (20)
    avg_vol = data["Volume"].rolling(window=rvol_period).mean().replace(0, np.nan)
    data["RVOL"] = data["Volume"] / avg_vol

    # 4. ATR (14) & ATR %
    prev_close = data["Close"].shift(1)
    tr = pd.concat(
        [
            data["High"] - data["Low"],
            (data["High"] - prev_close).abs(),
            (data["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    data["ATR_14"] = tr.ewm(alpha=1 / atr_period, min_periods=atr_period, adjust=False).mean()
    data["ATR_Pct"] = (data["ATR_14"] / data["Close"]) * 100

    latest = data.iloc[-1]
    prev = data.iloc[-2]
    cmp_val = float(latest["Close"])
    vwap_val = float(latest["VWAP"])
    rsi_val = float(latest["RSI_14"])
    rvol_val = float(latest["RVOL"])
    atr_val = float(latest["ATR_14"])
    atr_pct_val = float(latest["ATR_Pct"])

    if np.isnan(vwap_val) or np.isnan(rsi_val) or np.isnan(rvol_val) or np.isnan(atr_pct_val):
        return None

    # 5. Demand & Supply Zones + Room to 1% Target
    demand_zone, supply_zone = detect_demand_supply_zones(data.iloc[:-1], cmp_val, lookback=40)
    room_to_supply_pct = ((supply_zone - cmp_val) / cmp_val) * 100
    room_to_demand_pct = ((cmp_val - demand_zone) / cmp_val) * 100

    # 6. Base Movement & Signal Evaluation
    move_from_base_pct = ((cmp_val - base_mid) / base_mid) * 100
    vwap_dist_pct = abs((cmp_val - vwap_val) / vwap_val) * 100

    effective_atr_min = max(atr_pct_min, 1.5) if interval == "1d" else atr_pct_min
    rvol_score = min(rvol_val / 3.0, 1.0) * 40.0
    atr_score = min(atr_pct_val / (effective_atr_min * 2.5), 1.0) * 30.0
    momentum_score = min(vwap_dist_pct / 0.8, 1.0) * 30.0
    strength_score = round(rvol_score + atr_score + momentum_score, 1)

    if strength_score >= 70:
        strength_label = f"Strong ({strength_score})"
    elif strength_score >= 45:
        strength_label = f"Moderate ({strength_score})"
    else:
        strength_label = f"Weak ({strength_score})"

    is_buy = (
        (cmp_val > vwap_val)
        and (cmp_val > base_high)
        and (cmp_val > float(prev["High"]))
        and (55.0 <= rsi_val <= 72.0)
        and (rvol_val >= rvol_min)
        and (atr_pct_val >= effective_atr_min)
        and (room_to_supply_pct >= min_room_pct)
    )

    is_sell = (
        (cmp_val < vwap_val)
        and (cmp_val < base_low)
        and (cmp_val < float(prev["Low"]))
        and (28.0 <= rsi_val <= 45.0)
        and (rvol_val >= rvol_min)
        and (atr_pct_val >= effective_atr_min)
        and (room_to_demand_pct >= min_room_pct)
    )

    if is_buy:
        signal = "BUY"
        entry = base_high
        target_1pct = cmp_val * 1.0115
        stop_loss = max(demand_zone, cmp_val - atr_val)
        room_pct = room_to_supply_pct
    elif is_sell:
        signal = "SELL"
        entry = base_low
        target_1pct = cmp_val * 0.9885
        stop_loss = min(supply_zone, cmp_val + atr_val)
        room_pct = room_to_demand_pct
    else:
        return None

    return {
        "Signal": signal,
        "Strength": strength_label,
        "Strength_Score": strength_score,
        "CMP": round(cmp_val, 2),
        "Base_Range": f"{round(base_low, 2)} - {round(base_high, 2)}",
        "Move_vs_Base_%": round(move_from_base_pct, 2),
        "Entry_Trigger": round(entry, 2),
        "Target_1%": round(target_1pct, 2),
        "Stop_Loss": round(stop_loss, 2),
        "Demand_Zone": round(demand_zone, 2),
        "Supply_Zone": round(supply_zone, 2),
        "Clear_Room_%": round(room_pct, 2),
        "VWAP": round(vwap_val, 2),
        "RSI_14": round(rsi_val, 1),
        "RVOL": round(rvol_val, 2),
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
    atr_pct_min: float,
    base_bars: int,
    min_room_pct: float,
    batch_size: int = 150,
) -> tuple[pd.DataFrame, str]:
    scan_ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    rows = []
    total_batches = max(1, (len(tickers) + batch_size - 1) // batch_size)
    progress_bar = st.progress(0, text="Scanning NSE stocks...")

    for idx, i in enumerate(range(0, len(tickers), batch_size), start=1):
        batch = list(tickers[i : i + batch_size])
        progress_bar.progress(
            idx / total_batches,
            text=f"Scanning batch {idx}/{total_batches} ({min(i + batch_size, len(tickers))}/{len(tickers)} stocks)...",
        )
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

        for ticker in batch:
            try:
                df_t = raw[ticker] if isinstance(raw.columns, pd.MultiIndex) else raw
                if df_t.empty or df_t["Close"].dropna().empty:
                    continue

                res = analyze_stock(
                    df_t,
                    interval=interval,
                    rvol_min=rvol_min,
                    atr_pct_min=atr_pct_min,
                    base_bars=base_bars,
                    min_room_pct=min_room_pct,
                )
                if res is None:
                    continue

                if not (min_price <= res["CMP"] <= max_price):
                    continue

                rows.append({"Scanned_At_IST": scan_ts, "Symbol": ticker.replace(".NS", ""), **res})
            except Exception:
                continue

    progress_bar.empty()

    if not rows:
        return pd.DataFrame(), scan_ts

    df_out = (
        pd.DataFrame(rows)
        .sort_values(by=["Strength_Score", "RVOL"], ascending=[False, False])
        .reset_index(drop=True)
    )
    return df_out, scan_ts


def build_download_payload(df: pd.DataFrame) -> tuple[bytes, str, str]:
    ts = datetime.now(IST).strftime("%Y%m%d_%H%M")
    try:
        buf = BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="1Pct_Setups")
        return (
            buf.getvalue(),
            f"nse_1pct_setups_{ts}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except ModuleNotFoundError:
        return (
            df.to_csv(index=False).encode("utf-8"),
            f"nse_1pct_setups_{ts}.csv",
            "text/csv",
        )


st.set_page_config(page_title="NSE 1% Scanner", layout="wide")
st.subheader("NSE 1% Base & Zone Scanner")

all_nse_tickers, universe_source = fetch_all_nse_symbols()

auto_refresh = st.sidebar.checkbox("Auto-refresh every 60s", value=True)
interval = st.sidebar.selectbox("Candle Interval", ["5m", "15m", "1d"], index=0)
period = "6mo" if interval == "1d" else "5d"

col_p1, col_p2 = st.sidebar.columns(2)
min_price = col_p1.number_input("Min Price (₹)", min_value=1.0, max_value=10000.0, value=30.0, step=10.0)
max_price = col_p2.number_input("Max Price (₹)", min_value=50.0, max_value=50000.0, value=700.0, step=50.0)

base_bars = st.sidebar.slider("Opening Base Candles", min_value=1, max_value=6, value=3)
min_room_pct = st.sidebar.number_input("Min Clear Room to Zone (%)", min_value=0.5, max_value=5.0, value=1.15, step=0.1)
rvol_min = st.sidebar.slider("Min RVOL", min_value=1.0, max_value=5.0, value=1.5, step=0.1)
atr_pct_min = st.sidebar.number_input("Min ATR %", min_value=0.1, max_value=10.0, value=0.4, step=0.1)

signal_filter = st.sidebar.radio("Signal Filter", ["All Signals", "BUY Only", "SELL Only"], index=0)

if st.sidebar.button("Refresh Now"):
    st.cache_data.clear()


@st.fragment(run_every="60s" if auto_refresh else None)
def render_live_scanner():
    if not all_nse_tickers:
        st.error("Could not fetch NSE symbol list. Click 'Refresh Now' to retry.")
        return

    df_signals, last_scan_ist = run_scanner(
        tickers=tuple(all_nse_tickers),
        interval=interval,
        period=period,
        min_price=float(min_price),
        max_price=float(max_price),
        rvol_min=float(rvol_min),
        atr_pct_min=float(atr_pct_min),
        base_bars=int(base_bars),
        min_room_pct=float(min_room_pct),
    )

    status_label = "AUTO-REFRESH ON (60s)" if auto_refresh else "AUTO-REFRESH OFF"
    st.caption(f"Last Scan: **{last_scan_ist}** | TF: **{interval}** | Status: **{status_label}** | Universe: **{universe_source}**")

    if df_signals.empty:
        st.info("No NSE stocks currently meet the base breakout, demand/supply room, and strength criteria.")
    else:
        if signal_filter == "BUY Only":
            filtered = df_signals[df_signals["Signal"] == "BUY"]
        elif signal_filter == "SELL Only":
            filtered = df_signals[df_signals["Signal"] == "SELL"]
        else:
            filtered = df_signals

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Active Setups", len(filtered))
        m2.metric("BUY / SELL", f"{(filtered['Signal'] == 'BUY').sum()} / {(filtered['Signal'] == 'SELL').sum()}")
        m3.metric("Top Strength", f"{filtered['Strength_Score'].max():.1f}/100" if not filtered.empty else "—")
        m4.metric("Top RVOL", f"{filtered['RVOL'].max():.2f}x" if not filtered.empty else "—")

        display_cols = [
            "Scanned_At_IST",
            "Symbol",
            "Signal",
            "Strength",
            "CMP",
            "Base_Range",
            "Move_vs_Base_%",
            "Entry_Trigger",
            "Target_1%",
            "Stop_Loss",
            "Demand_Zone",
            "Supply_Zone",
            "Clear_Room_%",
            "VWAP",
            "RSI_14",
            "RVOL",
            "ATR_%",
        ]
        st.dataframe(filtered[display_cols], use_container_width=True, hide_index=True)

        if not filtered.empty:
            file_bytes, file_name, mime_type = build_download_payload(filtered[display_cols])
            st.download_button(
                label=f"Download Setups ({file_name.split('.')[-1].upper()})",
                data=file_bytes,
                file_name=file_name,
                mime=mime_type,
            )


render_live_scanner()
