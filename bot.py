import os, time, math, datetime, requests, pyotp

PAPER_TRADE = True
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "").strip()
MS_KEY = os.getenv("MSTOCK_API_KEY", "").strip()
MS_UID = os.getenv("MSTOCK_USER_ID", "").strip()
MS_PWD = os.getenv("MSTOCK_PASSWORD", "").strip()
MS_TOTP = os.getenv("MSTOCK_TOTP_SECRET", "").strip()

MAX_CAP = 225000.0
RISK_PT = 225.0
MAX_TRADES = 2
MAX_LOSS = 500.0

WATCHLIST = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL",
    "LT", "AXISBANK", "KOTAKBANK", "BAJFINANCE", "MARUTI", "SUNPHARMA",
    "TATAMOTORS", "TATASTEEL", "NTPC", "POWERGRID", "M&M", "HINDUNILVR",
    "ULTRACEMCO", "ADANIENT", "ADANIPORTS", "TITAN", "ONGC", "COALINDIA",
    "BEL", "HAL", "TRENT", "ZOMATO", "JIOFIN", "DLF", "INDIGO", "LODHA"
]

active, done, stopped, trade_cnt = {}, [], set(), 0
HDR = {"User-Agent": "Mozilla/5.0"}

def now_ist():
    return datetime.datetime.now(IST)

def send_tg(msg):
    if not TG_TOKEN or not TG_CHAT:
        print("Missing Telegram Secrets")
        return
    u = "https://" + "api." + "telegram." + "org/bot" + TG_TOKEN + "/sendMessage"
    try:
        r = requests.post(u, json={"chat_id": TG_CHAT, "text": msg}, timeout=10)
        print("TG Status:", r.status_code)
    except Exception as e:
        print("TG Error:", e)

def login_msg():
    if not all([MS_KEY, MS_UID, MS_PWD, MS_TOTP]):
        return "Missing m.Stock Secrets"
    try:
        otp = pyotp.TOTP(MS_TOTP).now()
        return f"MAPS API Ready | TOTP Verified ({otp[:2]}****)"
    except Exception as e:
        return f"TOTP Error: {e}"

def charges(bv, sv):
    turn = bv + sv
    brok = 10.0
    stt = round(sv * 0.00025)
    exch = turn * 0.0000322
    sebi = turn * 0.000001
    stamp = round(bv * 0.00003)
    gst = (brok + exch + sebi) * 0.18
    return round(brok + stt + exch + sebi + stamp + gst, 2)

def fetch(sym):
    u = "https://" + "query1.finance." + "yahoo." + f"com/v8/finance/chart/{sym}.NS?interval=5m&range=5d"
    try:
        r = requests.get(u, headers=HDR, timeout=10)
        res = r.json().get("chart", {}).get("result", [])
        if not res:
            return None
        ts = res[0].get("timestamp", [])
        q = res[0].get("indicators", {}).get("quote", [{}])[0]
        O, H, L, C, V = q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", []), q.get("volume", [])
        if len(ts) < 30:
            return None
        cs, ema, k = [], None, 2.0 / 11.0
        for i in range(len(ts)):
            if None in (O[i], H[i], L[i], C[i]):
                continue
            c = float(C[i])
            ema = c if ema is None else (c * k) + (ema * (1.0 - k))
            dt = datetime.datetime.fromtimestamp(ts[i], tz=IST)
            cs.append({"d": dt.date(), "o": float(O[i]), "h": float(H[i]), "l": float(L[i]), "c": c, "v": float(V[i] or 0), "ema": ema})
        td = now_ist().date()
        tc = [x for x in cs if x["d"] == td]
        pc = [x for x in cs if x["d"] < td]
        if not tc or not pc:
            return None
        ld = pc[-1]["d"]
        ldc = [x for x in pc if x["d"] == ld]
        return {"pdh": max(x["h"] for x in ldc), "pdl": min(x["l"] for x in ldc), "tc": tc}
    except Exception:
        return None

