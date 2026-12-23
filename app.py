from datetime import datetime, timedelta
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pdfplumber
import plotly.express as px
import plotly.graph_objects as go
from pypdf import PdfReader, PdfWriter
import requests
import streamlit as st
import yfinance as yf

# ---------------------------------------------------------------------------
# App Configuration (MUST be first Streamlit command)
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="NSE Live Scanner & TradeLedger IN",
    page_icon="📈",
    layout="wide",
)

IST = ZoneInfo("Asia/Kolkata")
DB_PATH = Path("trade_journal_db.json")


# ---------------------------------------------------------------------------
# Persistence Helpers (Trade Journal)
# ---------------------------------------------------------------------------
def load_db() -> dict:
  if DB_PATH.exists():
    try:
      return json.loads(DB_PATH.read_text(encoding="utf-8"))
    except Exception:
      pass
  return {"trades": [], "journal": {}}


def save_db(data: dict) -> None:
  DB_PATH.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")


if "db" not in st.session_state:
  st.session_state.db = load_db()


# ---------------------------------------------------------------------------
# Charges Engine (2026 NSE Equity Intraday)
# ---------------------------------------------------------------------------
def compute_intraday_charges(buy_val: float, sell_val: float) -> dict:
  turnover = buy_val + sell_val
  brokerage = min(20.0, buy_val * 0.0003) + min(20.0, sell_val * 0.0003)
  stt = sell_val * 0.00025  # 0.025% on sell side
  exch = turnover * 0.0000307  # NSE txn charge ~0.00307%
  sebi = turnover * 0.000001  # Rs 10 / crore
  stamp = buy_val * 0.00003  # 0.003% on buy side
  gst = 0.18 * (brokerage + exch + sebi)  # 18% GST
  total = brokerage + stt + exch + sebi + stamp + gst
  return {
      "Brokerage": round(brokerage, 2),
      "STT": round(stt, 2),
      "Exchange_Txn": round(exch, 2),
      "SEBI": round(sebi, 2),
      "Stamp_Duty": round(stamp, 2),
      "GST": round(gst, 2),
      "Total_Charges": round(total, 2),
  }


# ---------------------------------------------------------------------------
# Contract Note PDF / Text / CSV Parser
# ---------------------------------------------------------------------------
def unlock_pdf_bytes(file_bytes: bytes, password: str) -> bytes:
  """Decrypts password-protected PDF (e.g., PAN uppercase) into readable bytes."""
  reader = PdfReader(BytesIO(file_bytes))
  if reader.is_encrypted:
    if not password:
      raise ValueError(
          "PDF is password-protected. Enter your PAN (UPPERCASE) in the"
          " password box."
      )
    status = reader.decrypt(password.strip())
    if status == 0:
      status = reader.decrypt(password.strip().upper())
    if status == 0:
      raise ValueError(
          "Incorrect password. Most Indian broker contract notes use your PAN"
          " in UPPERCASE."
      )
  writer = PdfWriter()
  for page in reader.pages:
    writer.add_page(page)
  out = BytesIO()
  writer.write(out)
  return out.getvalue()


def parse_contract_note_text(
    raw_text: str, trade_date_fallback: str
) -> pd.DataFrame:
  """Regex parser for Indian broker Annexure A / Order-Trade lines."""
  rows = []
  line_pattern = re.compile(
      r"(?P<time>\b\d{2}:\d{2}:\d{2}\b).*?"
      r"(?P<side>\b(?:BUY|SELL|B|S)\b)\s+"
      r"(?P<qty>\d+)\s+"
      r"(?P<price>\d+(?:,\d{3})*(?:\.\d+)?)",
      re.IGNORECASE,
  )
  symbol_pattern = re.compile(r"\b([A-Z]{2,15}(?:-[A-Z]{2})?)\b")
  ignore = {
      "NSE",
      "BSE",
      "EQ",
      "BUY",
      "SELL",
      "MIS",
      "CNC",
      "NRML",
      "INTRADAY",
      "ORDER",
      "TRADE",
  }

  for line in raw_text.splitlines():
    clean = " ".join(line.split())
    if len(clean) < 12:
      continue
    m = line_pattern.search(clean)
    if not m:
      continue

    candidates = [c for c in symbol_pattern.findall(clean) if c not in ignore]
    if not candidates:
      continue

    side_raw = m.group("side").upper()
    side = "BUY" if side_raw.startswith("B") else "SELL"
    qty = int(m.group("qty"))
    price = float(m.group("price").replace(",", ""))
    t_str = m.group("time")

    if qty <= 0 or price <= 0:
      continue

    rows.append({
        "Date": trade_date_fallback,
        "Time": t_str,
        "Symbol": candidates[0].replace("-EQ", ""),
        "Side": side,
        "Qty": qty,
        "Price": price,
    })

  return pd.DataFrame(rows)


