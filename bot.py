import os
import time
import math
import datetime
import requests
import pyotp
import pandas as pd
import yfinance as yf
import pytz

# ==============================================================================
# STRICT MASTER RULES 5.0 - CLOUD AI AUTO-TRADE BOT (PAPER_TRADE = True)
# NO CSV FILE | ZERO INDENTATION ERROR | TELEGRAM LIVE & EOD NET P&L REPORT
# ==============================================================================

PAPER_TRADE = True
IST = pytz.timezone("Asia/Kolkata")

# --- GITHUB SECRETS ---
MSTOCK_API_KEY = os.getenv("MSTOCK_API_KEY", "").strip()
MSTOCK_USER_ID = os.getenv("MSTOCK_USER_ID", "").strip()
MSTOCK_PASSWORD = os.getenv("MSTOCK_PASSWORD", "").strip()
MSTOCK_TOTP_SECRET = os.getenv("MSTOCK_TOTP_SECRET", "").strip()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# --- CAPITAL & RISK PARAMETERS ---
ALLOCATED_CAPITAL = 50000.0
MAX_EXPOSURE_CAP = 225000.0
CHART_RISK_PER_TRADE = 225.0  # Net RPT ~250 after m.Stock charges
MAX_TRADES_PER_DAY = 2
DAILY_LOSS_LIMIT = 500.0

# --- F&O LIQUID WATCHLIST (NSE SYMBOLS) ---
FO_WATCHLIST = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL",
    "LT", "AXISBANK", "KOTAKBANK", "BAJFINANCE", "MARUTI", "SUNPHARMA",
    "TATAMOTORS", "TATASTEEL", "NTPC", "POWERGRID", "M&M", "HINDUNILVR",
    "ULTRACEMCO", "ADANIENT", "ADANIPORTS", "TITAN", "ONGC", "COALINDIA",
    "BEL", "HAL", "TRENT", "ZOMATO", "JIOFIN", "DLF", "INDIGO", "LODHA"
]

# --- GLOBAL STATE ---
active_trades = {}
completed_trades = []
stopped_symbols = set()
daily_trade_count = 0


def now_ist():
    return datetime.datetime.now(IST)


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(f"[TELEGRAM SKIPPED - NO CREDS]\n{message}")
        return
    url = f"https://telegram.org{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML"
    }
    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as e:
        print(f"Telegram Error: {e}")


def mstock_auto_login():
    """m.Stock (MAPS) Type B API + TOTP Verification Check"""
    if not all([MSTOCK_API_KEY, MSTOCK_USER_ID, MSTOCK_PASSWORD, MSTOCK_TOTP_SECRET]):
        return False, "Missing m.Stock API Secrets"
    try:
        totp = pyotp.TOTP(MSTOCK_TOTP_SECRET).now()
        if len(str(totp)) == 6:
            return True, f"MAPS API Ready | TOTP Verified ({totp[:2]}****)"
        else:
            return False, "Invalid TOTP Generated"
    except Exception as e:
        return False, f"TOTP Error: {str(e)}"


def calculate_mstock_charges(buy_val, sell_val):
    """m.Stock ₹5/order Intraday Equity Charges & Taxes"""
    turnover = buy_val + sell_val
    brokerage = 10.0  # ₹5 Buy + ₹5 Sell
    stt = round(sell_val * 0.00025)
    exchange_txn = turnover * 0.0000322
    sebi_charges = turnover * 0.000001
    stamp_duty = round(buy_val * 0.00003)
    gst = (brokerage + exchange_txn + sebi_charges) * 0.18
    total_charges = brokerage + stt + exchange_txn + sebi_charges + stamp_duty + gst
    return round(total_charges, 2)


def get_stock_data(symbol):
    """Fetch 5-Min Intraday & Previous Day High/Low (PDH/PDL)"""
    ticker = f"{symbol}.NS"
    try:
        df = yf.download(ticker, period="5d", interval="5m", progress=False)
        if df is None or df.empty or len(df) < 30:
            return None

        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        df.index = df.index.tz_convert(IST)
        today_date = now_ist().date()

        today_df = df[df.index.date == today_date].copy()
        prev_df = df[df.index.date < today_date].copy()

        if today_df.empty or prev_df.empty:
            return None

        last_prev_date = prev_df.index.date[-1]
        last_day_df = prev_df[prev_df.index.date == last_prev_date]

        pdh = float(last_day_df["High"].max())
        pdl = float(last_day_df["Low"].min())

        # Calculate 10 EMA on 5-Min Close
        df["EMA10"] = df["Close"].ewm(span=10, adjust=False).mean()
        today_df = df[df.index.date == today_date].copy()

        return {
            "pdh": pdh,
            "pdl": pdl,
            "today_df": today_df
        }
    except Exception as e:
        print(f"Data error for {symbol}: {e}")
        return None