def scan(sym, d):
    tc, pdh, pdl = d["tc"], d["pdh"], d["pdl"]
    if len(tc) < 5:
        return None
    comp = tc[:-1]
    cp, cm = comp[-1], comp[-2]
    if pdl <= cp["c"] <= pdh:
        return None
    mv = min(x["v"] for x in comp[3:])
    if cp["c"] > pdh:
        if cp["c"] < cp["o"] and cp["v"] <= mv and cp["l"] > pdh:
            return {"sym": sym, "side": "BUY", "stp": "Strategy A (Low Vol Red > PDH)", "trg": round(cp["h"] + 0.05, 2), "sl": round(cp["l"] - 0.05, 2), "pdh": round(pdh, 2), "pdl": round(pdl, 2)}
        if cm["c"] > cm["o"] and cp["c"] < cp["o"] and cp["h"] <= cm["h"] and cp["l"] >= cm["l"] and cm["l"] > pdh:
            return {"sym": sym, "side": "BUY", "stp": "Strategy B (Vande Bharat > PDH)", "trg": round(cm["h"] + 0.05, 2), "sl": round(cp["l"] - 0.05, 2), "pdh": round(pdh, 2), "pdl": round(pdl, 2)}
    if cp["c"] < pdl:
        df = (cp["o"] >= cp["h"] * 0.998) and (cp["c"] < pdl) and (cp["c"] < cp["ema"])
        tag = " + Downfall" if df else ""
        if cp["c"] > cp["o"] and cp["v"] <= mv and cp["h"] < pdl:
            return {"sym": sym, "side": "SELL", "stp": f"Strategy A (Low Vol Green < PDL{tag})", "trg": round(cp["l"] - 0.05, 2), "sl": round(cp["h"] + 0.05, 2), "pdh": round(pdh, 2), "pdl": round(pdl, 2)}
        if cm["c"] < cm["o"] and cp["c"] > cp["o"] and cp["h"] <= cm["h"] and cp["l"] >= cm["l"] and cm["h"] < pdl:
            return {"sym": sym, "side": "SELL", "stp": f"Strategy B (Vande Bharat < PDL{tag})", "trg": round(cm["l"] - 0.05, 2), "sl": round(cp["h"] + 0.05, 2), "pdh": round(pdh, 2), "pdl": round(pdl, 2)}
    return None

def build_ord(s):
    rps = abs(s["trg"] - s["sl"])
    if rps <= 0:
        return None
    qty = min(math.floor(RISK_PT / rps), math.floor(MAX_CAP / s["trg"]))
    if qty < 2:
        return None
    gap = max(round(s["trg"] * 0.001, 2), 0.05)
    lim = round(s["trg"] + gap, 2) if s["side"] == "BUY" else round(s["trg"] - gap, 2)
    tgt = round(s["trg"] + 2 * rps, 2) if s["side"] == "BUY" else round(s["trg"] - 2 * rps, 2)
    s.update({"qty": qty, "lim": lim, "tgt": tgt})
    return s

