from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
import yfinance as yf

st.set_page_config(page_title="NSE Opening-Base Movement Scanner", layout="wide")

st.title("⚡ NSE Opening-Base Price-Movement Scanner")
st.markdown(
    "Tracks **rising/falling candle opening bases** (`Open` slope progression + `LTP` vs. opening base + volume spike + ROC filter) with **no SMA, EMA, or VWAP**."
)

RAW_STOCKS = """KOTAKBANK,HDFCBANK,RELIANCE,BSE,ICICIBANK,TARIL,M&M,INFY,BAJAJ-AUTO,POLICYBZR,MARUTI,ADANIENSOL,BHARTIARTL,AXISBANK,TATASTEEL,LT,ADANIGREEN,APOLLOHOSP,TCS,SBIN,ADANIPOWER,MCX,COFORGE,ULTRACEMCO,ADANIENT,JIOFIN,EICHERMOT,SBILIFE,HINDALCO,BAJFINANCE,BHEL,FORTIS,SHRIRAMFIN,DIVISLAB,MAXHEALTH,TVSMOTOR,HEROMOTOCO,HCLTECH,ITC,KALYANKJIL,SUNPHARMA,DLF,GRASIM,TECHM,CGPOWER,BAJAJFINSV,BEL,JSWSTEEL,ADANIPORTS,POLYCAB,HYUNDAI,MOTHERSON,INDUSTOWER,VBL,HAL,DIXON,SWIGGY,COALINDIA,DRREDDY,TITAN,PFC,ASHOKLEY,WIPRO,INDIGO,ONGC,ZYDUSLIFE,INDHOTEL,POWERGRID,SONACOMS,CHOLAFIN,PERSISTENT,NAUKRI,RECLTD,MPHASIS,HDFCAMC,VEDL,NYKAA,DMART,LODHA,AUBANK,HINDUNILVR,ASIANPAINT,TRENT,LICI,GLENMARK,BOSCHLTD,BHARATFORG,HDFCLIFE,NESTLEIND,HAVELLS,BANKBARODA,SUZLON,PRESTIGE,OFSS,HINDPETRO,WAAREEENER,IDFCFIRSTB,BANDHANBNK,LTM,CUMMINSIND,LTF,ANGELONE,AUROPHARMA,HINDZINC,TATACONSUM,BRITANNIA,TORNTPHARM,BPCL,YESBANK,LUPIN,CANBK,CDSL,ABB,IOC,MFSL,MOTILALOFS,INDUSINDBK,NATIONALUM,ALKEM,MUTHOOTFIN,TATAPOWER,AMBUJACEM,MARICO,MAZDOCK,UNITDSPR,SHREECEM,UPL,NMDC,PIDILITIND,PNB,CIPLA,GAIL,REDINGTON,TIINDIA,LALPATHLAB,PHOENIXLTD,MANKIND,CAMS,TATAELXSI,BDL,ZEEL,OIL,IRFC,M&MFIN,KPITTECH,EXIDEIND,THERMAX,JINDALSTEL,GLAND,COCHINSHIP,BIOCON,DABUR,CROMPTON,SIEMENS,SAMMAANCAP,JSWENERGY,ESCORTS,UNOMINDA,GESHIP,AMBER,NCC,SRF,TEJASNET,EMAMILTD,HONASA,NAM-INDIA,GODREJPROP,KAJARIACER,NHPC,NAVINFLUOR,TATACHEM,COLPAL,KFINTECH,GODREJCP,IRCTC,JUBLFOOD,INOXWIND,BALKRISIND,VOLTAS,STARHEALTH,CYIENT,GRANULES,IPCALAB,PIRAMALFIN,NATCOPHARM,IREDA,SUPREMEIND,JSL,CASTROLIND,DELHIVERY,SBICARD,BALRAMCHIN,INDIANB,HUDCO,SHYAMMETL,OBEROIRLTY,MEDANTA,PETRONET,NBCC,CARBORUNIV,ATGL,BAJAJHFL,TATATECH,NH,ELECON,MRF,BAJAJHLDNG,COROMANDEL,ASTRAL,SCI,BEML,CONCOR,PVRINOX,SUMICHEM,IEX,POONAWALLA,IGL,MINDACORP,AAVAS,LTFOODS,ENDURANCE,TITAGARH,CANFINHOME,DEEPAKFERT,NIACL,PCBL,APOLLOTYRE,PIIND,HONAUT,ABSLAMC,LINDEINDIA,AJANTPHARM,PARADEEP,LTTS,ELGIEQUIP,SJVN,TRITURBINE,CESC,DEEPAKNTR,MGL,KEC,TATACOMM,GICRE,EIDPARRY,AARTIIND,RAILTEL,JBMA,USHAMART,HOMEFIRST,GLAXO,CONCORDBIO,TORNTPOWER,NTPCGREEN,SYNGENE,ABBOTINDIA,CHAMBLFERT,BRIGADE,BERGEPAINT,ACC,SUNDARMFIN,UBL,SCHAEFFLER,JKTYRE,BHARTIHEXA,CEATLTD,KPIL,JUBLINGREA,GILLETTE,CRISIL,ASAHIINDIA,TIMKEN,VTL,ATUL,DALBHARAT,AIAENG,KPRMILL,GODREJIND,SOBHA,INDIAMART,CIEINDIA,UCOBANK,IOB,BATAINDIA,ZYDUSWELL,FACT,RAMCOCEM,TRIDENT,UTIAMC,EIHOTEL,DOMS,ITI,CMPDI,COHANCE,JSWCEMENT,HEG"""