def extract_trades_from_pdf(
    file_bytes: bytes, password: str, trade_date: str
) -> tuple[pd.DataFrame, str]:
  unlocked = unlock_pdf_bytes(file_bytes, password)
  full_text = []
  with pdfplumber.open(BytesIO(unlocked)) as pdf:
    for page in pdf.pages:
      full_text.append(page.extract_text() or "")
  combined = "\n".join(full_text)
  df = parse_contract_note_text(combined, trade_date)
  return df, combined


def fifo_pair_trades(fills_df: pd.DataFrame) -> pd.DataFrame:
  """Pairs BUY/SELL fills per Date+Symbol using FIFO into round-trip intraday trades."""
  if fills_df.empty:
    return pd.DataFrame()

  df = fills_df.copy()
  df["DateTime"] = pd.to_datetime(
      df["Date"].astype(str) + " " + df["Time"].astype(str), errors="coerce"
  )
  df = df.sort_values(["Date", "Symbol", "DateTime"]).reset_index(drop=True)

  round_trips = []
  for (t_date, sym), grp in df.groupby(["Date", "Symbol"]):
    long_q, short_q = [], []

    for _, row in grp.iterrows():
      side = row["Side"].upper()
      qty = int(row["Qty"])
      price = float(row["Price"])
      t_val = row["Time"]

      if side == "BUY":
        while qty > 0 and short_q:
          s_qty, s_price, s_time = short_q[0]
          matched = min(qty, s_qty)
          buy_val, sell_val = matched * price, matched * s_price
          gross = sell_val - buy_val
          ch = compute_intraday_charges(buy_val, sell_val)
          round_trips.append({
              "Trade_ID": f"{t_date}_{sym}_{s_time}_{len(round_trips)+1}",
              "Date": str(t_date),
              "Symbol": sym,
              "Direction": "SHORT",
              "Qty": matched,
              "Entry_Time": s_time,
              "Exit_Time": t_val,
              "Entry_Price": round(s_price, 2),
              "Exit_Price": round(price, 2),
              "Gross_PnL": round(gross, 2),
              **ch,
              "Net_PnL": round(gross - ch["Total_Charges"], 2),
          })
          qty -= matched
          if matched == s_qty:
            short_q.pop(0)
          else:
            short_q[0][0] -= matched
        if qty > 0:
          long_q.append([qty, price, t_val])
      else:
        while qty > 0 and long_q:
          l_qty, l_price, l_time = long_q[0]
          matched = min(qty, l_qty)
          buy_val, sell_val = matched * l_price, matched * price
          gross = sell_val - buy_val
          ch = compute_intraday_charges(buy_val, sell_val)
          round_trips.append({
              "Trade_ID": f"{t_date}_{sym}_{l_time}_{len(round_trips)+1}",
              "Date": str(t_date),
              "Symbol": sym,
              "Direction": "LONG",
              "Qty": matched,
              "Entry_Time": l_time,
              "Exit_Time": t_val,
              "Entry_Price": round(l_price, 2),
              "Exit_Price": round(price, 2),
              "Gross_PnL": round(gross, 2),
              **ch,
              "Net_PnL": round(gross - ch["Total_Charges"], 2),
          })
          qty -= matched
          if matched == l_qty:
            long_q.pop(0)
          else:
            long_q[0][0] -= matched
        if qty > 0:
          short_q.append([qty, price, t_val])

  return pd.DataFrame(round_trips)


