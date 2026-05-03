import os
import time
import requests
from concurrent.futures import ThreadPoolExecutor

BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
TRADE_CHAT_ID = os.getenv("TRADE_CHAT_ID")

GATE_BASE = "https://api.gateio.ws/api/v4"
BINANCE_BASE = "https://api.binance.com"

CHECK_EVERY_SECONDS = 5
MAX_WORKERS = 10
ALERT_COOLDOWN_SECONDS = 30 * 60
MAX_ALERTS_PER_CYCLE = 5

MIN_24H_VOLUME_USDT = 500000
MIN_VOLUME_30M_USDT = 30000

VOLUME_30_ALERT_PERCENT = 50
VOLUME_60_ALERT_PERCENT = 80

PUMP_PRICE_PERCENT = 1
PUMP_VOLUME_PERCENT = 40

MAX_VOLUME_SPIKE_PERCENT = 1000
MAX_PRICE_10M_PERCENT = 12
MAX_PRICE_30M_PERCENT = 25
MAX_DUMP_10M_PERCENT = -4

BINANCE_CONFIRM_SPIKE = 40
BINANCE_CONFIRM_PRICE = -1

SUPPORT_LOOKBACK = 30

last_alerts = {}
binance_symbols_cache = set()


# ================= TELEGRAM =================
def send(msg, symbol=None, chat_id=None):
    if not BOT_TOKEN:
        return

    target = chat_id if chat_id else CHAT_ID
    if not target:
        return

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    data = {
        "chat_id": str(target),
        "text": msg,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }

    if symbol:
        data["reply_markup"] = {
            "inline_keyboard": [[
                {"text": "📈 عرض الشارت", "url": f"https://www.gate.io/trade/{symbol}"}
            ]]
        }

    requests.post(url, json=data)


# ================= UTILS =================
def is_bad_symbol(symbol):
    bad = ["3S", "3L", "5S", "5L", "BEAR", "BULL"]
    return any(x in symbol for x in bad)


def fmt(symbol):
    return symbol.replace("_", "/")


def safe_float(x):
    try:
        return float(x)
    except:
        return 0


# ================= BINANCE =================
def load_binance_symbols():
    global binance_symbols_cache

    if binance_symbols_cache:
        return binance_symbols_cache

    url = f"{BINANCE_BASE}/api/v3/exchangeInfo"
    data = requests.get(url).json()

    for s in data.get("symbols", []):
        if s["quoteAsset"] == "USDT" and s["status"] == "TRADING":
            binance_symbols_cache.add(s["symbol"])

    return binance_symbols_cache


def get_binance_klines(symbol):
    b = symbol.replace("_USDT", "") + "USDT"

    if b not in load_binance_symbols():
        return None

    url = f"{BINANCE_BASE}/api/v3/klines"
    params = {"symbol": b, "interval": "1m", "limit": 120}

    try:
        r = requests.get(url, params=params, timeout=10)
        if r.status_code != 200:
            return None
        return r.json()
    except:
        return None


def analyze_binance(symbol):
    data = get_binance_klines(symbol)

    if not data:
        return {"available": False, "confirmed": False}

    vol30 = sum(float(x[7]) for x in data[-30:])
    prev30 = sum(float(x[7]) for x in data[-60:-30])

    if prev30 == 0:
        return {"available": True, "confirmed": False}

    p30 = ((vol30 - prev30) / prev30) * 100

    price_now = float(data[-1][4])
    price_10 = float(data[-10][4])
    change = ((price_now - price_10) / price_10) * 100

    confirmed = p30 >= BINANCE_CONFIRM_SPIKE and change >= BINANCE_CONFIRM_PRICE

    return {
        "available": True,
        "confirmed": confirmed,
        "p30": p30,
        "price_change_10m": change
    }


