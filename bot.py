import os
import time
import pyotp
import requests
import pandas as pd
from datetime import datetime, time as dtime, timezone, timedelta
from tradingapi_b.mconnect import MConnectB

# ==============================================================================
# 1. CONFIGURATION & STRICT MASTER RULES 5.0 (TELEGRAM ONLY - NO CSV)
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
        base = "https://" + "api.telegram.org" + "/bot"
        url = f"{base}{TG_TOKEN}/sendMessage"
        requests.post(url, json={"chat_id": str(TG_CHAT_ID).strip(), "text": msg, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        print(f"Telegram Error: {e}")

def parse_response(resp):
    return resp.json() if hasattr(resp, 'json') else resp

def login_mstock():
    totp = pyotp.TOTP(TOTP_SECRET).now()
    login_raw = mconnect.login(USER_ID, PASSWORD)
    login_resp = parse_response(login_raw)
    data = login_resp.get('data') or {}
    req_token = data.get('refreshToken') or data.get('request_token') or data.get('ugid') or data.get('jwtToken')
    if not req_token:
        raise Exception(f"Token not found in login response: {login_resp}")
    mconnect.generate_session(API_KEY, req_token, totp)
    send_telegram(f"🤖 <b>Master Rules 5.0 Bot ચાલુ થયો!</b>\n⏰ સમય: {ist_now().strftime('%H:%M:%S')} IST\n📊 મોડ: Paper Trade + Live P&L Report")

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

def calc_mstock_charges(entry_price, exit_price, qty, side):
    buy_val = (entry_price if side == "BUY" else exit_price) * qty
    sell_val = (exit_price if side == "BUY" else entry_price) * qty
    turnover = buy_val + sell_val
    brokerage = 10.0  # ₹5 Buy + ₹5 Sell
    stt = round(sell_val * 0.00025)
    txn_charges = turnover * 0.0000325
    sebi_charges = turnover * 0.000001
    stamp_duty = round(buy_val * 0.00003)
    gst = (brokerage + txn_charges + sebi_charges) * 0.18
    return round(brokerage + stt + txn_charges + sebi_charges + stamp_duty + gst, 2)

def monitor_active_trades(active_trades, completed_trades):
    for trade in list(active_trades):
        try:
            df = get_5min_candles(trade['token'])
            last_candle = df.iloc[-1]
            curr_high = last_candle['high']
            curr_low = last_candle['low']
            curr_close = last_candle['close']
            ema10 = last_candle['ema10']
            now_str = ist_now().strftime("%H:%M:%S")

            if not trade['triggered']:
                if (trade['side'] == "BUY" and curr_high >= trade['trigger']) or (trade['side'] == "SELL" and curr_low <= trade['trigger']):
                    trade['triggered'] = True
                    trade['entry_time'] = now_str
                    send_telegram(f"⚡ <b>ORDER TRIGGERED!</b>\n📌 {trade['symbol']} ({trade['side']})\n🎯 Entry: ₹{trade['trigger']} | Qty: {trade['qty']}")
                continue

            if trade['side'] == "BUY":
                if curr_low <= trade['current_sl']:
                    status = "CSL Hit (50% 1:2 + 50% Cost)" if trade['half_booked'] else "SL Hit ❌"
                    finalize_trade(trade, trade['current_sl'], status, now_str, active_trades, completed_trades)
                elif not trade['half_booked'] and curr_high >= trade['target_1_2']:
                    trade['half_booked'] = True
                    trade['current_sl'] = trade['trigger']
                    send_telegram(f"🎯 <b>1:2 TARGET HIT (50% BOOKED)!</b>\n📌 {trade['symbol']}\n💰 50% બુક @ ₹{trade['target_1_2']}\n🛡 બાકી 50% SL Cost-to-Cost (₹{trade['trigger']}) પર સેટ!")
                elif trade['half_booked'] and curr_close < ema10:
                    finalize_trade(trade, curr_close, "10 EMA Trail Exit ✅", now_str, active_trades, completed_trades)

            else:  # SELL SIDE
                if curr_high >= trade['current_sl']:
                    status = "CSL Hit (50% 1:2 + 50% Cost)" if trade['half_booked'] else "SL Hit ❌"
                    finalize_trade(trade, trade['current_sl'], status, now_str, active_trades, completed_trades)
                elif not trade['half_booked'] and curr_low <= trade['target_1_2']:
                    trade['half_booked'] = True
                    trade['current_sl'] = trade['trigger']
                    send_telegram(f"🎯 <b>1:2 TARGET HIT (50% BOOKED)!</b>\n📌 {trade['symbol']}\n💰 50% બુક @ ₹{trade['target_1_2']}\n🛡 બાકી 50% SL Cost-to-Cost (₹{trade['trigger']}) પર સેટ!")
                elif trade['half_booked'] and curr_close > ema10:
                    finalize_trade(trade, curr_close, "10 EMA Trail Exit ✅", now_str, active_trades, completed_trades)

        except Exception as e:
            print(f"Monitor error {trade['symbol']}: {e}")

def finalize_trade(trade, exit_price, status, exit_time, active_trades, completed_trades):
    qty = trade['qty']
    entry = trade['trigger']

    if trade['half_booked']:
        half_q = qty // 2
        rem_q = qty - half_q
        if trade['side'] == "BUY":
            gross = ((trade['target_1_2'] - entry) * half_q) + ((exit_price - entry) * rem_q)
        else:
            gross = ((entry - trade['target_1_2']) * half_q) + ((entry - exit_price) * rem_q)
        avg_exit = round((trade['target_1_2'] * half_q + exit_price * rem_q) / qty, 2)
    else:
