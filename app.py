from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from io import BytesIO, StringIO
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import streamlit as st
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")


@st.cache_data(ttl=86400, show_spinner="Fetching NSE equity symbol list...")
def fetch_nse_symbols() -> tuple[list[str], str]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/csv,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": "https://www.nseindia.com/market-data/securities-available-for-trading",
    }

    try:
        session = requests.Session()
        session.get("https://www.nseindia.com", headers=headers, timeout=6)
        resp = session.get(
            "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
            headers=headers,
            timeout=10,
        )
        if resp.status_code == 200 and "SYMBOL" in resp.text:
            df_eq = pd.read_csv(StringIO(resp.text))
            df_eq.columns = [c.strip().upper() for c in df_eq.columns]
            if "SERIES" in df_eq.columns:
                df_eq = df_eq[df_eq["SERIES"].astype(str).str.strip() == "EQ"]
            syms = sorted(
                {f"{str(s).strip()}.NS" for s in df_eq["SYMBOL"].dropna() if str(s).strip()}
            )
            if len(syms) > 500:
                return syms, f"NSE All-Equity ({len(syms)} stocks)"
    except Exception:
        pass

    try:
        resp_tm = requests.get(
            "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
            headers={"User-Agent": headers["User-Agent"]},
            timeout=10,
        )
        if resp_tm.status_code == 200 and "Symbol" in resp_tm.text:
            df_tm = pd.read_csv(StringIO(resp_tm.text))
            syms = sorted(
                {f"{str(s).strip()}.NS" for s in df_tm["Symbol"].dropna() if str(s).strip()}
            )
            if syms:
                return syms, f"Nifty Total Market ({len(syms)} stocks)"
    except Exception:
        pass

    return [], "Symbol fetch failed"


def detect_demand_supply_zones(df: pd.DataFrame, current_price: float, lookback: int = 35) -> tuple[float, float]:
    recent = df.tail(lookback)
    if len(recent) < 5:
        return np.nan, np.nan

    highs = recent["High"].to_numpy()
    lows = recent["Low"].to_numpy()

    swing_high_mask = (highs[1:-1] >= highs[:-2]) & (highs[1:-1] >= highs[2:])
    swing_low_mask = (lows[1:-1] <= lows[:-2]) & (lows[1:-1] <= lows[2:])

    swing_highs = highs[1:-1][swing_high_mask]
    swing_lows = lows[1:-1][swing_low_mask]

    above = swing_highs[swing_highs > current_price]
    below = swing_lows[swing_lows < current_price]

    supply = float(above.min()) if above.size > 0 else float(highs.max())
    demand = float(below.max()) if below.size > 0 else float(lows.min())

    rng = float(highs.max() - lows.min())
    if supply <= current_price:
        supply = current_price + max(rng, current_price * 0.015)
    if demand >= current_price:
        demand = current_price - max(rng, current_price * 0.015)

    return demand, supply


def analyze_high_volume_stock(
    df: pd.DataFrame,
    interval: str,
    min_price: float,
    max_price: float,
    min_vol: int,
    rvol_min: float,
    atr_pct_min: float,
    base_bars: int,
    min_room_pct: float,
) -> dict | None:
    if df is None or df.empty or "Close" not in df.columns:
        return None

    data = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
    if len(data) < 22:
        return None

    latest = data.iloc[-1]
    cmp_val = float(latest["Close"])
    vol_val = float(latest["Volume"])

    # Fast early exits on price and raw volume before heavy indicator math
    if not (min_price <= cmp_val <= max_price) or vol_val < min_vol:
        return None

    # Fast RVOL check first
    avg_vol_20 = float(data["Volume"].iloc[-21:-1].mean())
    if not avg_vol_20 or np.isnan(avg_vol_20):
        return None
    rvol_val = vol_val / avg_vol_20
    if rvol_val < rvol_min:
        return None

    # Session VWAP & Base
    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    if interval == "1d":
        rolling_pv = (typical_price * data["Volume"]).rolling(20).sum()
        rolling_v = data["Volume"].rolling(20).sum().replace(0, np.nan)
        vwap_val = float((rolling_pv / rolling_v).iloc[-1])
        base_slice = data.iloc[-2:-1]
    elif isinstance(data.index, pd.DatetimeIndex):
        ist_idx = data.index.tz_convert(IST) if data.index.tz is not None else data.index.tz_localize(IST)
        session_dates = ist_idx.date
        latest_date = session_dates[-1]
        today_df = data[session_dates == latest_date]

        pv = typical_price * data["Volume"]
        cum_pv = pv.groupby(session_dates).cumsum()
        cum_vol = data["Volume"].groupby(session_dates).cumsum().replace(0, np.nan)
        vwap_val = float((cum_pv / cum_vol).iloc[-1])
        base_slice = today_df.iloc[: min(base_bars, len(today_df))]
    else:
        vwap_val = float(((typical_price * data["Volume"]).cumsum() / data["Volume"].cumsum().replace(0, np.nan)).iloc[-1])
        base_slice = data.iloc[-2:-1]

    if np.isnan(vwap_val) or base_slice.empty:
        return None

    base_high = float(base_slice["High"].max())
    base_low = float(base_slice["Low"].min())
    base_mid = (base_high + base_low) / 2.0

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

    prev = data.iloc[-2]
    demand_zone, supply_zone = detect_demand_supply_zones(data.iloc[:-1], cmp_val, lookback=35)
    room_to_supply_pct = ((supply_zone - cmp_val) / cmp_val) * 100.0
    room_to_demand_pct = ((cmp_val - demand_zone) / cmp_val) * 100.0

    move_from_base_pct = ((cmp_val - base_mid) / base_mid) * 100.0
    vwap_dist_pct = abs((cmp_val - vwap_val) / vwap_val) * 100.0

    # Movement Strength Score (0 - 100)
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
        and (room_to_supply_pct >= min_room_pct)
    )
    is_sell = (
        (cmp_val < vwap_val)
        and (cmp_val < base_low)
        and (cmp_val < float(prev["Low"]))
        and (28.0 <= rsi_val <= 45.0)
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
        "Volume": int(vol_val),
        "RVOL": round(rvol_val, 2),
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
        "ATR_%": round(atr_pct_val, 2),
    }


def _fetch_and_scan_batch(
    batch: list[str],
    interval: str,
    period: str,
    min_price: float,
    max_price: float,
    min_vol: int,
    rvol_min: float,
    atr_pct_min: float,
    base_bars: int,
    min_room_pct: float,
    scan_ts: str,
) -> list[dict]:
    batch_rows: list[dict] = []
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
        return batch_rows

    is_multi = isinstance(raw.columns, pd.MultiIndex)
    for ticker in batch:
        try:
            df_t = raw[ticker] if is_multi else raw
            res = analyze_high_volume_stock(
                df_t,
                interval=interval,
                min_price=min_price,
                max_price=max_price,
                min_vol=min_vol,
                rvol_min=rvol_min,
                atr_pct_min=atr_pct_min,
                base_bars=base_bars,
                min_room_pct=min_room_pct,
            )
            if res is not None:
                batch_rows.append({"Scanned_At_IST": scan_ts, "Symbol": ticker.replace(".NS", ""), **res})
        except Exception:
            continue
    return batch_rows


