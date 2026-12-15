from datetime import datetime, timedelta
from io import BytesIO, StringIO
import os
from typing import Literal
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
import requests
import streamlit as st
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# AI Stock Finder Schemas & Tools
# ---------------------------------------------------------------------------
class StockPick(BaseModel):
    symbol: str = Field(description="NSE stock symbol without .NS")
    direction: Literal["BUY", "SELL"] = Field(description="Trade direction for ~1% move")
    entry_price: float = Field(description="Suggested entry level")
    target_1pct: float = Field(description="~1% to 1.15% target price")
    stop_loss: float = Field(description="Risk invalidation stop loss price")
    hit_1pct_prob: int = Field(
        ge=0,
        le=100,
        description="Estimated probability (0-100) of hitting ~1% target before stop loss",
    )
    catalyst: str = Field(description="Key news/catalyst or 'Volume & price momentum'")
    rationale: str = Field(
        description="Concise explanation of momentum, volume, room to S/D zone, and risk"
    )


class StockFinderResult(BaseModel):
    market_read: str = Field(description="1-line summary of current intraday setup quality")
    picks: list[StockPick] = Field(description="Top stocks selected to reach ~1% target")


def get_stock_headlines(symbol: str) -> list[str]:
    """Fetches recent news headlines for an NSE stock symbol (without .NS)."""
    clean_sym = symbol.strip().upper().replace(".NS", "")
    try:
        news = yf.Ticker(f"{clean_sym}.NS").news or []
        out: list[str] = []
        for item in news[:4]:
            content = item.get("content", item) if isinstance(item, dict) else {}
            title = content.get("title") if isinstance(content, dict) else None
            if title:
                out.append(str(title).strip())
        return out or ["No recent headlines"]
    except Exception:
        return ["No recent headlines"]