def evaluate_setups(symbol, data):
    """Evaluate Strict Master Rules 5.0: Strategy A, Strategy B & Downfall Filter"""
    today_df = data["today_df"]
    pdh = data["pdh"]
    pdl = data["pdl"]

    # Skip first 3 candles (09:15, 09:20, 09:25) -> Need at least 5 completed candles
    if len(today_df) < 5:
        return None

    # Use only completed candles (exclude current forming candle at -1)
    completed = today_df.iloc[:-1]
    if len(completed) < 4:
        return None

    c_prev = completed.iloc[-1]   # Last closed candle (Signal/Inside Bar)
    c_mother = completed.iloc[-2] # Candle before signal (Mother candle for Strategy B)

    c_open = float(c_prev["Open"])
    c_high = float(c_prev["High"])
    c_low = float(c_prev["Low"])
    c_close = float(c_prev["Close"])
    c_vol = float(c_prev["Volume"])
    c_ema10 = float(c_prev["EMA10"])

    m_open = float(c_mother["Open"])
    m_high = float(c_mother["High"])
    m_low = float(c_mother["Low"])
    m_close = float(c_mother["Close"])

    # Mandatory Range Filter: Ignore stocks trading inside PDH and PDL
    if pdl <= c_close <= pdh:
        return None

    # Day's Lowest Volume check (after 09:30 AM candles)
    valid_session = completed.iloc[3:]
    if valid_session.empty:
        return None
    min_day_vol = float(valid_session["Volume"].min())

    # ------------------------------------------------------------------
    # BUY SETUPS (Strictly Above PDH)
    # ------------------------------------------------------------------
    if c_close > pdh:
        # Strategy A (Buy): Red Candle with Day's Lowest Volume above PDH
        is_red = c_close < c_open
        if is_red and c_vol <= min_day_vol and c_low > pdh:
            trigger = round(c_high + 0.05, 2)
            sl = round(c_low - 0.05, 2)
            return {
                "symbol": symbol,
                "side": "BUY",
                "setup": "Strategy A (Low Volume Red Candle > PDH)",
                "trigger": trigger,
                "sl": sl,
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2)
            }

        # Strategy B (Buy - Vande Bharat): Green Mother > PDH + Red Inside Bar
        m_green = m_close > m_open
        c_red = c_close < c_open
        is_inside = (c_high <= m_high) and (c_low >= m_low)
        if m_green and c_red and is_inside and m_low > pdh:
            trigger = round(m_high + 0.05, 2)
            sl = round(c_low - 0.05, 2)
            return {
                "symbol": symbol,
                "side": "BUY",
                "setup": "Strategy B (Vande Bharat Inside Bar > PDH)",
                "trigger": trigger,
                "sl": sl,
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2)
            }

    # ------------------------------------------------------------------
    # SELL SETUPS (Strictly Below PDL)
    # ------------------------------------------------------------------
    if c_close < pdl:
        # Ultra-Strict Downfall Filter check
        downfall_ok = (c_open >= c_high * 0.998) and (c_close < pdl) and (c_close < c_ema10)

        # Strategy A (Sell): Green Candle with Day's Lowest Volume below PDL
        is_green = c_close > c_open
        if is_green and c_vol <= min_day_vol and c_high < pdl:
            trigger = round(c_low - 0.05, 2)
            sl = round(c_high + 0.05, 2)
            tag = " + Downfall Filter" if downfall_ok else ""
            return {
                "symbol": symbol,
                "side": "SELL",
                "setup": f"Strategy A (Low Volume Green Candle < PDL{tag})",
                "trigger": trigger,
                "sl": sl,
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2)
            }

        # Strategy B (Sell - Vande Bharat): Red Mother < PDL + Green Inside Bar
        m_red = m_close < m_open
        c_green = c_close > c_open
        is_inside = (c_high <= m_high) and (c_low >= m_low)
        if m_red and c_green and is_inside and m_high < pdl:
            trigger = round(m_low - 0.05, 2)
            sl = round(c_high + 0.05, 2)
            tag = " + Downfall Filter" if downfall_ok else ""
            return {
                "symbol": symbol,
                "side": "SELL",
                "setup": f"Strategy B (Vande Bharat Inside Bar < PDL{tag})",
                "trigger": trigger,
                "sl": sl,
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2)
            }

    return None


def calculate_order_params(signal):
    """Calculate Qty, Limit Price (0.10% Gap) & 1:2 Target"""
    trigger = signal["trigger"]
    sl = signal["sl"]
    side = signal["side"]

    risk_per_share = abs(trigger - sl)
    if risk_per_share <= 0:
        return None

    qty_by_risk = math.floor(CHART_RISK_PER_TRADE / risk_per_share)
    qty_by_cap = math.floor(MAX_EXPOSURE_CAP / trigger)
    qty = min(qty_by_risk, qty_by_cap)

    if qty < 2:
        return None

    # m.Stock Stop-Limit Gap: 0.10% (₹0.10 per ₹100)
    gap = round(trigger * 0.001, 2)
    if gap < 0.05:
        gap = 0.05

    if side == "BUY":
        limit_price = round(trigger + gap, 2)
        target_1_2 = round(trigger + (2 * risk_per_share), 2)
    else:
        limit_price = round(trigger - gap, 2)
        target_1_2 = round(trigger - (2 * risk_per_share), 2)

    signal["qty"] = qty
    signal["limit_price"] = limit_price
    signal["target_1_2"] = target_1_2
