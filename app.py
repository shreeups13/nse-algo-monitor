from datetime import datetime
from io import BytesIO
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import streamlit as st
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")

RAW_SYMBOLS = """
KOTAKBANK,HDFCBANK,RELIANCE,BSE,ICICIBANK,TARIL,M&M,INFY,BAJAJ-AUTO,POLICYBZR,MARUTI,
ADANIENSOL,BHARTIARTL,AXISBANK,TATASTEEL,LT,ADANIGREEN,APOLLOHOSP,TCS,SBIN,ADANIPOWER,
MCX,COFORGE,ULTRACEMCO,ADANIENT,JIOFIN,EICHERMOT,SBILIFE,HINDALCO,BAJFINANCE,BHEL,
FORTIS,SHRIRAMFIN,DIVISLAB,MAXHEALTH,TVSMOTOR,HEROMOTOCO,HCLTECH,ITC,KALYANKJIL,SUNPHARMA,
DLF,GRASIM,TECHM,CGPOWER,BAJAJFINSV,BEL,JSWSTEEL,ADANIPORTS,POLYCAB,HYUNDAI,MOTHERSON,
INDUSTOWER,VBL,HAL,DIXON,SWIGGY,COALINDIA,DRREDDY,TITAN,PFC,ASHOKLEY,WIPRO,INDIGO,ONGC,
ZYDUSLIFE,INDHOTEL,POWERGRID,SONACOMS,CHOLAFIN,PERSISTENT,NAUKRI,RECLTD,MPHASIS,HDFCAMC,
VEDL,NYKAA,DMART,LODHA,AUBANK,HINDUNILVR,ASIANPAINT,TRENT,LICI,GLENMARK,BOSCHLTD,
BHARATFORG,HDFCLIFE,NESTLEIND,HAVELLS,BANKBARODA,SUZLON,PRESTIGE,OFSS,HINDPETRO,
WAAREEENER,IDFCFIRSTB,BANDHANBNK,LTM,CUMMINSIND,LTF,ANGELONE,AUROPHARMA,HINDZINC,
TATACONSUM,BRITANNIA,TORNTPHARM,BPCL,YESBANK,LUPIN,CANBK,CDSL,ABB,IOC,MFSL,MOTILALOFS,
INDUSINDBK,NATIONALUM,ALKEM,MUTHOOTFIN,TATAPOWER,AMBUJACEM,MARICO,MAZDOCK,UNITDSPR,
SHREECEM,UPL,NMDC,PIDILITIND,PNB,CIPLA,GAIL,REDINGTON,TIINDIA,LALPATHLAB,PHOENIXLTD,
MANKIND,CAMS,TATAELXSI,BDL,ZEEL,OIL,IRFC,M&MFIN,KPITTECH,EXIDEIND,THERMAX,JINDALSTEL,
GLAND,COCHINSHIP,BIOCON,DABUR,CROMPTON,SIEMENS,SAMMAANCAP,JSWENERGY,ESCORTS,UNOMINDA,
GESHIP,AMBER,NCC,SRF,TEJASNET,EMAMILTD,HONASA,NAM-INDIA,GODREJPROP,KAJARIACER,NHPC,
NAVINFLUOR,TATACHEM,COLPAL,KFINTECH,GODREJCP,IRCTC,JUBLFOOD,INOXWIND,BALKRISIND,VOLTAS,
STARHEALTH,CYIENT,GRANULES,IPCALAB,PIRAMALFIN,NATCOPHARM,IREDA,SUPREMEIND,JSL,CASTROLIND,
DELHIVERY,SBICARD,BALRAMCHIN,INDIANB,HUDCO,SHYAMMETL,OBEROIRLTY,MEDANTA,PETRONET,NBCC,
CARBORUNIV,ATGL,BAJAJHFL,TATATECH,NH,ELECON,MRF,BAJAJHLDNG,COROMANDEL,ASTRAL,SCI,BEML,
CONCOR,PVRINOX,SUMICHEM,IEX,POONAWALLA,IGL,MINDACORP,AAVAS,LTFOODS,ENDURANCE,TITAGARH,
CANFINHOME,DEEPAKFERT,NIACL,PCBL,APOLLOTYRE,PIIND,HONAUT,ABSLAMC,LINDEINDIA,AJANTPHARM,
PARADEEP,LTTS,ELGIEQUIP,SJVN,TRITURBINE,CESC,DEEPAKNTR,MGL,KEC,TATACOMM,GICRE,EIDPARRY,
AARTIIND,RAILTEL,JBMA,USHAMART,HOMEFIRST,GLAXO,CONCORDBIO,TORNTPOWER,NTPCGREEN,SYNGENE,
ABBOTINDIA,CHAMBLFERT,BRIGADE,BERGEPAINT,ACC,SUNDARMFIN,UBL,SCHAEFFLER,JKTYRE,BHARTIHEXA,
CEATLTD,KPIL,JUBLINGREA,GILLETTE,CRISIL,ASAHIINDIA,TIMKEN,VTL,ATUL,DALBHARAT,AIAENG,
KPRMILL,GODREJIND,SOBHA,INDIAMART,CIEINDIA,UCOBANK,IOB,BATAINDIA,ZYDUSWELL,FACT,
RAMCOCEM,TRIDENT,UTIAMC,EIHOTEL,DOMS,ITI,CMPDI,COHANCE,JSWCEMENT,HEG
"""