# ---------------------------------------------------------------------------
# NSE Universe & Technical Data Functions
# ---------------------------------------------------------------------------
@st.cache_data(ttl=21600, show_spinner="Fetching latest NSE Bhavcopy universe...")
def fetch_nse_universe(
    min_price: float = 30.0,
    max_price: float = 700.0,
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

            bhav_date = (
                df["DATE1"].iloc[0]
                if "DATE1" in df.columns and not df.empty
                else dt.strftime("%d-%b-%Y")
            )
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
            syms = sorted(
                {f"{str(s).strip()}.NS" for s in df_tm["Symbol"].dropna() if str(s).strip()}
            )
            return syms, {}, f"Nifty Total Market Fallback ({len(syms)} stocks)"
    except Exception:
        pass

    return [], {}, "Failed to fetch NSE universe"


def detect_demand_supply_zones(
    df: pd.DataFrame, current_price: float, lookback: int = 40
) -> tuple[float, float]:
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
    strict_signal: bool = True,
) -> dict | None:
    if df is None or df.empty or "Close" not in df.columns:
        return None

    data = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
    min_bars = max(25, roc_period + 5)
    if len(data) < min_bars:
        return None

    latest = data.iloc[-1]
    cmp_val = float(latest["Close"])
    if not (min_price <= cmp_val <= max_price):
        return None

    past_close = float(data["Close"].iloc[-1 - roc_period])
    if past_close <= 0 or np.isnan(past_close):
        return None
    roc_val = ((cmp_val - past_close) / past_close) * 100.0
    if strict_signal and abs(roc_val) < roc_threshold:
        return None

    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    if interval != "1d" and isinstance(data.index, pd.DatetimeIndex):
        ist_idx = (
            data.index.tz_convert(IST)
            if data.index.tz is not None
            else data.index.tz_localize(IST)
        )
        session_dates = ist_idx.date
        latest_date = session_dates[-1]
        today_mask = session_dates == latest_date
        today_df = data[today_mask]
        if len(today_df) < max(2, base_bars):
            return None

        day_open = float(today_df["Open"].iloc[0])
        prev_days_df = data[~today_mask]
        prev_day_close = (
            float(prev_days_df["Close"].iloc[-1]) if not prev_days_df.empty else day_open
        )
        day_move_pct = ((cmp_val - prev_day_close) / prev_day_close) * 100.0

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

        avg_bar_vol = float(data["Volume"].iloc[-21:-1].mean())
        bar_rvol = (float(latest["Volume"]) / avg_bar_vol) if avg_bar_vol > 0 else 0.0
        rvol_val = max(tod_rvol, bar_rvol)

        pv = typical_price * data["Volume"]
        vwap_val = float(
            (
                pv.groupby(session_dates).cumsum()
                / data["Volume"].groupby(session_dates).cumsum().replace(0, np.nan)
            ).iloc[-1]
        )
        base_slice = today_df.iloc[:base_bars]
    else:
        now_ist = datetime.now(IST)
        mins_open = max(
            15, min(375, (now_ist.hour * 60 + now_ist.minute) - (9 * 60 + 15))
        )
        session_frac = (
            (mins_open / 375.0)
            if (9 <= now_ist.hour <= 15 and now_ist.weekday() < 5)
            else 1.0
        )
        avg_vol_20 = float(data["Volume"].iloc[-21:-1].mean())
        rvol_val = (float(latest["Volume"]) / session_frac) / avg_vol_20 if avg_vol_20 > 0 else 0.0

        prev_day_close = float(data["Close"].iloc[-2])
        day_move_pct = ((cmp_val - prev_day_close) / prev_day_close) * 100.0
        rolling_pv = (typical_price * data["Volume"]).rolling(20).sum()
        rolling_v = data["Volume"].rolling(20).sum().replace(0, np.nan)
        vwap_val = float((rolling_pv / rolling_v).iloc[-1])
        base_slice = data.iloc[-2:-1]

    if not (min_day_move_pct <= abs(day_move_pct) <= max_day_move_pct):
        return None
    if strict_signal and (rvol_val < rvol_min or np.isnan(vwap_val) or base_slice.empty):
        return None

    base_high = float(base_slice["High"].max())
    base_low = float(base_slice["Low"].min())

    bar_range = float(latest["High"] - latest["Low"])
    clv = ((cmp_val - float(latest["Low"])) / bar_range) if bar_range > 0 else 0.5

    delta = data["Close"].diff()
    avg_gain = delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi_val = float((100.0 - (100.0 / (1.0 + rs))).iloc[-1])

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

    is_buy = (
        (roc_val >= roc_threshold)
        and (day_move_pct >= min_day_move_pct)
        and (cmp_val > vwap_val)
        and (cmp_val > base_high)
        and (clv >= 0.60)
        and (52.0 <= rsi_val <= 70.0)
        and (room_to_supply_pct >= min_room_pct)
    )
    is_sell = (
        (roc_val <= -roc_threshold)
        and (day_move_pct <= -min_day_move_pct)
        and (cmp_val < vwap_val)
        and (cmp_val < base_low)
        and (clv <= 0.40)
        and (30.0 <= rsi_val <= 48.0)
        and (room_to_demand_pct >= min_room_pct)
    )

    if is_buy:
        signal = "BUY"
        entry = base_high
        target_1pct = cmp_val * 1.0115
        stop_loss = max(demand_zone, cmp_val - atr_val * 1.2)
        room_pct = room_to_supply_pct
    elif is_sell:
        signal = "SELL"
        entry = base_low
        target_1pct = cmp_val * 0.9885
        stop_loss = min(supply_zone, cmp_val + atr_val * 1.2)
        room_pct = room_to_demand_pct
    elif not strict_signal:
        bias_buy = day_move_pct >= 0 or roc_val >= 0
        signal = "BUY" if bias_buy else "SELL"
        entry = base_high if bias_buy else base_low
        target_1pct = cmp_val * (1.0115 if bias_buy else 0.9885)
        stop_loss = (
            max(demand_zone, cmp_val - atr_val * 1.2)
            if bias_buy
            else min(supply_zone, cmp_val + atr_val * 1.2)
        )
        room_pct = room_to_supply_pct if bias_buy else room_to_demand_pct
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
    strict_signal: bool = True,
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
                    strict_signal=strict_signal,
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


