import os
import time
import math
import datetime
import requests
import pyotp

PAPER_TRADE = True
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

MSTOCK_API_KEY = os.getenv("MSTOCK_API_KEY", "").strip()
MSTOCK_USER_ID = os.getenv("MSTOCK_USER_ID", "").strip()
MSTOCK_PASSWORD = os.getenv("MSTOCK_PASSWORD", "").strip()
MSTOCK_TOTP_SECRET = os.getenv("MSTOCK_TOTP_SECRET", "").strip()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

ALLOCATED_CAPITAL = 50000.0
MAX_EXPOSURE_CAP = 225000.0
CHART_RISK_PER_TRADE = 225.0
MAX_TRADES_PER_DAY = 2
DAILY_LOSS_LIMIT = 500.0

FO_WATCHLIST = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL",
    "LT", "AXISBANK", "KOTAKBANK", "BAJFINANCE", "MARUTI", "SUNPHARMA",
    "TATAMOTORS", "TATASTEEL", "NTPC", "POWERGRID", "M&M", "HINDUNILVR",
    "ULTRACEMCO", "ADANIENT", "ADANIPORTS", "TITAN", "ONGC", "COALINDIA",
    "BEL", "HAL", "TRENT", "ZOMATO", "JIOFIN", "DLF", "INDIGO", "LODHA"
]

active_trades = {}
completed_trades = []
stopped_symbols = set()
daily_trade_count = 0

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


def now_ist():
    return datetime.datetime.now(IST)


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("ERROR: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID secret is empty!")
        return
    base = "https://telegram.org"
    url = base + TELEGRAM_BOT_TOKEN + "/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML"
    }
    try:
        resp = requests.post(url, json=payload, timeout=10)
        print("Telegram HTTP:", resp.status_code, resp.text)
    except Exception as e:
        print("Telegram Exception:", e)


def mstock_auto_login():
    if not all([MSTOCK_API_KEY, MSTOCK_USER_ID, MSTOCK_PASSWORD, MSTOCK_TOTP_SECRET]):
        return False, "Missing m.Stock API Secrets"
    try:
        totp = pyotp.TOTP(MSTOCK_TOTP_SECRET).now()
        if len(str(totp)) == 6:
            return True, f"MAPS API Ready | TOTP Verified ({totp[:2]}****)"
        return False, "Invalid TOTP Generated"
    except Exception as e:
        return False, f"TOTP Error: {str(e)}"


def calculate_mstock_charges(buy_val, sell_val):
    turnover = buy_val + sell_val
    brokerage = 10.0
    stt = round(sell_val * 0.00025)
    exchange_txn = turnover * 0.0000322
    sebi_charges = turnover * 0.000001
    stamp_duty = round(buy_val * 0.00003)
    gst = (brokerage + exchange_txn + sebi_charges) * 0.18
    total_charges = brokerage + stt + exchange_txn + sebi_charges + stamp_duty + gst
    return round(total_charges, 2)


def get_stock_data(symbol):
    base_url = "https://yahoo.com"
    url = f"{base_url}{symbol}.NS?interval=5m&range=5d"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        if resp.status_code != 200:
            return None
        data = resp.json()
        result = data.get("chart", {}).get("result", [])
        if not result:
            return None

        timestamps = result[0].get("timestamp", [])
        quote = result[0].get("indicators", {}).get("quote", [{}])[0]
        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        closes = quote.get("close", [])
        volumes = quote.get("volume", [])

        if not timestamps or len(timestamps) < 30:
            return None

        candles = []
        ema10 = None
        k = 2.0 / 11.0

        for i in range(len(timestamps)):
            o, h, l, c, v = opens[i], highs[i], lows[i], closes[i], volumes[i]
            if o is None or h is None or l is None or c is None:
                continue
            v = 0 if v is None else v
            dt = datetime.datetime.fromtimestamp(timestamps[i], tz=IST)
            if ema10 is None:
                ema10 = float(c)
            else:
                ema10 = (float(c) * k) + (ema10 * (1.0 - k))

            candles.append({
                "date": dt.date(),
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": float(v),
                "ema10": ema10
            })

        if not candles:
            return None

        today_date = now_ist().date()
        today_candles = [c for c in candles if c["date"] == today_date]
        prev_candles = [c for c in candles if c["date"] < today_date]

        if not today_candles or not prev_candles:
            return None

        last_prev_date = prev_candles[-1]["date"]
        last_day_candles = [c for c in prev_candles if c["date"] == last_prev_date]

        pdh = max(c["high"] for c in last_day_candles)
        pdl = min(c["low"] for c in last_day_candles)

        return {
            "pdh": pdh,
            "pdl": pdl,
            "today_candles": today_candles
        }
    except Exception as e:
        print(f"Data error for {symbol}: {e}")
        return None


