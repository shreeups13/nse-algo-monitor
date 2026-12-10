import time
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
import yfinance as yf

# ==========================================
# 1. PAGE CONFIG & IST CLOCK
# ==========================================
st.set_page_config(page_title="NSE Early-Stage Breakout Engine", layout="wide")

IST = ZoneInfo("Asia/Kolkata")
now_ist = datetime.now(IST)

# ==========================================
# 2. WATCHLIST (292 NSE SYMBOLS)
# ==========================================
RAW_SYMBOLS = """
KOTAKBANK,HDFCBANK,RELIANCE,BSE,ICICIBANK,TARIL,M&M,INFY,BAJAJ-AUTO,POLICYBZR,MARUTI,ADANIENSOL,BHARTIARTL,AXISBANK,TATASTEEL,LT,ADANIGREEN,APOLLOHOSP,TCS,SBIN,ADANIPOWER,MCX,COFORGE,ULTRACEMCO,ADANIENT,JIOFIN,EICHERMOT,SBILIFE,HINDALCO,BAJFINANCE,BHEL,FORTIS,SHRIRAMFIN,DIVISLAB,MAXHEALTH,TVSMOTOR,HEROMOTOCO,HCLTECH,ITC,KALYANKJIL,SUNPHARMA,DLF,GRASIM,TECHM,CGPOWER,BAJAJFINSV,BEL,JSWSTEEL,ADANIPORTS,POLYCAB,HYUNDAI,MOTHERSON,INDUSTOWER,VBL,HAL,DIXON,SWIGGY,COALINDIA,DRREDDY,TITAN,PFC,ASHOKLEY,WIPRO,INDIGO,ONGC,ZYDUSLIFE,INDHOTEL,POWERGRID,SONACOMS,CHOLAFIN,PERSISTENT,NAUKRI,RECLTD,MPHASIS,HDFCAMC,VEDL,NYKAA,DMART,LODHA,AUBANK,HINDUNILVR,ASIANPAINT,TRENT,LICI,GLENMARK,BOSCHLTD,BHARATFORG,HDFCLIFE,NESTLEIND,HAVELLS,BANKBARODA,SUZLON,PRESTIGE,OFSS,HINDPETRO,WAAREEENER,IDFCFIRSTB,BANDHANBNK,LTM,CUMMINSIND,LTF,ANGELONE,AUROPHARMA,HINDZINC,TATACONSUM,BRITANNIA,TORNTPHARM,BPCL,YESBANK,LUPIN,CANBK,CDSL,ABB,IOC,MFSL,MOTILALOFS,INDUSINDBK,NATIONALUM,ALKEM,MUTHOOTFIN,TATAPOWER,AMBUJACEM,MARICO,MAZDOCK,UNITDSPR,SHREECEM,UPL,NMDC,PIDILITIND,PNB,CIPLA,GAIL,REDINGTON,TIINDIA,LALPATHLAB,PHOENIXLTD,MANKIND,CAMS,TATAELXSI,BDL,ZEEL,OIL,IRFC,M&MFIN,KPITTECH,EXIDEIND,THERMAX,JINDALSTEL,GLAND,COCHINSHIP,BIOCON,DABUR,CROMPTON,SIEMENS,SAMMAANCAP,JSWENERGY,ESCORTS,UNOMINDA,GESHIP,AMBER,NCC,SRF,TEJASNET,EMAMILTD,HONASA,NAM-INDIA,GODREJPROP,KAJARIACER,NHPC,NAVINFLUOR,TATACHEM,COLPAL,KFINTECH,GODREJCP,IRCTC,JUBLFOOD,INOXWIND,BALKRISIND,VOLTAS,STARHEALTH,CYIENT,GRANULES,IPCALAB,PIRAMALFIN,NATCOPHARM,IREDA,SUPREMEIND,JSL,CASTROLIND,DELHIVERY,SBICARD,BALRAMCHIN,INDIANB,HUDCO,SHYAMMETL,OBEROIRLTY,MEDANTA,PETRONET,NBCC,CARBORUNIV,ATGL,BAJAJHFL,TATATECH,NH,ELECON,MRF,BAJAJHLDNG,COROMANDEL,ASTRAL,SCI,BEML,CONCOR,PVRINOX,SUMICHEM,IEX,POONAWALLA,IGL,MINDACORP,AAVAS,LTFOODS,ENDURANCE,TITAGARH,CANFINHOME,DEEPAKFERT,NIACL,PCBL,APOLLOTYRE,PIIND,HONAUT,ABSLAMC,LINDEINDIA,AJANTPHARM,PARADEEP,LTTS,ELGIEQUIP,SJVN,TRITURBINE,CESC,DEEPAKNTR,MGL,KEC,TATACOMM,GICRE,EIDPARRY,AARTIIND,RAILTEL,JBMA,USHAMART,HOMEFIRST,GLAXO,CONCORDBIO,TORNTPOWER,NTPCGREEN,SYNGENE,ABBOTINDIA,CHAMBLFERT,BRIGADE,BERGEPAINT,ACC,SUNDARMFIN,UBL,SCHAEFFLER,JKTYRE,BHARTIHEXA,CEATLTD,KPIL,JUBLINGREA,GILLETTE,CRISIL,ASAHIINDIA,TIMKEN,VTL,ATUL,DALBHARAT,AIAENG,KPRMILL,GODREJIND,SOBHA,INDIAMART,CIEINDIA,UCOBANK,IOB,BATAINDIA,ZYDUSWELL,FACT,RAMCOCEM,TRIDENT,UTIAMC,EIHOTEL,DOMS,ITI
"""
TICKERS = [f"{s.strip()}.NS" for s in RAW_SYMBOLS.replace("\n", "").split(",") if s.strip()]