# Sidebar Controls
st.sidebar.header("⚡ Opening-Base Parameters")
auto_refresh = st.sidebar.toggle("Auto-Refresh Every 1 Min", value=True)

interval = st.sidebar.selectbox(
    "Candle Interval",
    ["1m", "5m", "15m"],
    index=0,
    help="Use 1m for fast opening/closing scalps (1–10 min holds); use 5m for 15–60 min trends.",
)
period_map = {"1m": "2d", "5m": "5d", "15m": "10d"}

base_candles = st.sidebar.slider(
    "Opening Base Candles",
    min_value=2,
    max_value=5,
    value=3,
    help="Number of prior completed candles used to project the rising/falling Opening Price Base.",
)
roc_period = st.sidebar.number_input("ROC Period (Candles)", min_value=1, max_value=50, value=5)
roc_thresh = st.sidebar.number_input(
    "ROC Threshold (%)",
    min_value=0.05,
    max_value=20.0,
    value=0.25,
    step=0.05,
    format="%.2f",
    help="Lowered to 0.25% default to capture fast intraday bursts (+0.15% to +0.75%).",
)
vol_mult = st.sidebar.slider("Min Volume Spike (x Avg)", min_value=1.0, max_value=4.0, value=1.5, step=0.1)
atr_sl_mult = st.sidebar.slider("ATR Stop-Loss Multiplier", min_value=0.5, max_value=3.0, value=1.0, step=0.25)
atr_tgt_mult = st.sidebar.slider("ATR Target Multiplier", min_value=0.5, max_value=4.0, value=1.5, step=0.25)
strict_mono = st.sidebar.checkbox(
    "Require Strict Monotonic Opens",
    value=False,
    help="Unchecked uses linear regression slope of opens (more resilient to flat opens).",
)
stock_input = st.sidebar.text_area("Watchlist", value=RAW_STOCKS, height=130)


def calc_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high_low = df["High"] - df["Low"]
    high_close = (df["High"] - df["Close"].shift(1)).abs()
    low_close = (df["Low"] - df["Close"].shift(1)).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def calc_roc(series: pd.Series, period: int = 5) -> pd.Series:
    prev = series.shift(period).replace(0, np.nan)
    return ((series - prev) / prev) * 100