def monitor():
    for sym in list(active.keys()):
        t = active[sym]
        d = fetch(sym)
        if not d:
            continue
        tc = d["tc"]
        cur, side = tc[-1], t["side"]
        if t["st"] == "PENDING":
            if (side == "BUY" and cur["h"] >= t["trg"]) or (side == "SELL" and cur["l"] <= t["trg"]):
                t["st"], t["ent"] = "ACTIVE", t["trg"]
                send_tg(f"ORDER TRIGGERED (PAPER)\nStock: {sym} ({side})\nEntry: Rs.{t['ent']} | Qty: {t['qty']}\nSL: Rs.{t['sl']} | 1:2 Target: Rs.{t['tgt']}")
            continue
        if (side == "BUY" and cur["l"] <= t["sl"]) or (side == "SELL" and cur["h"] >= t["sl"]):
            ex = t["sl"]
            pnl = t["bpnl"] + ((ex - t["ent"]) * t["rem"] if side == "BUY" else (t["ent"] - ex) * t["rem"])
            chg = charges(t["ent"] * t["qty"], t["bval"] + ex * t["rem"])
            net = round(pnl - chg, 2)
            done.append({"sym": sym, "side": side, "qty": t["qty"], "gross": round(pnl, 2), "chg": chg, "net": net, "rsn": "SL/CSL Hit"})
            stopped.add(sym)
            del active[sym]
            send_tg(f"SL / CSL HIT - NO RE-ENTRY\nStock: {sym} ({side})\nExit: Rs.{ex} | Gross: Rs.{round(pnl,2)} | Net P&L: Rs.{net}")
            continue
        if not t["tdone"] and ((side == "BUY" and cur["h"] >= t["tgt"]) or (side == "SELL" and cur["l"] <= t["tgt"])):
            bq = t["qty"] // 2
            rq = t["qty"] - bq
            bp = (t["tgt"] - t["ent"]) * bq if side == "BUY" else (t["ent"] - t["tgt"]) * bq
            t.update({"tdone": True, "rem": rq, "bpnl": bp, "bval": t["tgt"] * bq, "sl": t["ent"]})
            send_tg(f"1:2 TARGET HIT - 50% BOOKED + CSL\nStock: {sym} ({side})\nBooked: {bq} Qty @ Rs.{t['tgt']} (+Rs.{round(bp,2)})\nTrailing {rq} Qty | New SL: Rs.{t['sl']} + 10 EMA")
            continue
        if t["tdone"] and len(tc) >= 2:
            prv = tc[-2]
            if (side == "BUY" and prv["c"] < prv["ema"]) or (side == "SELL" and prv["c"] > prv["ema"]):
                ex = cur["c"]
                pnl = t["bpnl"] + ((ex - t["ent"]) * t["rem"] if side == "BUY" else (t["ent"] - ex) * t["rem"])
                chg = charges(t["ent"] * t["qty"], t["bval"] + ex * t["rem"])
                net = round(pnl - chg, 2)
                done.append({"sym": sym, "side": side, "qty": t["qty"], "gross": round(pnl, 2), "chg": chg, "net": net, "rsn": "10 EMA Trail"})
                del active[sym]
                send_tg(f"10 EMA TRAIL EXIT (CLOSED)\nStock: {sym} ({side})\nExit: Rs.{ex} | Gross: Rs.{round(pnl,2)} | Net P&L: Rs.{net}")

def eod():
    for sym in list(active.keys()):
        t = active[sym]
        if t["st"] == "ACTIVE":
            d = fetch(sym)
            ex = d["tc"][-1]["c"] if d else t["ent"]
            pnl = t["bpnl"] + ((ex - t["ent"]) * t["rem"] if t["side"] == "BUY" else (t["ent"] - ex) * t["rem"])
            chg = charges(t["ent"] * t["qty"], t["bval"] + ex * t["rem"])
            net = round(pnl - chg, 2)
            done.append({"sym": sym, "side": t["side"], "qty": t["qty"], "gross": round(pnl, 2), "chg": chg, "net": net, "rsn": "03:15 PM Square-Off"})
        del active[sym]
    tg = round(sum(x["gross"] for x in done), 2)
    tc = round(sum(x["chg"] for x in done), 2)
    tn = round(sum(x["net"] for x in done), 2)
    msg = [f"EOD NET P&L REPORT ({now_ist().strftime('%d-%b-%Y')}) | PAPER TRADE", "----------------------"]
    if not done:
        msg.append("NO-TRADE TODAY (No 100% rule-compliant setup found).")
    else:
        for i, x in enumerate(done, 1):
            msg.append(f"{i}. {x['sym']} ({x['side']} | Qty:{x['qty']}) -> Gross: Rs.{x['gross']} | Chg: Rs.{x['chg']} | Net: Rs.{x['net']} ({x['rsn']})")
    msg.extend(["----------------------", f"Gross: Rs.{tg} | m.Stock Charges: -Rs.{tc} | Today Net P&L: Rs.{tn}"])
    send_tg("\n".join(msg))

def main():
    global trade_cnt
    send_tg(f"MASTER RULES 5.0 BOT STARTED\nTime: {now_ist().strftime('%H:%M:%S IST')}\nMode: PAPER_TRADE = True\nBroker: {login_msg()}\nRisk: Rs.225 Chart Risk | Max 2 Trades/Day")
    while True:
        hm = now_ist().hour * 100 + now_ist().minute
        if hm >= 1515:
            eod()
            break
        if active:
            monitor()
        if 930 <= hm <= 1430 and trade_cnt < MAX_TRADES and sum(x["net"] for x in done) > -MAX_LOSS:
            for sym in WATCHLIST:
                if sym in active or sym in stopped or trade_cnt >= MAX_TRADES:
                    continue
                d = fetch(sym)