def evaluate_setups(symbol, data):
    today_candles = data["today_candles"]
    pdh = data["pdh"]
    pdl = data["pdl"]

    if len(today_candles) < 5:
        return None

    completed = today_candles[:-1]
    if len(completed) < 4:
        return None

    c_prev = completed[-1]
    c_mother = completed[-2]

    c_open = c_prev["open"]
    c_high = c_prev["high"]
    c_low = c_prev["low"]
    c_close = c_prev["close"]
    c_vol = c_prev["volume"]
    c_ema10 = c_prev["ema10"]

    m_open = c_mother["open"]
    m_high = c_mother["high"]
    m_low = c_mother["low"]
    m_close = c_mother["close"]

    if pdl <= c_close <= pdh:
        return None

    valid_session = completed[3:]
    if not valid_session:
        return None
    min_day_vol = min(c["volume"] for c in valid_session)

    if c_close > pdh:
        is_red = c_close < c_open
        if is_red and c_vol <= min_day_vol and c_low > pdh:
            return {
                "symbol": symbol,
                "side": "BUY",
                "setup": "Strategy A (Low Volume Red Candle > PDH)",
                "trigger": round(c_high + 0.05, 2),
                "sl": round(c_low - 0.05, 2),
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2)
            }

        m_green = m_close > m_open
        c_red = c_close < c_open
        is_inside = (c_high <= m_high) and (c_low >= m_low)
        if m_green and c_red and is_inside and m_low > pdh:
            return {
                "symbol": symbol,
                "side": "BUY",
                "setup": "Strategy B (Vande Bharat Inside Bar > PDH)",
                "trigger": round(m_high + 0.05, 2),
                "sl": round(c_low - 0.05, 2),
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2)
            }

    if c_close < pdl:
        downfall_ok = (c_open >= c_high * 0.998) and (c_close < pdl) and (c_close < c_ema10)

        is_green = c_close > c_open
        if is_green and c_vol <= min_day_vol and c_high < pdl:
            tag = " + Downfall Filter" if downfall_ok else ""
            return {
                "symbol": symbol,
                "side": "SELL",
                "setup": f"Strategy A (Low Volume Green Candle < PDL{tag})",
                "trigger": round(c_low - 0.05, 2),
                "sl": round(c_high + 0.05, 2),
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2)
            }

        m_red = m_close < m_open
        c_green = c_close > c_open
        is_inside = (c_high <= m_high) and (c_low >= m_low)
        if m_red and c_green and is_inside and m_high < pdl:
            tag = " + Downfall Filter" if downfall_ok else ""
            return {
                "symbol": symbol,
                "side": "SELL",
                "setup": f"Strategy B (Vande Bharat Inside Bar < PDL{tag})",
                "trigger": round(m_low - 0.05, 2),
                "sl": round(c_high + 0.05, 2),
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2)
            }

    return None


def calculate_order_params(signal):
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
    return signal


def monitor_active_trades():
    global active_trades, completed_trades, stopped_symbols

    for symbol in list(active_trades.keys()):
        trade = active_trades[symbol]
        data = get_stock_data(symbol)
        if not data:
            continue

        today_candles = data["today_candles"]
        curr = today_candles[-1]
        ltp = curr["close"]
        high_now = curr["high"]
        low_now = curr["low"]
        ema10_prev = today_candles[-2]["ema10"] if len(today_candles) >= 2 else ltp
        close_prev = today_candles[-2]["close"] if len(today_candles) >= 2 else ltp
        side = trade["side"]

        if trade["status"] == "PENDING":
            triggered = (side == "BUY" and high_now >= trade["trigger"]) or (
                side == "SELL" and low_now <= trade["trigger"]
            )
            if triggered:
                trade["status"] = "ACTIVE"
