from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
import yfinance as yf

RAW_TICKERS = [
    "KOTAKBANK","HDFCBANK","RELIANCE","BSE","ICICIBANK","TARIL","M&M","INFY","BAJAJ-AUTO","POLICYBZR",
    "MARUTI","ADANIENSOL","BHARTIARTL","AXISBANK","TATASTEEL","LT","ADANIGREEN","APOLLOHOSP","TCS","SBIN",
    "ADANIPOWER","MCX","COFORGE","ULTRACEMCO","ADANIENT","JIOFIN","EICHERMOT","SBILIFE","HINDALCO","BAJFINANCE",
    "BHEL","FORTIS","SHRIRAMFIN","DIVISLAB","MAXHEALTH","TVSMOTOR","HEROMOTOCO","HCLTECH","ITC","KALYANKJIL",
    "SUNPHARMA","DLF","GRASIM","TECHM","CGPOWER","BAJAJFINSV","BEL","JSWSTEEL","ADANIPORTS","POLYCAB",
    "HYUNDAI","MOTHERSON","INDUSTOWER","VBL","HAL","DIXON","SWIGGY","COALINDIA","DRREDDY","TITAN",
    "PFC","ASHOKLEY","WIPRO","INDIGO","ONGC","ZYDUSLIFE","INDHOTEL","POWERGRID","SONACOMS","CHOLAFIN",
    "PERSISTENT","NAUKRI","RECLTD","MPHASIS","HDFCAMC","VEDL","NYKAA","DMART","LODHA","AUBANK",
    "HINDUNILVR","ASIANPAINT","TRENT","LICI","GLENMARK","BOSCHLTD","BHARATFORG","HDFCLIFE","NESTLEIND","HAVELLS",
    "BANKBARODA","SUZLON","PRESTIGE","OFSS","HINDPETRO","WAAREEENER","IDFCFIRSTB","BANDHANBNK","LTM","CUMMINSIND",
    "LTF","ANGELONE","AUROPHARMA","HINDZINC","TATACONSUM","BRITANNIA","TORNTPHARM","BPCL","YESBANK","LUPIN",
    "CANBK","CDSL","ABB","IOC","MFSL","MOTILALOFS","INDUSINDBK","NATIONALUM","ALKEM","MUTHOOTFIN",
    "TATAPOWER","AMBUJACEM","MARICO","MAZDOCK","UNITDSPR","SHREECEM","UPL","NMDC","PIDILITIND","PNB",
    "CIPLA","GAIL","REDINGTON","TIINDIA","LALPATHLAB","PHOENIXLTD","MANKIND","CAMS","TATAELXSI","BDL",
    "ZEEL","OIL","IRFC","M&MFIN","KPITTECH","EXIDEIND","THERMAX","JINDALSTEL","GLAND","COCHINSHIP",
    "BIOCON","DABUR","CROMPTON","SIEMENS","SAMMAANCAP","JSWENERGY","ESCORTS","UNOMINDA","GESHIP","AMBER",
    "NCC","SRF","TEJASNET","EMAMILTD","HONASA","NAM-INDIA","GODREJPROP","KAJARIACER","NHPC","NAVINFLUOR",
    "TATACHEM","COLPAL","KFINTECH","GODREJCP","IRCTC","JUBLFOOD","INOXWIND","BALKRISIND","VOLTAS","STARHEALTH",
    "CYIENT","GRANULES","IPCALAB","PIRAMALFIN","NATCOPHARM","IREDA","SUPREMEIND","JSL","CASTROLIND","DELHIVERY",
    "SBICARD","BALRAMCHIN","INDIANB","HUDCO","SHYAMMETL","OBEROIRLTY","MEDANTA","PETRONET","NBCC","CARBORUNIV",
    "ATGL","BAJAJHFL","TATATECH","NH","ELECON","MRF","BAJAJHLDNG","COROMANDEL","ASTRAL","SCI",
    "BEML","CONCOR","PVRINOX","SUMICHEM","IEX","POONAWALLA","IGL","MINDACORP","AAVAS","LTFOODS",
    "ENDURANCE","TITAGARH","CANFINHOME","DEEPAKFERT","NIACL","PCBL","APOLLOTYRE","PIIND","HONAUT","ABSLAMC",
    "LINDEINDIA","AJANTPHARM","PARADEEP","LTTS","ELGIEQUIP","SJVN","TRITURBINE","CESC","DEEPAKNTR","MGL",
    "KEC","TATACOMM","GICRE","EIDPARRY","AARTIIND","RAILTEL","JBMA","USHAMART","HOMEFIRST","GLAXO",
    "CONCORDBIO","TORNTPOWER","NTPCGREEN","SYNGENE","ABBOTINDIA","CHAMBLFERT","BRIGADE","BERGEPAINT","ACC","SUNDARMFIN",
    "UBL","SCHAEFFLER","JKTYRE","BHARTIHEXA","CEATLTD","KPIL","JUBLINGREA","GILLETTE","CRISIL","ASAHIINDIA",
    "TIMKEN","VTL","ATUL","DALBHARAT","AIAENG","KPRMILL","GODREJIND","SOBHA","INDIAMART","CIEINDIA",
    "UCOBANK","IOB","BATAINDIA","ZYDUSWELL","FACT","RAMCOCEM","TRIDENT","UTIAMC","EIHOTEL","DOMS","ITI"
]

UNIQUE_SYMBOLS = list(dict.fromkeys(RAW_TICKERS))
NSE_TICKERS = [f"{sym}.NS" for sym in UNIQUE_SYMBOLS]