def project_opening_base(opens: pd.Series) -> tuple[float, float]:
    """Fits a linear trend across the prior N candle opens and projects the next base level."""
    y = np.asarray(opens, dtype=float)
    x = np.arange(len(y), dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    projected_base = slope * len(y) + intercept
    return float(projected_base), float(slope)


def extract_ticker_df(raw_data: pd.DataFrame, ticker: str, single_ticker: bool) -> pd.DataFrame:
    """Safely extracts OHLCV DataFrame across single-ticker and MultiIndex yfinance outputs."""
    if raw_data is None or raw_data.empty:
        return pd.DataFrame()

    if single_ticker:
        df = raw_data.copy()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        return df

    if isinstance(raw_data.columns, pd.MultiIndex):
        lvl0 = raw_data.columns.get_level_values(0)
        lvl1 = raw_data.columns.get_level_values(1)
        if ticker in lvl0:
            return raw_data[ticker].copy()
        if ticker in lvl1:
            return raw_data.xs(ticker, axis=1, level=1).copy()

    return pd.DataFrame()


@st.cache_data(ttl=50)
def scan_opening_base(
    symbols: list[str],
    tf: str,
    n_base: int,
    roc_p: int,
    roc_lim: float,
    vol_thresh: float,
    sl_k: float,
    tgt_k: float,
    require_strict: bool,
) -> pd.DataFrame:
    clean_syms = list(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))
    tickers = [f"{s}.NS" if not s.endswith(".NS") else s for s in clean_syms]
    if not tickers:
        return pd.DataFrame()

    data = yf.download(
        tickers,
        period=period_map[tf],
        interval=tf,
        group_by="ticker",
        threads=True,
        progress=False,
    )

    single_ticker = len(tickers) == 1
    rows = []

    for ticker in tickers:
        try:
            df = extract_ticker_df(data, ticker, single_ticker)
            if df.empty or not {"Open", "High", "Low", "Close", "Volume"}.issubset(df.columns):
                continue

            df = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
            if len(df) < max(20, n_base + 2, roc_p + 2):
                continue

            df["ATR"] = calc_atr(df, 14)
            df["ROC"] = calc_roc(df["Close"], roc_p)
            df["Vol_Avg"] = df["Volume"].rolling(20).mean()
            df["Vol_Ratio"] = df["Volume"] / df["Vol_Avg"].replace(0, np.nan)
            df["Candle_Pct"] = ((df["Close"] - df["Open"]) / df["Open"].replace(0, np.nan)) * 100

            last = df.iloc[-1]
            base_opens = df["Open"].iloc[-(n_base + 1):-1]
            prev_open = float(df["Open"].iloc[-2])
            curr_open = float(last["Open"])
            price = float(last["Close"])

            base_line, base_slope = project_opening_base(base_opens)
            base_slope_pct = (base_slope / base_line) * 100 if base_line else 0.0

            atr = float(last["ATR"]) if pd.notna(last["ATR"]) else price * 0.004
            roc_val = float(last["ROC"]) if pd.notna(last["ROC"]) else 0.0
            vol_r = float(last["Vol_Ratio"]) if pd.notna(last["Vol_Ratio"]) else 0.0
            c_pct = float(last["Candle_Pct"]) if pd.notna(last["Candle_Pct"]) else 0.0

            if require_strict:
                rising_opens = bool((np.diff(base_opens.values) > 0).all()) and (curr_open >= prev_open)
                falling_opens = bool((np.diff(base_opens.values) < 0).all()) and (curr_open <= prev_open)
            else:
                rising_opens = (base_slope > 0) and (curr_open >= base_line * 0.999)
                falling_opens = (base_slope < 0) and (curr_open <= base_line * 1.001)

            above_base = (price > prev_open) and (price > base_line)
            below_base = (price < prev_open) and (price < base_line)

            action = "WAIT"
            stop_loss = np.nan
            target = np.nan

            if rising_opens and above_base and vol_r >= vol_thresh and (roc_val > roc_lim):
                action = "BUY (LONG)"
                stop_loss = round(min(base_line, price - atr * sl_k), 2)
                target = round(price + atr * tgt_k, 2)
            elif falling_opens and below_base and vol_r >= vol_thresh and (roc_val < -roc_lim):
                action = "SELL (SHORT)"
                stop_loss = round(max(base_line, price + atr * sl_k), 2)
                target = round(price - atr * tgt_k, 2)
            elif abs(roc_val) > roc_lim and vol_r >= vol_thresh:
                action = "SPIKE WATCH"

            if action != "WAIT":
                rows.append(
                    {
                        "Symbol": ticker.replace(".NS", ""),
                        "Action": action,
                        "LTP (₹)": round(price, 2),
                        "Base Line (₹)": round(base_line, 2),
                        "Prev Open (₹)": round(prev_open, 2),
                        "Stop Loss (₹)": stop_loss,
                        "Target (₹)": target,
                        "Base Slope %": round(base_slope_pct, 3),
                        "ROC %": round(roc_val, 2),
                        "Candle %": round(c_pct, 2),
                        "Vol Spike (x)": round(vol_r, 2),
                    }
                )
        except Exception:
            continue

    return pd.DataFrame(rows)


def render_scanner():
    col_btn, col_ts = st.columns([1, 3])
    with col_btn:
        manual_scan = st.button("⚡ Scan Now", type="primary")

    if manual_scan:
        scan_opening_base.clear()

    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S IST")
    with col_ts:
        status_mode = "Auto-refreshing every 60s" if auto_refresh else "Manual mode"
        st.caption(
            f"🕒 **Last Scan Timestamp:** `{ist_now}` | **Interval:** `{interval}` | "
            f"**Base Candles:** `{base_candles}` | **ROC:** `{roc_period}p > ±{roc_thresh:.2f}%` | **Mode:** `{status_mode}`"
        )

    with st.spinner(f"Scanning {interval} candles across watchlist..."):
        out = scan_opening_base(
            stock_input.split(","),
            interval,
            base_candles,
            roc_period,
            roc_thresh,
            vol_mult,
            atr_sl_mult,
            atr_tgt_mult,
            strict_mono,
        )

    if out.empty:
        st.info(f"No active opening-base signals match your criteria as of {ist_now}.")
        return

    longs = out[out["Action"] == "BUY (LONG)"].sort_values(by=["Vol Spike (x)", "ROC %"], ascending=False)
    shorts = out[out["Action"] == "SELL (SHORT)"].sort_values(by=["Vol Spike (x)", "ROC %"], ascending=[False, True])

    c1, c2, c3 = st.columns(3)
    c1.metric("🟢 Buy Setups", len(longs))
    c2.metric("🔴 Sell / Short Setups", len(shorts))
    c3.metric("⚡ Total Active Alerts", len(out))

    st.subheader("🟢 BUY Setups (Rising Opening Base + LTP Above Base)")
    st.dataframe(longs, use_container_width=True, hide_index=True)

    st.subheader("🔴 SELL / SHORT Setups (Falling Opening Base + LTP Below Base)")
    st.dataframe(shorts, use_container_width=True, hide_index=True)

    st.subheader("📋 All Active Signals & Spikes")
    st.dataframe(out, use_container_width=True, hide_index=True)


if auto_refresh:
    @st.fragment(run_every=60)
    def auto_scanner_fragment():
        render_scanner()

    auto_scanner_fragment()
else:
    render_scanner()

