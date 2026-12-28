import os
import time
import pyotp
import requests
import pandas as pd
from datetime import datetime, time as dtime, timezone, timedelta
from tradingapi_b.mconnect import MConnectB

API_KEY = os.environ.get("MSTOCK_API_KEY")
USER_ID = os.environ.get("MSTOCK_USER_ID")
PASSWORD = os.environ.get("MSTOCK_PASSWORD")
TOTP_SECRET = os.environ.get("MSTOCK_TOTP_SECRET")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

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
        url = f"https://telegram.org{TG_TOKEN}/sendMessage"
        requests.post(url, json={"chat_id": str(TG_CHAT_ID).strip(), "text": msg, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        print("TG Error:", e)

def parse_response(resp):
    return resp.json() if hasattr(resp, 'json') else resp

def login_mstock():
    totp = pyotp.TOTP(TOTP_SECRET).now()
    login_resp = parse_response(mconnect.login(USER_ID, PASSWORD))
    data = login_resp.get('data') or {}
    req_token = data.get('refreshToken') or data.get('request_token') or data.get('ugid') or data.get('jwtToken')
    if not req_token:
        raise Exception(f"Token missing: {login_resp}")
    mconnect.generate_session(API_KEY, req_token, totp)
    send_telegram(f"<b>Master Rules 5.0 Bot Started!</b>\nTime: {ist_now().strftime('%H:%M:%S')} IST\nMode: Paper Trade + Live P&L")

def get_5min_candles(token):
    today = ist_now().strftime("%Y-%m-%d")
    from_date = (ist_now() - timedelta(days=5)).strftime("%Y-%m-%d")
    resp = parse_response(mconnect.get_historical_chart("NSE", token, "5minute", from_date, today))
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
    prev_day_df = prev_days[prev_days['date'] == prev_days['date'].max()]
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
    lowest_vol = closed_df['volume'].min()

    if (day_open >= day_high * 0.998) and (last_c['close'] < pdl) and (last_c['close'] < last_c['ema10']):
        if (last_c['close'] > last_c['open']) and (last_c['volume'] == lowest_vol):
            return {"side": "SELL", "setup": "Strategy A (Lowest Vol)", "trigger": round(last_c['low'] - 0.05, 2), "sl": round(last_c['high'] + 0.05, 2)}
        if (prev_c['close'] < prev_c['open']) and (last_c['close'] > last_c['open']) and (last_c['high'] <= prev_c['high']) and (last_c['low'] >= prev_c['low']):
            return {"side": "SELL", "setup": "Strategy B (Inside Bar)", "trigger": round(prev_c['low'] - 0.05, 2), "sl": round(last_c['high'] + 0.05, 2)}

    if (last_c['close'] > pdh) and (last_c['close'] > last_c['ema10']):
        if (last_c['close'] < last_c['open']) and (last_c['volume'] == lowest_vol):
            return {"side": "BUY", "setup": "Strategy A (Lowest Vol)", "trigger": round(last_c['high'] + 0.05, 2), "sl": round(last_c['low'] - 0.05, 2)}
        if (prev_c['close'] > prev_c['open']) and (last_c['close'] < last_c['open']) and (last_c['high'] <= prev_c['high']) and (last_c['low'] >= prev_c['low']):
            return {"side": "BUY", "setup": "Strategy B (Inside Bar)", "trigger": round(prev_c['high'] + 0.05, 2), "sl": round(last_c['low'] - 0.05, 2)}
    return None

def calculate_order_params(signal):
    trigger = signal['trigger']
    sl = signal['sl']
    risk = abs(trigger - sl)
    if risk <= 0:
        return None
    qty = min(int(CHART_RISK_RPT // risk), int(MAX_EXPOSURE // trigger))
    if qty < 1:
        return None
    gap = round(trigger * SL_GAP_PERCENT, 2)
    limit_p = round(trigger + gap, 2) if signal['side'] == "BUY" else round(trigger - gap, 2)
    t1_2 = round(trigger + (2 * risk), 2) if signal['side'] == "BUY" else round(trigger - (2 * risk), 2)
    return {"qty": qty, "trigger": trigger, "limit": limit_p, "sl": sl, "target_1_2": t1_2}

def calc_charges(entry_p, exit_p, qty, side):
    buy_v = (entry_p if side == "BUY" else exit_p) * qty
    sell_v = (exit_p if side == "BUY" else entry_p) * qty
    turn = buy_v + sell_v
    brok = 10.0
    stt = round(sell_v * 0.00025)
    txn = turn * 0.0000325
    sebi = turn * 0.000001
    stamp = round(buy_v * 0.00003)
    gst = (brok + txn + sebi) * 0.18
    return round(brok + stt + txn + sebi + stamp + gst, 2)

def finalize_trade(trade, exit_p, status, active_trades, completed_trades):
    qty = trade['qty']
    entry = trade['trigger']
    if trade['half_booked']:
        hq = qty // 2
        rq = qty - hq
        g1 = (trade['target_1_2'] - entry) if trade['side'] == "BUY" else (entry - trade['target_1_2'])
        g2 = (exit_p - entry) if trade['side'] == "BUY" else (entry - exit_p)
        gross = round((g1 * hq) + (g2 * rq), 2)
        avg_exit = round((trade['target_1_2'] * hq + exit_p * rq) / qty, 2)
    else:
        g = (exit_p - entry) if trade['side'] == "BUY" else (entry - exit_p)
        gross = round(g * qty, 2)
        avg_exit = round(exit_p, 2)
    charges = calc_charges(entry, avg_exit, qty, trade['side'])
    net = round(gross - charges, 2)
    trade['gross_pnl'] = gross
    trade['charges'] = charges
    trade['net_pnl'] = net
    active_trades.remove(trade)
    completed_trades.append(trade)
    send_telegram(f"<b>TRADE CLOSED: {trade['symbol']}</b>\nStatus: {status}\nGross: Rs.{gross:+.2f} | Charges: -Rs.{charges:.2f}\n<b>NET P&L: Rs.{net:+.2f}</b>")

def monitor_trades(active_trades, completed_trades):
    for trade in list(active_trades):
        try:
            df = get_5min_candles(trade['token'])
            lc = df.iloc[-1]
            hi, lo, cl, ema = lc['high'], lc['low'], lc['close'], lc['ema10']
            if not trade['triggered']:
                if (trade['side'] == "BUY" and hi >= trade['trigger']) or (trade['side'] == "SELL" and lo <= trade['trigger']):
                    trade['triggered'] = True
                    send_telegram(f"<b>ORDER TRIGGERED!</b>\n{trade['symbol']} ({trade['side']}) @ Rs.{trade['trigger']}")
                continue
            if trade['side'] == "BUY":
                if lo <= trade['current_sl']:
                    finalize_trade(trade, trade['current_sl'], "CSL Hit" if trade['half_booked'] else "SL Hit", active_trades, completed_trades)
                elif not trade['half_booked'] and hi >= trade['target_1_2']:
                    trade['half_booked'] = True
                    trade['current_sl'] = trade['trigger']
                    send_telegram(f"<b>1:2 TARGET HIT (50% BOOKED)!</b>\n{trade['symbol']} @ Rs.{trade['target_1_2']}\nRemaining 50% SL at Cost!")
                elif trade['half_booked'] and cl < ema:
                    finalize_trade(trade, cl, "10 EMA Trail Exit", active_trades, completed_trades)
            else:
                if hi >= trade['current_sl']:
                    finalize_trade(trade, trade['current_sl'], "CSL Hit" if trade['half_booked'] else "SL Hit", active_trades, completed_trades)
                elif not trade['half_booked'] and lo <= trade['target_1_2']:
                    trade['half_booked'] = True
                    trade['current_sl'] = trade['trigger']
                    send_telegram(f"<b>1:2 TARGET HIT (50% BOOKED)!</b>\n{trade['symbol']} @ Rs.{trade['target_1_2']}\nRemaining 50% SL at Cost!")
                elif trade['half_booked'] and cl > ema:
                    finalize_trade(trade, cl, "10 EMA Trail Exit", active_trades, completed_trades)
        except Exception as e:
            print("Monitor error:", e)

def run_bot():
    login_mstock()
    trades_today = 0
    traded = set()
    active = []
    completed = []
    while True:
        now = ist_now().time()
        if now >= dtime(15, 15):
            for t in list(active):
                if t['triggered']:
                    finalize_trade(t, get_5min_candles(t['token']).iloc[-1]['close'], "03:15 PM Auto Square-off", active, completed)
                else:
                    active.remove(t)
            tg = round(sum(t['gross_pnl'] for t in completed), 2)
            tc = round(sum(t['charges'] for t in completed), 2)
            tn = round(sum(t['net_pnl'] for t in completed), 2)
            send_telegram(f"<b>DAILY EOD P&L REPORT ({ist_now().strftime('%d-%b-%Y')})</b>\nTotal Trades: {len(completed)}\nGross P&L: Rs.{tg:+.2f}\nCharges: -Rs.{tc:.2f}\n<b>NET P&L: Rs.{tn:+.2f}</b>\nBot Stopped.")
            break
        if active:
            monitor_trades(active, completed)
        if dtime(9, 30) <= now < dtime(14, 30) and trades_today < MAX_TRADES_PER_DAY:
            for s in WATCHLIST:
                sym = s['symbol']