@st.cache_data(ttl=180, show_spinner="AI Agent searching & picking ~1% target stocks...")
def agent_find_1pct_stocks(
    pool_records: tuple[tuple, ...],
    api_key: str,
    model_name: str,
    max_picks: int,
    signal_mode: str,
) -> tuple[str, pd.DataFrame]:
    """Let Gemini use tools to inspect candidate movers & news and select top ~1% target stocks."""
    if not pool_records or not api_key.strip():
        return "", pd.DataFrame()

    pool_list = [dict(r) for r in pool_records]
    pool_by_sym = {row["Symbol"]: row for row in pool_list}

    def inspect_candidate(symbol: str) -> dict:
        """Returns technical momentum, volatility, VWAP, RSI, and supply/demand room for a symbol."""
        sym = symbol.strip().upper().replace(".NS", "")
        return pool_by_sym.get(sym, {"error": f"Symbol {sym} not in current candidate pool"})

    prompt = f"""
You are an autonomous intraday NSE equity stock-finder agent.
Your goal is to FIND up to {max_picks} stocks from the candidate pool below that have the best
chance of reaching a ~1% to 1.15% target before hitting their stop loss.

Signal preference: {signal_mode}

Instructions:
1. Call `get_stock_headlines` on your top shortlisted symbols to check for earnings, corporate actions,
   block deals, or news traps, and call `inspect_candidate` to verify exact levels and room.
2. Prefer setups with strong RVOL, active ROC, healthy ATR% (enough range to move ~1%),
   unextended Day_Move_% (avoid >3.5% chasing unless momentum is explosive), and sufficient Clear_Room_%.
3. Return structured picks in `StockFinderResult`.

Candidate Pool ({len(pool_list)} active movers):
{pd.DataFrame(pool_list).to_json(orient="records")}
"""

    try:
        client = genai.Client(api_key=api_key.strip())
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[inspect_candidate, get_stock_headlines],
                response_mime_type="application/json",
                response_schema=StockFinderResult,
                temperature=0.25,
            ),
        )
        parsed: StockFinderResult | None = response.parsed
        if not parsed:
            return "", pd.DataFrame()

        picks_df = pd.DataFrame(
            [
                {
                    "Symbol": p.symbol.strip().upper(),
                    "AI_Side": p.direction,
                    "Hit_1%_Prob": p.hit_1pct_prob,
                    "AI_Entry": round(p.entry_price, 2),
                    "AI_Target_1%": round(p.target_1pct, 2),
                    "AI_Stop_Loss": round(p.stop_loss, 2),
                    "Catalyst": p.catalyst,
                    "AI_Rationale": p.rationale,
                }
                for p in parsed.picks
            ]
        )
        if not picks_df.empty:
            picks_df = picks_df.sort_values(by="Hit_1%_Prob", ascending=False).reset_index(drop=True)
        return parsed.market_read, picks_df
    except Exception as exc:
        st.warning(f"AI Stock Finder skipped due to error: {exc}")
        return "", pd.DataFrame()