# ================= GATE =================
def get_symbols():
    url = f"{GATE_BASE}/spot/tickers"
    data = requests.get(url).json()

    res = []
    for i in data:
        pair = i["currency_pair"]
        vol = safe_float(i["quote_volume"])

        if pair.endswith("_USDT") and vol > MIN_24H_VOLUME_USDT and not is_bad_symbol(pair):
            res.append(pair)

    return res


def get_klines(symbol):
    url = f"{GATE_BASE}/spot/candlesticks"
    params = {"currency_pair": symbol, "interval": "1m", "limit": 120}
    return requests.get(url, params=params).json()


# ================= SUPPORT =================
def get_support(data):
    lows = [safe_float(x[4]) for x in data[-SUPPORT_LOOKBACK:]]
    return min(lows) if lows else None


# ================= TRADE PLAN =================
def trade_plan(a):
    entry = a["support"]
    price = a["price"]

    if not entry:
        entry = price

    stop = entry * 0.985
    t1 = entry * 1.02
    t2 = entry * 1.04

    dist = ((price - entry) / entry) * 100

    if dist < 1:
        status = "✅ قريب من الدعم"
    elif dist < 2:
        status = "🟡 مقبول"
    else:
        status = "⏳ بعيد لا تدخل"

    return entry, stop, t1, t2, status


# ================= BINANCE TEXT (🔥 تم التعديل هنا) =================
def binance_line(a):
    if not a["binance_available"]:
        return ""

    if a["binance_confirmed"]:
        return f"""✅ Binance Confirmed:
• Spike: <b>{a['binance_p30']:.2f}%</b>"""

    return ""


# ================= ANALYZE =================
def analyze(symbol):
    data = get_klines(symbol)

    if len(data) < 120:
        return None

    data = sorted(data, key=lambda x: int(x[0]))

    vol30 = sum(safe_float(x[1]) for x in data[-30:])
    prev30 = sum(safe_float(x[1]) for x in data[-60:-30])

    if vol30 < MIN_VOLUME_30M_USDT or prev30 == 0:
        return None

    p30 = ((vol30 - prev30) / prev30) * 100

    price = safe_float(data[-1][2])
    price_10 = safe_float(data[-10][2])

    change10 = ((price - price_10) / price_10) * 100

    if change10 < MAX_DUMP_10M_PERCENT:
        return None

    support = get_support(data)

    b = analyze_binance(symbol)

    return {
        "symbol": symbol,
        "pair": fmt(symbol),
        "price": price,
        "p30": p30,
        "vol30": vol30,
        "price_change_10m": change10,
        "support": support,
        "binance_available": b["available"],
        "binance_confirmed": b["confirmed"],
        "binance_p30": b.get("p30", 0)
    }


# ================= MESSAGE =================
def build_msg(a):
    entry, stop, t1, t2, status = trade_plan(a)

    return f"""🚀 <b>إشارة تداول</b>
<b>{a['pair']}</b>

💰 السعر: <b>${a['price']:.6f}</b>
📊 فوليوم: <b>{a['vol30']:,.0f}</b>
🚀 ارتفاع: <b>{a['p30']:.2f}%</b>

{binance_line(a)}

🎯 <b>الخطة</b>
Entry: <b>${entry:.6f}</b>
Stop: <b>${stop:.6f}</b>
T1: <b>${t1:.6f}</b>
T2: <b>${t2:.6f}</b>

{status}
"""


# ================= LOOP =================
symbols = get_symbols()
print("Loaded:", len(symbols))

while True:
    try:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
            results = list(ex.map(analyze, symbols))

        results = [r for r in results if r]
        results.sort(key=lambda x: x["p30"], reverse=True)

        for a in results[:MAX_ALERTS_PER_CYCLE]:
            msg = build_msg(a)
            send(msg, a["symbol"], TRADE_CHAT_ID)
            time.sleep(1)

        time.sleep(CHECK_EVERY_SECONDS)

    except Exception as e:
        print("Error:", e)
        time.sleep(10)