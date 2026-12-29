from datetime import datetime, timedelta
from io import BytesIO, StringIO
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import streamlit as st
import yfinance as yf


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
    strict_zone_filter: bool = False,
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

    # Short-burst ROC
    past_close = float(data["Close"].iloc[-1 - roc_period])
    if past_close <= 0 or np.isnan(past_close):
        return None
    roc_val = ((cmp_val - past_close) / past_close) * 100.0
    if abs(roc_val) < roc_threshold:
        return None

    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    if interval != "1d" and isinstance(data.index, pd.DatetimeIndex):
        ist_idx = data.index.tz_convert(IST) if data.index.tz is not None else data.index.tz_localize(IST)
        session_dates = ist_idx.date
        latest_date = session_dates[-1]

        # Skip stale data from a previous trading day if market is open
        today_ist = datetime.now(IST).date()
        if datetime.now(IST).weekday() < 5 and latest_date < today_ist:
            pass  # Remove this pass and uncomment below during live market hours:
            # return None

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

        avg_bar_vol = float(data["Volume"].iloc[-21:-1].mean())
        bar_rvol = (float(latest["Volume"]) / avg_bar_vol) if avg_bar_vol > 0 else 0.0
        rvol_val = max(tod_rvol, bar_rvol)

        pv = typical_price * data["Volume"]
        vwap_val = float(
            (pv.groupby(session_dates).cumsum() / data["Volume"].groupby(session_dates).cumsum().replace(0, np.nan)).iloc[-1]
        )
        base_slice = today_df.iloc[:base_bars]
    else:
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

    # Impulse Velocity Score (0 - 100)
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

    # Relaxed momentum criteria so active 1% movers aren't dropped
    room_buy_ok = (room_to_supply_pct >= min_room_pct) if strict_zone_filter else True
    room_sell_ok = (room_to_demand_pct >= min_room_pct) if strict_zone_filter else True

    is_buy = (
        (roc_val >= roc_threshold)
        and (day_move_pct >= min_day_move_pct)
        and (cmp_val > vwap_val)
        and (cmp_val > base_high)
        and (clv >= 0.50)
        and (rsi_val >= 52.0)       # Removed the 70 upper cap
        and room_buy_ok
    )
    is_sell = (
        (roc_val <= -roc_threshold)
        and (day_move_pct <= -min_day_move_pct)
        and (cmp_val < vwap_val)
        and (cmp_val < base_low)
        and (clv <= 0.50)
        and (rsi_val <= 48.0)       # Removed the 30 lower cap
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