WATCHLIST = [f"{s.strip()}.NS" for s in RAW_SYMBOLS.split(",") if s.strip()]


def compute_indicators(
    df: pd.DataFrame,
    rsi_min: float = 55.0,
    rsi_max: float = 70.0,
    rvol_min: float = 1.5,
    atr_pct_min: float = 0.4,
    atr_period: int = 14,
    rsi_period: int = 14,
    rvol_period: int = 20,
) -> pd.DataFrame:
    data = df.dropna(subset=["Close", "High", "Low", "Volume"]).copy()
    if len(data) < max(atr_period, rsi_period, rvol_period) + 2:
        return pd.DataFrame()

    # Session-anchored VWAP in IST
    if isinstance(data.index, pd.DatetimeIndex):
        session_date = data.index.tz_convert(IST).date if data.index.tz is not None else data.index.date
        typical_price = (data["High"] + data["Low"] + data["Close"]) / 3
        cum_pv = (typical_price * data["Volume"]).groupby(session_date).cumsum()
        cum_vol = data["Volume"].groupby(session_date).cumsum().replace(0, np.nan)
        data["VWAP"] = cum_pv / cum_vol
    else:
        typical_price = (data["High"] + data["Low"] + data["Close"]) / 3
        data["VWAP"] = (typical_price * data["Volume"]).cumsum() / data["Volume"].cumsum().replace(0, np.nan)

    # RSI (14)
    delta = data["Close"].diff()
    avg_gain = delta.clip(lower=0).ewm(alpha=1 / rsi_period, min_periods=rsi_period, adjust=False).mean()
    avg_loss = (-delta.clip(upper=0)).ewm(alpha=1 / rsi_period, min_periods=rsi_period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    data["RSI_14"] = 100 - (100 / (1 + rs))

    # RVOL (20)
    avg_vol = data["Volume"].rolling(window=rvol_period).mean().replace(0, np.nan)
    data["RVOL"] = data["Volume"] / avg_vol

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
    data["ATR_14"] = tr.ewm(alpha=1 / atr_period, min_periods=atr_period, adjust=False).mean()
    data["ATR_Pct"] = (data["ATR_14"] / data["Close"]) * 100

    # Entry at breakout close, ~1% net target (1.15% gross), ATR stop loss
    prev_high = data["High"].shift(1)
    data["Entry"] = data["Close"]
    data["Long_Signal"] = (
        (data["Close"] > data["VWAP"])
        & (data["Close"] > prev_high)
        & (data["RSI_14"].between(rsi_min, rsi_max))
        & (data["RVOL"] >= rvol_min)
        & (data["ATR_Pct"] >= atr_pct_min)
    )
    data["Target_1Pct"] = data["Entry"] * 1.0115
    data["Stop_Loss"] = data["Entry"] - data["ATR_14"]

    return data


@st.cache_data(ttl=55, show_spinner=False)
def run_scanner(
    tickers: tuple[str, ...],
    interval: str,
    period: str,
    min_price: float,
    max_price: float,
    rsi_min: float,
    rsi_max: float,
    rvol_min: float,
    atr_pct_min: float,
    batch_size: int = 100,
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

        for ticker in batch:
            try:
                df_t = raw[ticker] if isinstance(raw.columns, pd.MultiIndex) else raw
                if df_t.empty or df_t["Close"].dropna().empty:
                    continue

                enriched = compute_indicators(
                    df_t,
                    rsi_min=rsi_min,
                    rsi_max=rsi_max,
                    rvol_min=rvol_min,
                    atr_pct_min=atr_pct_min,
                )
                if enriched.empty:
                    continue

                latest = enriched.iloc[-1]
                cmp_val = float(latest["Close"])
                if not (min_price <= cmp_val <= max_price):
                    continue

                if bool(latest["Long_Signal"]):
                    entry_val = float(latest["Entry"])
                    rows.append(
                        {
                            "Scanned_At_IST": scan_ts,
                            "Symbol": ticker.replace(".NS", ""),
                            "CMP": round(cmp_val, 2),
                            "Entry": round(entry_val, 2),
                            "Target_1Pct": round(float(latest["Target_1Pct"]), 2),
                            "Stop_Loss": round(float(latest["Stop_Loss"]), 2),
                            "VWAP": round(float(latest["VWAP"]), 2),
                            "RSI_14": round(float(latest["RSI_14"]), 1),
                            "RVOL": round(float(latest["RVOL"]), 2),
                            "ATR_Pct": round(float(latest["ATR_Pct"]), 2),
                        }
                    )
            except Exception:
                continue

    if not rows:
        return pd.DataFrame(), scan_ts

    df_out = pd.DataFrame(rows).sort_values(by="RVOL", ascending=False).reset_index(drop=True)
    return df_out, scan_ts


def to_excel_bytes(df: pd.DataFrame) -> bytes:
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="1Pct_Setups")
    return buf.getvalue()


st.set_page_config(page_title="NSE 1% Equity Scanner", layout="wide")
st.title("NSE 1% Target Equity Scanner")

auto_refresh = st.sidebar.checkbox("Auto-refresh every 60s", value=True)
interval = st.sidebar.selectbox("Candle Interval", ["5m", "15m", "1d"], index=0)
period = "6mo" if interval == "1d" else "5d"

col_p1, col_p2 = st.sidebar.columns(2)
min_price = col_p1.number_input("Min Price (₹)", min_value=1.0, max_value=10000.0, value=30.0, step=10.0)
max_price = col_p2.number_input("Max Price (₹)", min_value=50.0, max_value=50000.0, value=700.0, step=50.0)

rvol_min = st.sidebar.slider("Min RVOL", min_value=1.0, max_value=5.0, value=1.5, step=0.1)
rsi_min, rsi_max = st.sidebar.slider("RSI (14) Band", min_value=30, max_value=85, value=(55, 70))
atr_pct_min = st.sidebar.number_input("Min ATR %", min_value=0.1, max_value=10.0, value=0.4, step=0.1)

trade_filter = st.sidebar.radio(
    "Active Trade Filter",
    ["All Signals", "CMP > Entry", "CMP < Entry"],
    index=0,
)

if st.sidebar.button("Refresh Now"):
    st.cache_data.clear()


@st.fragment(run_every="60s" if auto_refresh else None)
def render_live_scanner():
    df_signals, last_scan_ist = run_scanner(
        tickers=tuple(WATCHLIST),
        interval=interval,
        period=period,
        min_price=float(min_price),
        max_price=float(max_price),
        rsi_min=float(rsi_min),
        rsi_max=float(rsi_max),
        rvol_min=float(rvol_min),
        atr_pct_min=float(atr_pct_min),
    )

    status_label = "AUTO-REFRESH ON (60s)" if auto_refresh else "AUTO-REFRESH OFF"
    st.caption(f"Last Scan: **{last_scan_ist}** | Status: **{status_label}** | Watchlist: **{len(WATCHLIST)}** NSE stocks")

    if df_signals.empty:
        st.info("No stocks currently match all filter conditions.")
    else:
        if trade_filter == "CMP > Entry":
            filtered = df_signals[df_signals["CMP"] > df_signals["Entry"]]
        elif trade_filter == "CMP < Entry":
            filtered = df_signals[df_signals["CMP"] < df_signals["Entry"]]
        else:
            filtered = df_signals

        m1, m2, m3 = st.columns(3)
        m1.metric("Active Setups", len(filtered))
        m2.metric("Top RVOL", f"{filtered['RVOL'].max():.2f}x" if not filtered.empty else "—")
        m3.metric("Avg ATR %", f"{filtered['ATR_Pct'].mean():.2f}%" if not filtered.empty else "—")

        st.dataframe(filtered, use_container_width=True, hide_index=True)

        if not filtered.empty:
            st.download_button(
                label="Download Setups (.xlsx)",
                data=to_excel_bytes(filtered),
                file_name=f"nse_1pct_setups_{datetime.now(IST).strftime('%Y%m%d_%H%M')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )


render_live_scanner()