def style_entry_column(df: pd.DataFrame):
    """Color Entry_Trigger green if CMP > Entry_Trigger, red if CMP < Entry_Trigger."""
    def highlight_entry(col: pd.Series) -> list[str]:
        styles = []
        for idx in col.index:
            cmp_val = df.loc[idx, "CMP"]
            entry_val = df.loc[idx, "Entry_Trigger"]
            if cmp_val > entry_val:
                styles.append(
                    "background-color: rgba(22, 163, 74, 0.22); color: #15803d; font-weight: 600;"
                )
            elif cmp_val < entry_val:
                styles.append(
                    "background-color: rgba(220, 38, 38, 0.22); color: #b91c1c; font-weight: 600;"
                )
            else:
                styles.append("")
        return styles

    fmt_map = {
        "CMP": "{:.2f}",
        "Day_Move_%": "{:.2f}",
        "ROC_%": "{:.2f}",
        "RVOL": "{:.2f}",
        "Entry_Trigger": "{:.2f}",
        "Target_1%": "{:.2f}",
        "Stop_Loss": "{:.2f}",
        "Demand_Zone": "{:.2f}",
        "Supply_Zone": "{:.2f}",
        "Clear_Room_%": "{:.2f}",
        "VWAP": "{:.2f}",
        "RSI_14": "{:.1f}",
        "ATR_%": "{:.2f}",
        "Hit_1%_Prob": "{:.0f}%",
        "AI_Entry": "{:.2f}",
        "AI_Target_1%": "{:.2f}",
        "AI_Stop_Loss": "{:.2f}",
    }
    active_fmt = {k: v for k, v in fmt_map.items() if k in df.columns}
    styled = df.style.format(active_fmt)
    if "Entry_Trigger" in df.columns and "CMP" in df.columns:
        styled = styled.apply(highlight_entry, subset=["Entry_Trigger"])
    return styled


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


# ---------------------------------------------------------------------------
# Streamlit UI
# ---------------------------------------------------------------------------
st.set_page_config(page_title="NSE Live Moving Stock Scanner", layout="wide")
st.subheader("NSE Live Moving Stock Scanner (±1% Momentum Engine + AI Stock Finder)")

auto_refresh = st.sidebar.checkbox("Auto-refresh every 60s", value=True)
interval = st.sidebar.selectbox("Candle Interval", ["5m", "15m", "1d"], index=0)
period = "6mo" if interval == "1d" else "5d"

col_p1, col_p2 = st.sidebar.columns(2)
min_price = col_p1.number_input(
    "Min Price (₹)", min_value=1.0, max_value=10000.0, value=30.0, step=10.0
)
max_price = col_p2.number_input(
    "Max Price (₹)", min_value=50.0, max_value=50000.0, value=700.0, step=50.0
)

min_turnover_cr = st.sidebar.number_input(
    "Min Prev Day Turnover (₹ Cr)", min_value=0.0, max_value=1000.0, value=15.0, step=5.0
)

col_m1, col_m2 = st.sidebar.columns(2)
min_day_move_pct = col_m1.number_input(
    "Min Day Move (%)", min_value=0.1, max_value=10.0, value=0.50, step=0.1
)
max_day_move_pct = col_m2.number_input(
    "Max Day Move (%)", min_value=1.0, max_value=20.0, value=3.50, step=0.25
)

roc_threshold = st.sidebar.number_input(
    "Burst ROC Threshold (±%)", min_value=0.1, max_value=15.0, value=0.55, step=0.05
)
roc_period = st.sidebar.slider("ROC Lookback Bars", min_value=2, max_value=20, value=4)
rvol_min = st.sidebar.slider(
    "Min Time-Adjusted RVOL", min_value=1.0, max_value=5.0, value=1.5, step=0.1
)
base_bars = st.sidebar.slider("Opening Base Candles", min_value=1, max_value=6, value=3)
min_room_pct = st.sidebar.number_input(
    "Min Clear Room to Zone (%)", min_value=0.5, max_value=5.0, value=1.35, step=0.1
)
atr_pct_min = st.sidebar.number_input(
    "Min ATR %", min_value=0.1, max_value=10.0, value=0.35, step=0.05
)
signal_filter = st.sidebar.radio("Signal Filter", ["All Signals", "BUY Only", "SELL Only"], index=0)