@st.cache_data(ttl=55, show_spinner=False)
def run_fast_scanner(
    tickers: tuple[str, ...],
    interval: str,
    period: str,
    min_price: float,
    max_price: float,
    min_vol: int,
    rvol_min: float,
    atr_pct_min: float,
    base_bars: int,
    min_room_pct: float,
    batch_size: int = 200,
) -> tuple[pd.DataFrame, str]:
    scan_ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    batches = [list(tickers[i : i + batch_size]) for i in range(0, len(tickers), batch_size)]
    all_rows: list[dict] = []

    progress = st.progress(0, text="Scanning high-volume NSE stocks...")
    completed = 0

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(
                _fetch_and_scan_batch,
                b,
                interval,
                period,
                min_price,
                max_price,
                min_vol,
                rvol_min,
                atr_pct_min,
                base_bars,
                min_room_pct,
                scan_ts,
            )
            for b in batches
        ]
        for fut in as_completed(futures):
            completed += 1
            progress.progress(completed / max(1, len(batches)), text=f"Completed {completed}/{len(batches)} batches...")
            all_rows.extend(fut.result())

    progress.empty()
    if not all_rows:
        return pd.DataFrame(), scan_ts

    df_out = (
        pd.DataFrame(all_rows)
        .sort_values(by=["Strength_Score", "RVOL", "Volume"], ascending=[False, False, False])
        .reset_index(drop=True)
    )
    return df_out, scan_ts


def build_download_payload(df: pd.DataFrame) -> tuple[bytes, str, str]:
    ts = datetime.now(IST).strftime("%Y%m%d_%H%M")
    try:
        buf = BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="1Pct_Setups")
        return buf.getvalue(), f"nse_1pct_setups_{ts}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except ModuleNotFoundError:
        return df.to_csv(index=False).encode("utf-8"), f"nse_1pct_setups_{ts}.csv", "text/csv"


st.set_page_config(page_title="NSE 1% Scanner", layout="wide")
st.subheader("NSE 1% Base & Zone Scanner")

all_nse_tickers, universe_source = fetch_nse_symbols()

auto_refresh = st.sidebar.checkbox("Auto-refresh every 60s", value=True)
interval = st.sidebar.selectbox("Candle Interval", ["5m", "15m", "1d"], index=0)
period = "6mo" if interval == "1d" else "2d"

col_p1, col_p2 = st.sidebar.columns(2)
min_price = col_p1.number_input("Min Price (₹)", min_value=1.0, max_value=10000.0, value=30.0, step=10.0)
max_price = col_p2.number_input("Max Price (₹)", min_value=50.0, max_value=50000.0, value=700.0, step=50.0)

min_vol = st.sidebar.number_input("Min Latest Bar Volume", min_value=0, max_value=10_000_000, value=50_000, step=10_000)
rvol_min = st.sidebar.slider("Min RVOL", min_value=1.0, max_value=5.0, value=1.5, step=0.1)
base_bars = st.sidebar.slider("Opening Base Candles", min_value=1, max_value=6, value=3)
min_room_pct = st.sidebar.number_input("Min Clear Room to Zone (%)", min_value=0.5, max_value=5.0, value=1.15, step=0.1)
atr_pct_min = st.sidebar.number_input("Min ATR %", min_value=0.1, max_value=10.0, value=0.4, step=0.1)
signal_filter = st.sidebar.radio("Signal Filter", ["All Signals", "BUY Only", "SELL Only"], index=0)

if st.sidebar.button("Refresh Now"):
    st.cache_data.clear()


@st.fragment(run_every="60s" if auto_refresh else None)
def render_live_scanner():
    if not all_nse_tickers:
        st.error("Could not fetch NSE symbol list. Click 'Refresh Now' to retry.")
        return

    df_signals, last_scan_ist = run_fast_scanner(
        tickers=tuple(all_nse_tickers),
        interval=interval,
        period=period,
        min_price=float(min_price),
        max_price=float(max_price),
        min_vol=int(min_vol),
        rvol_min=float(rvol_min),
        atr_pct_min=float(atr_pct_min),
        base_bars=int(base_bars),
        min_room_pct=float(min_room_pct),
    )

    status_label = "AUTO-REFRESH ON (60s)" if auto_refresh else "AUTO-REFRESH OFF"
    st.caption(
        f"Last Scan: **{last_scan_ist}** | TF: **{interval}** ({period}) | "
        f"Status: **{status_label}** | Universe: **{universe_source}**"
    )

    if df_signals.empty:
        st.info("No high-volume NSE stocks currently match all filters.")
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
            "Volume",
            "RVOL",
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
