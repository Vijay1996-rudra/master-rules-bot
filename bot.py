import os
import csv
import time
import pyotp
import requests
import pandas as pd
from datetime import datetime, time as dtime, timezone, timedelta
from tradingapi_b.mconnect import MConnectB

# ==============================================================================
# 1. CONFIGURATION & STRICT MASTER RULES 5.0 (PAPER TRADE + TELEGRAM ALERT)
# ==============================================================================
PAPER_TRADE = True
API_KEY = os.environ.get("MSTOCK_API_KEY")
USER_ID = os.environ.get("MSTOCK_USER_ID")
PASSWORD = os.environ.get("MSTOCK_PASSWORD")
TOTP_SECRET = os.environ.get("MSTOCK_TOTP_SECRET")

TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

CAPITAL = 50000.0
MAX_EXPOSURE = 225000.0
CHART_RISK_RPT = 225.0
MAX_TRADES_PER_DAY = 2
SL_GAP_PERCENT = 0.001

IST = timezone(timedelta(hours=5, minutes=30))
LOG_FILE = "paper_trades_log.csv"

WATCHLIST = [
    {"symbol": "RELIANCE-EQ", "token": "2885"},
    {"symbol": "INFY-EQ", "token": "1594"},
    {"symbol": "TCS-EQ", "token": "11536"},
    {"symbol": "HDFCBANK-EQ", "token": "1333"},
    {"symbol": "ICICIBANK-EQ", "token": "4963"},
    {"symbol": "SBIN-EQ", "token": "3045"},
    {"symbol": "TATAMOTORS-EQ", "token": "3456"},
    {"symbol": "AXISBANK-EQ", "token": "5900"},
    {"symbol": "BAJFINANCE-EQ", "token": "317"},
    {"symbol": "LT-EQ", "token": "11483"},
    {"symbol": "TECHM-EQ", "token": "13538"},
    {"symbol": "FORTIS-EQ", "token": "14592"}
]

mconnect = MConnectB()

def ist_now():
    return datetime.now(IST)

def send_telegram(msg):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    try:
        url = f"https://telegram.org{TG_TOKEN}/sendMessage"
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": msg, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        print(f"Telegram Error: {e}")

def parse_response(resp):
    return resp.json() if hasattr(resp, 'json') else resp

def login_mstock():
    totp = pyotp.TOTP(TOTP_SECRET).now()
    login_raw = mconnect.login(USER_ID, PASSWORD)
    login_resp = parse_response(login_raw)
    
    data = login_resp.get('data') or {}
    req_token = (
        data.get('refreshToken') or 
        data.get('request_token') or 
        data.get('ugid') or 
        data.get('jwtToken')
    )
    
    if not req_token:
        raise Exception(f"Token not found in login response: {login_resp}")
        
    gen_raw = mconnect.generate_session(API_KEY, req_token, totp)
    gen_resp = parse_response(gen_raw)
    status = gen_resp.get('status', 'OK')
    print(f"[{ist_now().strftime('%H:%M:%S')}] m.Stock API Login સફળ! Status: {status}")
    send_telegram(f"🤖 <b>Master Rules 5.0 Bot ચાલુ થયો!</b>\n⏰ સમય: {ist_now().strftime('%H:%M:%S')} IST\n📊 મોડ: Paper Trade (₹225 Risk)")

def get_5min_candles(token):
    today = ist_now().strftime("%Y-%m-%d")
    from_date = (ist_now() - timedelta(days=5)).strftime("%Y-%m-%d")
    resp_raw = mconnect.get_historical_chart("NSE", token, "5minute", from_date, today)
    resp = parse_response(resp_raw)
    df = pd.DataFrame(resp['data'], columns=['datetime', 'open', 'high', 'low', 'close', 'volume'])
    df['datetime'] = pd.to_datetime(df['datetime'])
    df['date'] = df['datetime'].dt.date
    df['ema10'] = df['close'].ewm(span=10, adjust=False).mean()
    return df