st.sidebar.markdown("---")
enable_ai_finder = st.sidebar.checkbox("AI Agent Finds ~1% Stocks", value=True)
broaden_pool_for_ai = st.sidebar.checkbox(
    "Give AI broader mover pool (relax strict rule gate)", value=True
)
ai_model = st.sidebar.selectbox(
    "Gemini Model",
    ["gemini-3.5-flash", "gemini-3.8-flash"],
    index=0,
)
gemini_api_key = st.sidebar.text_input(
    "Gemini API Key",
    value=os.getenv("GEMINI_API_KEY", ""),
    type="password",
)
ai_max_picks = st.sidebar.slider("Max AI Stock Picks", min_value=1, max_value=10, value=5)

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
        st.warning(
            "No stocks matched the current price/turnover filter. Adjust filters or click Refresh Now."
        )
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
        strict_signal=True,
    )

    df_ai_pool = df_signals
    if enable_ai_finder and broaden_pool_for_ai and gemini_api_key.strip():
        df_ai_pool, _ = run_scanner(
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
            strict_signal=False,
        )

    status_label = "AUTO-REFRESH ON (60s)" if auto_refresh else "AUTO-REFRESH OFF"
    st.caption(
        f"Last Scan: **{last_scan_ist}** | TF: **{interval}** | "
        f"Day Move Window: **±{min_day_move_pct:.2f}% to ±{max_day_move_pct:.2f}%** | "
        f"Burst ROC({roc_period}): **±{roc_threshold:.2f}%** | Status: **{status_label}** | "
        f"Universe: **{universe_source}**"
    )

    if enable_ai_finder and not gemini_api_key.strip():
        st.info(
            "Enter a Gemini API key in the sidebar (or set `GEMINI_API_KEY`) so the AI agent can find ~1% target stocks."
        )
    elif enable_ai_finder and not df_ai_pool.empty:
        pool_for_agent = df_ai_pool.copy()
        if signal_filter == "BUY Only":
            pool_for_agent = pool_for_agent[pool_for_agent["Signal"] == "BUY"]
        elif signal_filter == "SELL Only":
            pool_for_agent = pool_for_agent[pool_for_agent["Signal"] == "SELL"]

        pool_records = tuple(
            tuple(sorted(r.items()))
            for r in pool_for_agent.head(25)[
                [
                    "Symbol",
                    "Signal",
                    "Strength_Score",
                    "CMP",
                    "Day_Move_%",
                    "ROC_%",
                    "RVOL",
                    "Entry_Trigger",
                    "Target_1%",
                    "Stop_Loss",
                    "Clear_Room_%",
                    "VWAP",
                    "RSI_14",
                    "ATR_%",
                ]
            ].to_dict(orient="records")
        )
        market_read, ai_picks_df = agent_find_1pct_stocks(
            pool_records=pool_records,
            api_key=gemini_api_key,
            model_name=ai_model,
            max_picks=int(ai_max_picks),
            signal_mode=signal_filter,
        )
        if not ai_picks_df.empty:
            st.markdown("### AI Agent Top ~1% Target Picks")
            if market_read:
                st.caption(f"Market Read: **{market_read}**")
            st.dataframe(style_entry_column(ai_picks_df), use_container_width=True, hide_index=True)

    if df_signals.empty:
        st.info(
            f"Scanned {len(filtered_tickers)} stocks — none are currently breaking out inside the "
            f"±{min_day_move_pct:.2f}% to ±{max_day_move_pct:.2f}% expansion window."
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
        m2.metric(
            "BUY / SELL",
            f"{(filtered['Signal'] == 'BUY').sum()} / {(filtered['Signal'] == 'SELL').sum()}",
        )
        m3.metric(
            "Top Strength",
            f"{filtered['Strength_Score'].max():.1f}/100" if not filtered.empty else "—",
        )
        m4.metric(
            "Top Time-RVOL",
            f"{filtered['RVOL'].max():.2f}x" if not filtered.empty else "—",
        )

        display_cols = [
            "Scanned_At_IST",
            "Symbol",
            "Signal",
            "Strength",
            "CMP",
            "Day_Move_%",
            "ROC_%",
            "RVOL",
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