st.set_page_config(page_title="Initial-Stage Momentum Screener (60s Auto-Refresh)", layout="wide")
st.title("Initial-Stage Momentum Screener (NSE)")
st.caption("Auto-refreshes every 60 seconds when enabled.")


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    close = df["Close"]
    high = df["High"]
    vol = df["Volume"]

    df["EMA_20"] = close.ewm(span=20, adjust=False).mean()
    df["ROC_5"] = close.pct_change(5) * 100.0
    df["ROC_14"] = close.pct_change(14) * 100.0

    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["RSI_14"] = 100.0 - (100.0 / (1.0 + rs))

    df["Prev_High_10"] = high.shift(1).rolling(10).max()
    df["Vol_SMA_20"] = vol.rolling(20).mean()
    df["Vol_Ratio"] = vol / df["Vol_SMA_20"].replace(0, np.nan)

    return df


@st.cache_data(ttl=55, show_spinner=False)
def fetch_market_data(tickers: tuple[str, ...], interval: str, period: str) -> pd.DataFrame:
    return yf.download(
        tickers=list(tickers),
        period=period,
        interval=interval,
        group_by="ticker",
        auto_adjust=True,
        threads=True,
        progress=False,
    )


def scan_initial_stage(
    interval: str,
    period: str,
    min_roc5: float,
    min_rsi14: float,
    min_vol_ratio: float,
) -> pd.DataFrame:
    data = fetch_market_data(tuple(NSE_TICKERS), interval=interval, period=period)
    matches = []

    for raw_sym, yf_sym in zip(UNIQUE_SYMBOLS, NSE_TICKERS):
        try:
            if isinstance(data.columns, pd.MultiIndex):
                if yf_sym not in data.columns.get_level_values(0):
                    continue
                df = data[yf_sym].dropna(how="all")
            else:
                df = data.dropna(how="all")

            if len(df) < 25:
                continue

            ind = compute_indicators(df)
            curr = ind.iloc[-1]
            prev = ind.iloc[-2]

            cond_breakout = (curr["Close"] > curr["Prev_High_10"]) and (curr["Close"] > curr["EMA_20"])
            cond_momentum = (
                (curr["ROC_5"] >= min_roc5)
                and (curr["ROC_5"] > prev["ROC_5"])
                and (curr["RSI_14"] >= min_rsi14)
                and (curr["RSI_14"] < 85.0)
            )
            cond_volume = curr["Vol_Ratio"] >= min_vol_ratio

            if cond_breakout and cond_momentum and cond_volume:
                matches.append({
                    "Symbol": raw_sym,
                    "Close": round(float(curr["Close"]), 2),
                    "EMA_20": round(float(curr["EMA_20"]), 2),
                    "ROC_5 (%)": round(float(curr["ROC_5"]), 2),
                    "ROC_14 (%)": round(float(curr["ROC_14"]), 2),
                    "RSI_14": round(float(curr["RSI_14"]), 1),
                    "Vol_Ratio": round(float(curr["Vol_Ratio"]), 2),
                })
        except Exception:
            continue

    if not matches:
        return pd.DataFrame()

    return (
        pd.DataFrame(matches)
        .sort_values(by=["ROC_5 (%)", "Vol_Ratio"], ascending=False)
        .reset_index(drop=True)
    )


with st.sidebar:
    st.header("Scan & Refresh Controls")
    auto_refresh = st.toggle("Auto-refresh every 60s", value=True)
    mode = st.selectbox("Timeframe Mode", ["Intraday (5m)", "Daily Swing (1d)"])

    if mode == "Intraday (5m)":
        interval, period = "5m", "5d"
        default_roc5, default_rsi, default_vol = 1.5, 58.0, 1.8
    else:
        interval, period = "1d", "6mo"
        default_roc5, default_rsi, default_vol = 4.0, 60.0, 1.5

    min_roc5 = st.slider("Min ROC (5)", min_value=0.0, max_value=15.0, value=default_roc5, step=0.25)
    min_rsi14 = st.slider("Min RSI (14)", min_value=40.0, max_value=80.0, value=default_rsi, step=1.0)
    min_vol_ratio = st.slider("Min Volume Ratio (vs SMA 20)", min_value=1.0, max_value=5.0, value=default_vol, step=0.1)
    manual_refresh = st.button("Refresh Now", type="primary")

if manual_refresh:
    fetch_market_data.clear()

refresh_interval = 60 if auto_refresh else None


@st.fragment(run_every=refresh_interval)
def live_screener_panel():
    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S IST")
    with st.spinner("Scanning NSE tickers..."):
        df_hits = scan_initial_stage(
            interval=interval,
            period=period,
            min_roc5=min_roc5,
            min_rsi14=min_rsi14,
            min_vol_ratio=min_vol_ratio,
        )

    st.write(f"**Last updated:** {ist_now} | **Auto-refresh:** {'ON (60s)' if auto_refresh else 'OFF'}")

    if df_hits.empty:
        st.info("No stocks currently match your initial-stage criteria.")
    else:
        st.success(f"Found {len(df_hits)} matching stocks")
        st.dataframe(df_hits, use_container_width=True)
        st.download_button(
            label="Download CSV",
            data=df_hits.to_csv(index=False),
            file_name=f"initial_stage_{interval}.csv",
            mime="text/csv",
            key=f"download_{interval}_{ist_now}",
        )


live_screener_panel()

