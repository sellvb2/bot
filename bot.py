import os
import time
import requests
from concurrent.futures import ThreadPoolExecutor

BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
TRADE_CHAT_ID = os.getenv("TRADE_CHAT_ID")

GATE_BASE = "https://api.gateio.ws/api/v4"

CHECK_EVERY_SECONDS = 5
MAX_WORKERS = 10
MAX_ALERTS_PER_CYCLE = 5

MIN_24H_VOLUME_USDT = 500000
MIN_VOLUME_30M_USDT = 30000

SUPPORT_LOOKBACK = 30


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
        status = "⏳ بعيد — لا تدخل الآن"

    return entry, stop, t1, t2, status


# ================= ANALYZE =================
def analyze(symbol):
    if is_bad_symbol(symbol):
        return None

    data = get_klines(symbol)

    if not isinstance(data, list) or len(data) < 120:
        return None

    data = sorted(data, key=lambda x: int(x[0]))

    vol30 = sum(safe_float(x[1]) for x in data[-30:])
    prev30 = sum(safe_float(x[1]) for x in data[-60:-30])

    if vol30 < MIN_VOLUME_30M_USDT or prev30 == 0:
        return None

    p30 = ((vol30 - prev30) / prev30) * 100

    price = safe_float(data[-1][2])
    price_10 = safe_float(data[-10][2])

    if price_10 == 0:
        return None

    change10 = ((price - price_10) / price_10) * 100

    # فلترة Pump & Dump بسيطة
    if change10 < -4:
        return None

    if change10 > 12:
        return None

    # فلترة إشارات ضعيفة
    if abs(change10) < 0.2 and p30 < 80:
        return None

    support = get_support(data)

    return {
        "symbol": symbol,
        "pair": fmt(symbol),
        "price": price,
        "p30": p30,
        "vol30": vol30,
        "price_change_10m": change10,
        "support": support
    }


# ================= MESSAGE =================
def build_msg(a):
    entry, stop, t1, t2, status = trade_plan(a)

    return f"""🚀 <b>إشارة تداول</b>
<b>{a['pair']}</b>

💰 السعر: <b>${a['price']:.6f}</b>
📊 فوليوم 30د: <b>{a['vol30']:,.0f} USDT</b>
🚀 ارتفاع الفوليوم: <b>{a['p30']:.2f}%</b>
🟢 تغير 10د: <b>{a['price_change_10m']:.2f}%</b>

🎯 <b>الخطة</b>
📌 دعم 30د: <b>${entry:.6f}</b>
🟢 Entry: <b>${entry:.6f}</b>
🛑 Stop: <b>${stop:.6f}</b>
🎯 Target 1: <b>${t1:.6f}</b>
🚀 Target 2: <b>${t2:.6f}</b>

{status}
"""


# ================= LOOP =================
symbols = get_symbols()
print("Loaded:", len(symbols))

while True:
    try:
        print("Scanning...")

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
            results = list(ex.map(analyze, symbols))

        results = [r for r in results if r]
        results.sort(key=lambda x: x["p30"], reverse=True)

        sent = 0

        for a in results:
            if sent >= MAX_ALERTS_PER_CYCLE:
                break

            msg = build_msg(a)
            send(msg, a["symbol"], TRADE_CHAT_ID)

            sent += 1
            time.sleep(1)

        print(f"Sent: {sent}")
        time.sleep(CHECK_EVERY_SECONDS)

    except Exception as e:
        print("Error:", e)
        time.sleep(10)