def load_sample_fills() -> pd.DataFrame:
  today = datetime.now(IST).strftime("%Y-%m-%d")
  return pd.DataFrame([
      {
          "Date": today,
          "Time": "09:32:10",
          "Symbol": "RELIANCE",
          "Side": "BUY",
          "Qty": 100,
          "Price": 2940.00,
      },
      {
          "Date": today,
          "Time": "09:58:42",
          "Symbol": "RELIANCE",
          "Side": "SELL",
          "Qty": 100,
          "Price": 2962.50,
      },
      {
          "Date": today,
          "Time": "10:12:05",
          "Symbol": "ICICIBANK",
          "Side": "SELL",
          "Qty": 150,
          "Price": 1288.00,
      },
      {
          "Date": today,
          "Time": "10:44:21",
          "Symbol": "ICICIBANK",
          "Side": "BUY",
          "Qty": 150,
          "Price": 1279.20,
      },
      {
          "Date": today,
          "Time": "11:18:15",
          "Symbol": "TATAMOTORS",
          "Side": "BUY",
          "Qty": 200,
          "Price": 918.50,
      },
      {
          "Date": today,
          "Time": "11:40:09",
          "Symbol": "TATAMOTORS",
          "Side": "SELL",
          "Qty": 200,
          "Price": 911.00,
      },
      {
          "Date": today,
          "Time": "13:05:33",
          "Symbol": "INFY",
          "Side": "BUY",
          "Qty": 100,
          "Price": 1865.00,
      },
      {
          "Date": today,
          "Time": "13:52:48",
          "Symbol": "INFY",
          "Side": "SELL",
          "Qty": 100,
          "Price": 1882.00,
      },
  ])


# ---------------------------------------------------------------------------
# NSE Live Moving Stock Scanner Engine
# ---------------------------------------------------------------------------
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
      "Accept": (
          "text/csv,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
      ),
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
      df["TURNOVER_CR"] = (
          pd.to_numeric(df.get("TURNOVER_LACS", 0), errors="coerce") / 100.0
      )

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
        tickers.append(f"{sym}.NS")
        meta_map[sym] = {
            "Prev_Close": round(float(row["CLOSE_PRICE"]), 2),
            "Turnover_Cr": round(float(row["TURNOVER_CR"]), 1),
        }

      return (
          sorted(set(tickers)),
          meta_map,
          f"Bhavcopy {bhav_date} ({len(tickers)} stocks)",
      )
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
      syms = sorted({
          f"{str(s).strip()}.NS"
          for s in df_tm["Symbol"].dropna()
          if str(s).strip()
      })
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

  swing_highs = highs[1:-1][
      (highs[1:-1] >= highs[:-2]) & (highs[1:-1] >= highs[2:])
  ]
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
  if abs(roc_val) < roc_threshold:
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
        float(prev_days_df["Close"].iloc[-1])
        if not prev_days_df.empty
        else day_open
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
    rvol_val = (
        (float(latest["Volume"]) / session_frac) / avg_vol_20
        if avg_vol_20 > 0
        else 0.0
    )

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

  bar_range = float(latest["High"] - latest["Low"])
  clv = ((cmp_val - float(latest["Low"])) / bar_range) if bar_range > 0 else 0.5

  delta = data["Close"].diff()
  avg_gain = (
      delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
  )
  avg_loss = (
      (-delta.clip(upper=0))
      .ewm(alpha=1 / 14, min_periods=14, adjust=False)
      .mean()
  )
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

  demand_zone, supply_zone = detect_demand_supply_zones(
      data.iloc[:-1], cmp_val, lookback=40
  )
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
  def highlight_entry(col: pd.Series) -> list[str]:
    styles = []
    for idx in col.index:
      cmp_val = df.loc[idx, "CMP"]
      entry_val = df.loc[idx, "Entry_Trigger"]
      if cmp_val > entry_val:
        styles.append(
            "background-color: rgba(22, 163, 74, 0.22); color: #15803d;"
            " font-weight: 600;"
        )
      elif cmp_val < entry_val:
        styles.append(
            "background-color: rgba(220, 38, 38, 0.22); color: #b91c1c;"
            " font-weight: 600;"
        )
      else:
        styles.append("")
    return styles

  return df.style.apply(highlight_entry, subset=["Entry_Trigger"]).format({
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
  })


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
# Sidebar Workspace Switcher (keeps both tools clean)
# ---------------------------------------------------------------------------
st.sidebar.title("NSE Intraday Suite")
active_module = st.sidebar.radio(
    "Workspace",
    ["Live Stock Scanner", "Contract Note Journal"],
    index=0,
)
st.sidebar.divider()