def analyze_stock(df):
    today_date = df['date'].iloc[-1]
    prev_days = df[df['date'] < today_date]
    if prev_days.empty:
        return None
    
    last_trading_date = prev_days['date'].max()
    prev_day_df = prev_days[prev_days['date'] == last_trading_date]
    
    pdh = prev_day_df['high'].max()
    pdl = prev_day_df['low'].min()
    
    today_df = df[df['date'] == today_date].reset_index(drop=True)
    if len(today_df) < 5:
        return None
    
    closed_df = today_df.iloc[:-1].copy()
    last_c = closed_df.iloc[-1]
    prev_c = closed_df.iloc[-2]
    
    day_open = closed_df.iloc[0]['open']
    day_high = closed_df['high'].max()
    lowest_vol_today = closed_df['volume'].min()
    
    # DOWNFALL (SELL) SETUP — Ultra-Strict Filter
    if (day_open >= day_high * 0.998) and (last_c['close'] < pdl) and (last_c['close'] < last_c['ema10']):
        if (last_c['close'] > last_c['open']) and (last_c['volume'] == lowest_vol_today):
            return {"side": "SELL", "setup": "Strategy A (Lowest Vol)", "trigger": round(last_c['low'] - 0.05, 2), "sl": round(last_c['high'] + 0.05, 2)}
        if (prev_c['close'] < prev_c['open']) and (last_c['close'] > last_c['open']):
            if (last_c['high'] <= prev_c['high']) and (last_c['low'] >= prev_c['low']):
                return {"side": "SELL", "setup": "Strategy B (Inside Bar)", "trigger": round(prev_c['low'] - 0.05, 2), "sl": round(last_c['high'] + 0.05, 2)}

    # UPWARD (BUY) SETUP
    if (last_c['close'] > pdh) and (last_c['close'] > last_c['ema10']):
        if (last_c['close'] < last_c['open']) and (last_c['volume'] == lowest_vol_today):
            return {"side": "BUY", "setup": "Strategy A (Lowest Vol)", "trigger": round(last_c['high'] + 0.05, 2), "sl": round(last_c['low'] - 0.05, 2)}
        if (prev_c['close'] > prev_c['open']) and (last_c['close'] < last_c['open']):
            if (last_c['high'] <= prev_c['high']) and (last_c['low'] >= prev_c['low']):
                return {"side": "BUY", "setup": "Strategy B (Inside Bar)", "trigger": round(prev_c['high'] + 0.05, 2), "sl": round(last_c['low'] - 0.05, 2)}
                
    return None

def calculate_order_params(signal):
    trigger = signal['trigger']
    sl = signal['sl']
    risk_per_share = abs(trigger - sl)
    if risk_per_share <= 0:
        return None
        
    raw_qty = int(CHART_RISK_RPT // risk_per_share)
    max_affordable_qty = int(MAX_EXPOSURE // trigger)
    qty = min(raw_qty, max_affordable_qty)
    if qty < 1:
        return None
        
    gap = round(trigger * SL_GAP_PERCENT, 2)
    if signal['side'] == "BUY":
        limit_price = round(trigger + gap, 2)
        target_1_2 = round(trigger + (2 * risk_per_share), 2)
    else:
        limit_price = round(trigger - gap, 2)
        target_1_2 = round(trigger - (2 * risk_per_share), 2)
        
    return {"qty": qty, "trigger": trigger, "limit": limit_price, "sl": sl, "target_1_2": target_1_2, "risk_rs": round(qty * risk_per_share, 2)}

def log_paper_trade(symbol, signal, params):
    file_exists = os.path.isfile(LOG_FILE)
    now_str = ist_now().strftime("%H:%M:%S")
    with open(LOG_FILE, mode='a', newline='') as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(["Date", "Time_IST", "Symbol", "Side", "Setup", "Qty", "Trigger", "Limit", "SL", "1:2_Target", "Chart_Risk"])
        writer.writerow([
            ist_now().strftime("%Y-%m-%d"), now_str,
            symbol, signal['side'], signal['setup'],
            params['qty'], params['trigger'], params['limit'],
            params['sl'], params['target_1_2'], params['risk_rs']
        ])
    
    alert_text = (
        f"🚨 <b>NEW PAPER TRADE ALERT!</b>\n\n"
        f"📌 <b>Stock:</b> {symbol}\n"
        f"📈 <b>Action:</b> {signal['side']}\n"
        f"🛠 <b>Setup:</b> {signal['setup']}\n"
        f"📦 <b>Qty:</b> {params['qty']}\n"
        f"🎯 <b>Trigger:</b> ₹{params['trigger']}\n"
        f"🏷 <b>Limit:</b> ₹{params['limit']}\n"
        f"🛑 <b>SL:</b> ₹{params['sl']}\n"
        f"💰 <b>1:2 Target:</b> ₹{params['target_1_2']}\n"
        f"⚠️ <b>Chart Risk:</b> ₹{params['risk_rs']}\n"
        f"⏰ <b>Time:</b> {now_str} IST"
    )
    print(alert_text)
    send_telegram(alert_text)

def run_bot():
    login_mstock()
    trades_taken_today = 0
    traded_symbols = set()
    
    while True:
        now = ist_now().time()
        if now >= dtime(14, 30):
            print("02:30 PM IST કટ-ઓફ સમય પૂરો. આજના માટે બોટ બંધ થાય છે.")
            send_telegram(f"🛑 <b>Master Rules 5.0 Bot બંધ થયો</b>\n⏰ સમય: 02:30 PM IST\n📊 આજના કુલ Paper Trades: {trades_taken_today}")
            break
            
        if now >= dtime(9, 30) and trades_taken_today < MAX_TRADES_PER_DAY:
            for stock in WATCHLIST:
                sym = stock['symbol']
                if sym in traded_symbols:
                    continue
                try:
                    df = get_5min_candles(stock['token'])
                    signal = analyze_stock(df)
                    if signal:
                        params = calculate_order_params(signal)
                        if params:
                            log_paper_trade(sym, signal, params)
                            traded_symbols.add(sym)
                            trades_taken_today += 1
                            if trades_taken_today >= MAX_TRADES_PER_DAY:
                                break
                except Exception as e:
                    print(f"Error checking {sym}: {e}")
                    
        time.sleep(60)

if __name__ == "__main__":
    run_bot()
    