# ==========================================
# 3. SIDEBAR PARAMETERS
# ==========================================
st.sidebar.header("⚙️ Early-Stage Scanner Filters")
auto_refresh_enabled = st.sidebar.checkbox("Auto-Refresh Every 60s", value=True)
min_roc_5m = st.sidebar.number_input("Min 5m ROC(5) % (Trigger)", value=1.36, step=0.10)
max_day_gain = st.sidebar.number_input("Max % Gain Cap (Avoid Late Chasing)", value=8.50, step=0.50)
min_rvol = st.sidebar.number_input("Min 5m RVOL (Volume Surge)", value=2.50, step=0.25)
max_base_range = st.sidebar.number_input("Max Prior-Close Base Range %", value=1.00, step=0.10)
require_htf_trend = st.sidebar.checkbox("Require Daily Price > 50 & 200 EMA", value=True)
require_htf_roc = st.sidebar.checkbox("Require Daily ROC(10) > 1.36%", value=False)
only_active_entry = st.sidebar.checkbox("Show Only Active Trades (CMP > Entry)", value=False)

if st.sidebar.button("🔄 Scan Now"):
    st.cache_data.clear()
    st.rerun()

# ==========================================
# 4. DATA FETCHING & INDICATOR ENGINE
# ==========================================
@st.cache_data(ttl=55, show_spinner=False)
def fetch_market_data(tickers):
    daily_df = yf.download(
        tickers, period="1y", interval="1d", group_by="ticker", threads=True, progress=False
    )
    intra_df = yf.download(
        tickers, period="5d", interval="5m", group_by="ticker", threads=True, progress=False
    )
    return daily_df, intra_df


def extract_ticker_df(multi_df, ticker):
    try:
        if isinstance(multi_df.columns, pd.MultiIndex):
            if ticker in multi_df.columns.get_level_values(0):
                return multi_df[ticker].dropna(how="all")
        return pd.DataFrame()
    except Exception:
        return pd.DataFrame()


def analyze_stock(ticker, d_df, i_df):
    if d_df.empty or i_df.empty or len(d_df) < 200 or len(i_df) < 30:
        return None

    # --- A. Daily HTF Filters ---
    d_close = d_df["Close"].dropna()
    if len(d_close) < 200:
        return None

    ema50 = d_close.ewm(span=50, adjust=False).mean().iloc[-1]
    ema200 = d_close.ewm(span=200, adjust=False).mean().iloc[-1]
    daily_roc10 = (
        ((d_close.iloc[-1] - d_close.iloc[-11]) / d_close.iloc[-11]) * 100
        if len(d_close) >= 11 and d_close.iloc[-11] != 0
        else 0.0
    )

    # --- B. 5-Min Intraday Setup ---
    work_df = i_df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
    if len(work_df) < 30:
        return None

    if work_df.index.tz is None:
        work_df.index = work_df.index.tz_localize("UTC").tz_convert(IST)
    else:
        work_df.index = work_df.index.tz_convert(IST)

    dates = work_df.index.date
    latest_date = dates[-1]
    today_df = work_df[dates == latest_date]
    prev_df = work_df[dates < latest_date]

    if len(today_df) < 2 or len(prev_df) < 10:
        return None

    ref_prev_close = float(prev_df["Close"].iloc[-1])
    cmp = float(today_df["Close"].iloc[-1])
    if ref_prev_close <= 0 or cmp <= 0:
        return None

    day_chg_pct = ((cmp - ref_prev_close) / ref_prev_close) * 100

    # Prior Session Base Compression (last 6 candles = 30 mins of previous day)
    base_window = prev_df.tail(6)
    base_high = float(base_window["High"].max())
    base_low = float(base_window["Low"].min())
    base_range_pct = ((base_high - base_low) / base_low) * 100 if base_low > 0 else 999.0

    # 5-Min ROC(5) & ROC(3)
    c_now = float(work_df["Close"].iloc[-1])
    c_5 = float(work_df["Close"].iloc[-6]) if len(work_df) >= 6 else c_now
    c_3 = float(work_df["Close"].iloc[-4]) if len(work_df) >= 4 else c_now
    roc_5m = ((c_now - c_5) / c_5) * 100 if c_5 != 0 else 0.0
    roc_3m = ((c_now - c_3) / c_3) * 100 if c_3 != 0 else 0.0

    # 5-Min Relative Volume (RVOL)
    avg_vol_20 = float(work_df["Volume"].iloc[-21:-1].mean())
    curr_vol = float(work_df["Volume"].iloc[-1])
    rvol = (curr_vol / avg_vol_20) if avg_vol_20 > 0 else 0.0

    # 5-Min Candle Strength & Break of Structure (BOS)
    last_candle = today_df.iloc[-1]
    prev_candle = today_df.iloc[-2]
    c_open = float(last_candle["Open"])
    c_high = float(last_candle["High"])
    c_low = float(last_candle["Low"])
    c_close = float(last_candle["Close"])
    prev_high = float(prev_candle["High"])

    candle_range = c_high - c_low
    body_ratio = abs(c_close - c_open) / candle_range if candle_range > 0 else 0.0
    is_green = c_close > c_open
    is_bos = (c_close > prev_high) and (cmp > base_high)

    # ATR(14) on 5m (scaled ~1.73x for 15m volatility buffer)
    high_low = work_df["High"] - work_df["Low"]
    high_prev_close = (work_df["High"] - work_df["Close"].shift(1)).abs()
    low_prev_close = (work_df["Low"] - work_df["Close"].shift(1)).abs()
    tr = pd.concat([high_low, high_prev_close, low_prev_close], axis=1).max(axis=1)
    atr_5m = float(tr.rolling(14).mean().iloc[-1])
    atr_15m_est = atr_5m * 1.73 if not np.isnan(atr_5m) else 0.0

    # Execution Levels
    entry_price = round(c_high + (0.0005 * cmp), 2)
    stop_loss = round(min(base_low, float(today_df["Low"].min())) - (0.5 * atr_15m_est), 2)
    risk = max(entry_price - stop_loss, 0.05)
    target_1 = round(entry_price + (2.0 * risk), 2)
    target_2 = round(entry_price + (3.5 * risk), 2)

    # Filter Evaluation
    htf_trend_ok = (cmp > float(ema50)) and (cmp > float(ema200))
    htf_roc_ok = float(daily_roc10) > 1.36

    if require_htf_trend and not htf_trend_ok:
        return None
    if require_htf_roc and not htf_roc_ok:
        return None
    if not (is_green and is_bos and body_ratio >= 0.55):
        return None
    if roc_5m < min_roc_5m or day_chg_pct > max_day_gain:
        return None
    if rvol < min_rvol or base_range_pct > max_base_range:
        return None

    stage = "EARLY IGNITION (1-3%)" if day_chg_pct <= 3.5 else "ACTIVE EXPANSION (3.5-8.5%)"

    return {
        "Symbol": ticker.replace(".NS", ""),
        "Stage": stage,
        "CMP": round(cmp, 2),
        "Day Chg %": round(day_chg_pct, 2),
        "5m ROC(5) %": round(roc_5m, 2),
        "5m ROC(3) %": round(roc_3m, 2),
        "5m RVOL": round(rvol, 2),
        "Base Range %": round(base_range_pct, 2),
        "Daily ROC(10) %": round(float(daily_roc10), 2),
        "HTF EMA": "BULLISH" if htf_trend_ok else "MIXED",
        "Entry Trigger": entry_price,
        "Stop Loss": stop_loss,
        "Target 1 (1:2)": target_1,
        "Target 2 (1:3.5)": target_2,
        "Signal Time (IST)": today_df.index[-1].strftime("%H:%M:%S"),
    }


# ==========================================
# 5. DASHBOARD UI
# ==========================================
st.title("⚡ NSE Early-Stage Opening-Base Breakout Scanner")
st.caption(
    f"Last Scan: **{now_ist.strftime('%d-%b-%Y %H:%M:%S IST')}** | "
    f"Universe: **{len(TICKERS)} NSE Stocks** | "
    f"Refresh Mode: **{'Auto 60s' if auto_refresh_enabled else 'Manual'}**"
)

with st.spinner("Scanning 292 NSE stocks for tight-base breakouts, RVOL surges & ROC velocity..."):
    daily_data, intra_data = fetch_market_data(TICKERS)
    results = []
    for t in TICKERS:
        d_sub = extract_ticker_df(daily_data, t)
        i_sub = extract_ticker_df(intra_data, t)
        res = analyze_stock(t, d_sub, i_sub)
        if res:
            results.append(res)

df_res = pd.DataFrame(results)

if not df_res.empty:
    if only_active_entry:
        df_res = df_res[df_res["CMP"] > df_res["Entry Trigger"]]

    df_res = df_res.sort_values(by=["5m RVOL", "5m ROC(5) %"], ascending=False).reset_index(drop=True)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Breakout Candidates", len(df_res))
    col2.metric("Early Ignition (<3.5%)", int((df_res["Day Chg %"] <= 3.5).sum()))
    col3.metric("Top 5m RVOL", f"{df_res['5m RVOL'].max()}x")
    col4.metric("Top 5m ROC(5)", f"{df_res['5m ROC(5) %'].max()}%")

    st.dataframe(
        df_res,
        use_container_width=True,
        hide_index=True,
        column_config={
            "CMP": st.column_config.NumberColumn(format="₹%.2f"),
            "Entry Trigger": st.column_config.NumberColumn(format="₹%.2f"),
            "Stop Loss": st.column_config.NumberColumn(format="₹%.2f"),
            "Target 1 (1:2)": st.column_config.NumberColumn(format="₹%.2f"),
            "Target 2 (1:3.5)": st.column_config.NumberColumn(format="₹%.2f"),
            "Day Chg %": st.column_config.NumberColumn(format="%.2f%%"),
            "5m ROC(5) %": st.column_config.NumberColumn(format="%.2f%%"),
            "5m ROC(3) %": st.column_config.NumberColumn(format="%.2f%%"),
            "5m RVOL": st.column_config.NumberColumn(format="%.2fx"),
        },
    )

    csv_data = df_res.to_csv(index=False).encode("utf-8")
    st.download_button(
        label="📥 Download Breakout Signals (CSV)",
        data=csv_data,
        file_name=f"nse_early_breakouts_{now_ist.strftime('%Y%m%d_%H%M')}.csv",
        mime="text/csv",
    )
else:
    st.info(
        "No stocks currently match all early-stage opening-base breakout criteria. "
        "Try relaxing `Max Prior-Close Base Range %` or `Min 5m RVOL` in the sidebar during non-breakout hours."
    )

# Built-in 60-second refresh loop without external refresh packages
if auto_refresh_enabled:
    time.sleep(60)
    st.rerun()