# ---------------------------------------------------------------------------
# MODULE 1: NSE Live Moving Stock Scanner
# ---------------------------------------------------------------------------
if active_module == "Live Stock Scanner":
  st.subheader("NSE Live Moving Stock Scanner (±1% Momentum Engine)")

  auto_refresh = st.sidebar.checkbox("Auto-refresh every 60s", value=True)
  interval = st.sidebar.selectbox("Candle Interval", ["5m", "15m", "1d"], index=0)
  period = "6mo" if interval == "1d" else "5d"

  col_p1, col_p2 = st.sidebar.columns(2)
  min_price = col_p1.number_input(
      "Min Price (₹)", min_value=1.0, max_value=10000.0, value=30.0, step=10.0
  )
  max_price = col_p2.number_input(
      "Max Price (₹)", min_value=50.0, max_value=50000.0, value=1000.0, step=50.0
  )
  min_turnover_cr = st.sidebar.number_input(
      "Min Prev Day Turnover (₹ Cr)",
      min_value=0.0,
      max_value=1000.0,
      value=15.0,
      step=5.0,
  )

  col_m1, col_m2 = st.sidebar.columns(2)
  min_day_move_pct = col_m1.number_input(
      "Min Day Move (%)", min_value=0.1, max_value=10.0, value=0.50, step=0.1
  )
  max_day_move_pct = col_m2.number_input(
      "Max Day Move (%)", min_value=1.0, max_value=20.0, value=15.00, step=0.25
  )

  roc_threshold = st.sidebar.number_input(
      "Burst ROC Threshold (±%)",
      min_value=0.1,
      max_value=15.0,
      value=0.55,
      step=0.05,
  )
  roc_period = st.sidebar.slider("ROC Lookback Bars", min_value=2, max_value=20, value=4)
  rvol_min = st.sidebar.slider(
      "Min Time-Adjusted RVOL", min_value=1.0, max_value=5.0, value=1.5, step=0.1
  )
  base_bars = st.sidebar.slider("Opening Base Candles", min_value=1, max_value=6, value=3)
  min_room_pct = st.sidebar.number_input(
      "Min Clear Room to Zone (%)",
      min_value=0.5,
      max_value=5.0,
      value=1.35,
      step=0.1,
  )
  atr_pct_min = st.sidebar.number_input(
      "Min ATR %", min_value=0.1, max_value=10.0, value=0.35, step=0.05
  )
  signal_filter = st.sidebar.radio(
      "Signal Filter", ["All Signals", "BUY Only", "SELL Only"], index=0
  )

  if st.sidebar.button("Refresh Now", use_container_width=True):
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
          "No stocks matched the current price/turnover filter. Adjust filters"
          " or click Refresh Now."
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
    )

    status_label = "AUTO-REFRESH ON (60s)" if auto_refresh else "AUTO-REFRESH OFF"
    st.caption(
        f"Last Scan: **{last_scan_ist}** | TF: **{interval}** | Day Move"
        f" Window: **±{min_day_move_pct:.2f}% to ±{max_day_move_pct:.2f}%** |"
        f" Burst ROC({roc_period}): **±{roc_threshold:.2f}%** | Status:"
        f" **{status_label}** | Universe: **{universe_source}**"
    )

    if df_signals.empty:
      st.info(
          f"Scanned {len(filtered_tickers)} stocks — none are currently"
          f" breaking out inside the ±{min_day_move_pct:.2f}% to"
          f" ±{max_day_move_pct:.2f}% expansion window."
      )
    else:
      if signal_filter == "BUY Only":
        filtered = df_signals[df_signals["Signal"] == "BUY"].reset_index(
            drop=True
        )
      elif signal_filter == "SELL Only":
        filtered = df_signals[df_signals["Signal"] == "SELL"].reset_index(
            drop=True
        )
      else:
        filtered = df_signals.reset_index(drop=True)

      m1, m2, m3, m4 = st.columns(4)
      m1.metric("Active Movers", len(filtered))
      m2.metric(
          "BUY / SELL",
          f"{(filtered['Signal'] == 'BUY').sum()} /"
          f" {(filtered['Signal'] == 'SELL').sum()}",
      )
      m3.metric(
          "Top Strength",
          f"{filtered['Strength_Score'].max():.1f}/100"
          if not filtered.empty
          else "—",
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
      st.dataframe(
          style_entry_column(view_df), use_container_width=True, hide_index=True
      )

      if not view_df.empty:
        file_bytes, file_name, mime_type = build_download_payload(view_df)
        st.download_button(
            label=f"Download Movers ({file_name.split('.')[-1].upper()})",
            data=file_bytes,
            file_name=file_name,
            mime=mime_type,
        )

  render_live_scanner()


# ---------------------------------------------------------------------------
# MODULE 2: Contract Note Reader & Intraday Trade Journal
# ---------------------------------------------------------------------------
else:
  st.subheader("TradeLedger IN — Intraday Trade Journal & Performance Analyzer")

  import_mode = st.sidebar.radio(
      "Import Source",
      ["Upload PDF / CSV", "Paste Annexure A Text", "Manual Trade Entry"],
  )
  trade_date = st.sidebar.date_input(
      "Trade Date", value=datetime.now(IST)
  ).strftime("%Y-%m-%d")

  if import_mode == "Upload PDF / CSV":
    uploaded = st.sidebar.file_uploader(
        "Contract Note (PDF, CSV, XLSX)", type=["pdf", "csv", "xlsx"]
    )
    pdf_pwd = st.sidebar.text_input(
        "PDF Password (PAN in UPPERCASE)", type="password"
    )
    if uploaded and st.sidebar.button(
        "Parse & Add to Journal", type="primary", use_container_width=True
    ):
      try:
        name = uploaded.name.lower()
        raw_bytes = uploaded.read()
        if name.endswith(".pdf"):
          fills, raw_text = extract_trades_from_pdf(
              raw_bytes, pdf_pwd, trade_date
          )
          with st.expander("Preview Extracted Raw PDF Text"):
            st.text(raw_text[:4000])
        elif name.endswith(".csv"):
          fills = pd.read_csv(BytesIO(raw_bytes))
        else:
          fills = pd.read_excel(BytesIO(raw_bytes))

        if fills.empty:
          st.sidebar.warning(
              "No trade rows matched automatically. Check raw text preview or"
              " use Paste mode."
          )
        else:
          rt_df = fifo_pair_trades(fills)
          if rt_df.empty:
            st.sidebar.warning(
                "Found fills, but could not form complete Buy/Sell round-trips."
            )
          else:
            existing_ids = {
                t["Trade_ID"] for t in st.session_state.db["trades"]
            }
            added = [
                r
                for r in rt_df.to_dict("records")
                if r["Trade_ID"] not in existing_ids
            ]
            st.session_state.db["trades"].extend(added)
            save_db(st.session_state.db)
            st.sidebar.success(f"Added {len(added)} round-trip trades.")
      except Exception as e:
        st.sidebar.error(f"Error: {e}")

  elif import_mode == "Paste Annexure A Text":
    pasted = st.sidebar.text_area(
        "Paste rows (Time Symbol BUY/SELL Qty Price)", height=160
    )
    if st.sidebar.button(
        "Parse Pasted Text", type="primary", use_container_width=True
    ):
      fills = parse_contract_note_text(pasted, trade_date)
      rt_df = fifo_pair_trades(fills)
      if rt_df.empty:
        st.sidebar.warning("No round-trip pairs found. Check format.")
      else:
        st.session_state.db["trades"].extend(rt_df.to_dict("records"))
        save_db(st.session_state.db)
        st.sidebar.success(f"Added {len(rt_df)} trades.")

  else:
    with st.sidebar.form("manual_form"):
      sym = st.text_input("Symbol", "RELIANCE").upper()
      direction = st.selectbox("Direction", ["LONG", "SHORT"])
      qty = st.number_input("Qty", min_value=1, value=100)
      e_time = st.text_input("Entry Time (HH:MM:SS)", "09:35:00")
      x_time = st.text_input("Exit Time (HH:MM:SS)", "10:15:00")
      e_price = st.number_input("Entry Price", min_value=0.01, value=1000.0)
      x_price = st.number_input("Exit Price", min_value=0.01, value=1010.0)
      if st.form_submit_button(
          "Add Trade", type="primary", use_container_width=True
      ):
        buy_val = qty * (e_price if direction == "LONG" else x_price)
        sell_val = qty * (x_price if direction == "LONG" else e_price)
        gross = sell_val - buy_val
        ch = compute_intraday_charges(buy_val, sell_val)
        tid = (
            f"{trade_date}_{sym}_{e_time}_{len(st.session_state.db['trades'])+1}"
        )
        st.session_state.db["trades"].append({
            "Trade_ID": tid,
            "Date": trade_date,
            "Symbol": sym,
            "Direction": direction,
            "Qty": int(qty),
            "Entry_Time": e_time,
            "Exit_Time": x_time,
            "Entry_Price": round(e_price, 2),
            "Exit_Price": round(x_price, 2),
            "Gross_PnL": round(gross, 2),
            **ch,
            "Net_PnL": round(gross - ch["Total_Charges"], 2),
        })
        save_db(st.session_state.db)
        st.sidebar.success(f"Added {sym} ({direction}).")

  st.sidebar.divider()
  col_s1, col_s2 = st.sidebar.columns(2)
  if col_s1.button("Load Sample", use_container_width=True):
    rt_df = fifo_pair_trades(load_sample_fills())
    st.session_state.db["trades"] = rt_df.to_dict("records")
    save_db(st.session_state.db)
    st.rerun()

  if col_s2.button("Clear All", use_container_width=True):
    st.session_state.db = {"trades": [], "journal": {}}
    save_db(st.session_state.db)
    st.rerun()

  trades_list = st.session_state.db["trades"]
  if not trades_list:
    st.info(
        "Upload your contract note PDF/CSV in the sidebar, paste Annexure A"
        " text, or click **Load Sample** to explore."
    )
    st.stop()

  df = pd.DataFrame(trades_list)
  journal_map = st.session_state.db["journal"]

  df["Setup"] = df["Trade_ID"].map(
      lambda x: journal_map.get(x, {}).get("setup", "Untagged")
  )
  df["Emotion"] = df["Trade_ID"].map(
      lambda x: journal_map.get(x, {}).get("emotion", "Neutral")
  )
  df["Rule_Followed"] = df["Trade_ID"].map(
      lambda x: journal_map.get(x, {}).get("rule_followed", "Yes")
  )
  df["Notes"] = df["Trade_ID"].map(
      lambda x: journal_map.get(x, {}).get("notes", "")
  )
  df["Hour"] = df["Entry_Time"].astype(str).str.slice(0, 2) + ":00"

  net_pnl = df["Net_PnL"].sum()
  gross_pnl = df["Gross_PnL"].sum()
  total_charges = df["Total_Charges"].sum()
  wins = df[df["Net_PnL"] > 0]
  losses = df[df["Net_PnL"] <= 0]
  win_rate = (len(wins) / len(df)) * 100 if len(df) else 0.0
  gross_win = wins["Net_PnL"].sum()
  gross_loss = abs(losses["Net_PnL"].sum())
  profit_factor = (gross_win / gross_loss) if gross_loss > 0 else np.inf
  expectancy = df["Net_PnL"].mean()

  cum = df["Net_PnL"].cumsum()
  peak = cum.cummax()
  max_dd = (cum - peak).min()

  k1, k2, k3, k4, k5, k6 = st.columns(6)
  k1.metric("Net P&L (₹)", f"₹{net_pnl:,.2f}", f"Gross: ₹{gross_pnl:,.2f}")
  k2.metric(
      "Charges Drag",
      f"₹{total_charges:,.2f}",
      f"{(total_charges/abs(gross_pnl)*100):.1f}% of |Gross|"
      if gross_pnl != 0
      else "—",
  )
  k3.metric("Win Rate", f"{win_rate:.1f}%", f"{len(wins)}W / {len(losses)}L")
  k4.metric(
      "Profit Factor",
      f"{profit_factor:.2f}" if np.isfinite(profit_factor) else "∞",
  )
  k5.metric("Expectancy / Trade", f"₹{expectancy:,.2f}")
  k6.metric("Max Drawdown", f"₹{max_dd:,.2f}")

  tab_dash, tab_journal, tab_charges, tab_export = st.tabs(
      ["Analytics", "Trade Journal", "Charge Breakdown", "Export"]
  )

  with tab_dash:
    c1, c2 = st.columns(2)
    with c1:
      eq_fig = go.Figure()
      eq_fig.add_trace(
          go.Scatter(
              x=list(range(1, len(df) + 1)),
              y=cum,
              mode="lines+markers",
              name="Cumulative Net P&L",
          )
      )
      eq_fig.update_layout(
          title="Cumulative Equity Curve (₹)",
          xaxis_title="Trade #",
          yaxis_title="Net P&L (₹)",
      )
      st.plotly_chart(eq_fig, use_container_width=True)

    with c2:
      hr_df = df.groupby("Hour", as_index=False)["Net_PnL"].sum()
      st.plotly_chart(
          px.bar(
              hr_df,
              x="Hour",
              y="Net_PnL",
              title="Hourly Net P&L (IST)",
              color="Net_PnL",
              color_continuous_scale=["#ef4444", "#22c55e"],
          ),
          use_container_width=True,
      )

    c3, c4 = st.columns(2)
    with c3:
      sym_df = (
          df.groupby("Symbol", as_index=False)["Net_PnL"]
          .sum()
          .sort_values("Net_PnL")
      )
      st.plotly_chart(
          px.bar(
              sym_df,
              x="Net_PnL",
              y="Symbol",
              orientation="h",
              title="P&L by Symbol (₹)",
              color="Net_PnL",
              color_continuous_scale=["#ef4444", "#22c55e"],
          ),
          use_container_width=True,
      )

    with c4:
      setup_df = df.groupby("Setup", as_index=False)["Net_PnL"].sum()
      st.plotly_chart(
          px.bar(
              setup_df,
              x="Setup",
              y="Net_PnL",
              title="P&L by Setup Tag (₹)",
              color="Net_PnL",
              color_continuous_scale=["#ef4444", "#22c55e"],
          ),
          use_container_width=True,
      )

  with tab_journal:
    st.subheader("Edit Journal Entry")
    selected_id = st.selectbox("Select Trade to Tag", df["Trade_ID"].tolist())
    existing = journal_map.get(selected_id, {})

    setups_list = [
        "Untagged",
        "Opening-Base Breakout",
        "ROC Momentum",
        "RVOL Surge",
        "Mean Reversion",
        "Scalp",
        "Impulse",
    ]
    emotions_list = [
        "Neutral",
        "Disciplined",
        "FOMO",
        "Revenge",
        "Anxious",
        "Confident",
    ]

    with st.form("journal_entry_form"):
      jc1, jc2, jc3 = st.columns(3)
      setup = jc1.selectbox(
          "Setup",
          setups_list,
          index=setups_list.index(existing.get("setup", "Untagged"))
          if existing.get("setup", "Untagged") in setups_list
          else 0,
      )
      emotion = jc2.selectbox(
          "Emotion",
          emotions_list,
          index=emotions_list.index(existing.get("emotion", "Neutral"))
          if existing.get("emotion", "Neutral") in emotions_list
          else 0,
      )
      rule = jc3.selectbox(
          "Rule Followed?",
          ["Yes", "No"],
          index=0 if existing.get("rule_followed", "Yes") == "Yes" else 1,
      )
      notes = st.text_area(
          "Trade Notes / Mistake Review", value=existing.get("notes", "")
      )

      if st.form_submit_button("Save Journal Note", type="primary"):
        st.session_state.db["journal"][selected_id] = {
            "setup": setup,
            "emotion": emotion,
            "rule_followed": rule,
            "notes": notes,
        }
        save_db(st.session_state.db)
        st.success("Saved.")
        st.rerun()

    st.dataframe(
        df[[
            "Date",
            "Symbol",
            "Direction",
            "Qty",
            "Entry_Time",
            "Exit_Time",
            "Entry_Price",
            "Exit_Price",
            "Gross_PnL",
            "Total_Charges",
            "Net_PnL",
            "Setup",
            "Emotion",
            "Rule_Followed",
            "Notes",
        ]],
        use_container_width=True,
        hide_index=True,
    )

  with tab_charges:
    charge_cols = [
        "Brokerage",
        "STT",
        "Exchange_Txn",
        "SEBI",
        "Stamp_Duty",
        "GST",
    ]
    totals = df[charge_cols].sum().reset_index()
    totals.columns = ["Component", "Amount_INR"]
    st.plotly_chart(
        px.pie(
            totals,
            names="Component",
            values="Amount_INR",
            title="2026 Statutory & Brokerage Breakdown",
        ),
        use_container_width=True,
    )
    st.dataframe(totals, use_container_width=True, hide_index=True)

  with tab_export:
    st.download_button(
        "Download Journal as CSV",
        df.to_csv(index=False).encode("utf-8"),
        "trade_journal.csv",
        "text/csv",
        use_container_width=True,
    )

    xl_buf = BytesIO()
    with pd.ExcelWriter(xl_buf, engine="openpyxl") as writer:
      df.to_excel(writer, index=False, sheet_name="Trade_Journal")
    st.download_button(
        "Download Journal as Excel (.xlsx)",
        xl_buf.getvalue(),
        "trade_journal.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )
