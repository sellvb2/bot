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
MAX_ENTRY_DISTANCE_PERCENT = 2.0

last_alerts = {}
binance_symbols_cache = set()
binance_symbols_loaded_at = 0


def send(msg, symbol=None, chat_id=None):
    if not BOT_TOKEN:
        print("Missing BOT_TOKEN")
        return

    target_chat = chat_id if chat_id else CHAT_ID

    if not target_chat:
        print("Missing CHAT_ID")
        return

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    data = {
        "chat_id": str(target_chat),
        "text": msg,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }

    if symbol:
        chart_url = f"https://www.gate.io/trade/{symbol}"
        data["reply_markup"] = {
            "inline_keyboard": [[{"text": "📈 عرض الشارت", "url": chart_url}]]
        }

    try:
        r = requests.post(url, json=data, timeout=15)
        print("Telegram:", r.status_code, r.text)
    except Exception as e:
        print("Telegram error:", e)


def is_bad_symbol(symbol):
    bad = ["3S", "3L", "5S", "5L", "BEAR", "BULL", "DOWN", "UP"]
    return any(x in symbol for x in bad)


def fmt(symbol):
    return symbol.replace("_", "/")


def gate_to_binance_symbol(symbol):
    base = symbol.replace("_USDT", "")
    return base + "USDT"


def direction_icon(value):
    return "🟢" if value >= 0 else "🔴"


def safe_float(v, default=0):
    try:
        return float(v)
    except:
        return default


def load_binance_symbols(force=False):
    global binance_symbols_cache, binance_symbols_loaded_at

    now = time.time()

    if binance_symbols_cache and not force and now - binance_symbols_loaded_at < 60 * 60:
        return binance_symbols_cache

    try:
        url = f"{BINANCE_BASE}/api/v3/exchangeInfo"
        data = requests.get(url, timeout=20).json()

        symbols = set()

        for item in data.get("symbols", []):
            if (
                item.get("status") == "TRADING"
                and item.get("quoteAsset") == "USDT"
                and item.get("isSpotTradingAllowed", True)
            ):
                symbols.add(item.get("symbol"))

        binance_symbols_cache = symbols
        binance_symbols_loaded_at = now

        print(f"Loaded Binance symbols: {len(symbols)}")
        return symbols

    except Exception as e:
        print("Binance symbols load error:", e)
        return binance_symbols_cache


def strength_label(a):
    if a["binance_confirmed"] and a["p30"] >= 120:
        return "💎 فرصة ذهبية"

    if a["binance_confirmed"]:
        return "🔥 قوي مؤكد من Binance"

    if a["p30"] >= 100:
        return "🔥 قوي"

    if a["p30"] >= 60:
        return "🟡 متوسط"

    return "⚪ ضعيف"


def get_usdt_symbols():
    url = f"{GATE_BASE}/spot/tickers"
    data = requests.get(url, timeout=20).json()

    symbols = []

    for item in data:
        pair = item.get("currency_pair", "")
        vol = safe_float(item.get("quote_volume", 0))

        if pair.endswith("_USDT") and not is_bad_symbol(pair) and vol >= MIN_24H_VOLUME_USDT:
            symbols.append(pair)

    return symbols


def get_gate_klines(symbol):
    url = f"{GATE_BASE}/spot/candlesticks"
    params = {
        "currency_pair": symbol,
        "interval": "1m",
        "limit": 120
    }
    return requests.get(url, params=params, timeout=15).json()


def get_binance_klines(symbol):
    b_symbol = gate_to_binance_symbol(symbol)

    available_symbols = load_binance_symbols()

    if available_symbols and b_symbol not in available_symbols:
        return {
            "status": "not_listed",
            "data": None
        }

    url = f"{BINANCE_BASE}/api/v3/klines"
    params = {
        "symbol": b_symbol,
        "interval": "1m",
        "limit": 120
    }

    try:
        r = requests.get(url, params=params, timeout=10)

        if r.status_code != 200:
            print(f"Binance API error {b_symbol}: {r.status_code} {r.text}")
            return {
                "status": "api_error",
                "data": None
            }

        return {
            "status": "ok",
            "data": r.json()
        }

    except Exception as e:
        print(f"Binance request error {b_symbol}: {e}")
        return {
            "status": "api_error",
            "data": None
        }


def can_alert(symbol, alert_type):
    key = f"{symbol}_{alert_type}"
    now = time.time()

    if key not in last_alerts:
        last_alerts[key] = now
        return True

    if now - last_alerts[key] >= ALERT_COOLDOWN_SECONDS:
        last_alerts[key] = now
        return True

    return False


def analyze_binance(symbol):
    result = get_binance_klines(symbol)
    status = result["status"]
    data = result["data"]

    if status == "not_listed":
        return {
            "available": False,
            "api_error": False,
            "confirmed": False,
            "p30": None,
            "price_change_10m": None
        }

    if status == "api_error":
        return {
            "available": True,
            "api_error": True,
            "confirmed": False,
            "p30": None,
            "price_change_10m": None
        }

    if not isinstance(data, list) or len(data) < 120:
        return {
            "available": True,
            "api_error": True,
            "confirmed": False,
            "p30": None,
            "price_change_10m": None
        }

    vol30 = sum(safe_float(x[7]) for x in data[-30:])
    prev30 = sum(safe_float(x[7]) for x in data[-60:-30])

    if vol30 <= 0 or prev30 <= 0:
        return {
            "available": True,
            "api_error": False,
            "confirmed": False,
            "p30": 0,
            "price_change_10m": 0
        }

    p30 = ((vol30 - prev30) / prev30) * 100

    price_now = safe_float(data[-1][4])
    price_10 = safe_float(data[-10][4])

    price_change_10m = ((price_now - price_10) / price_10) * 100 if price_10 > 0 else 0

    confirmed = (
        p30 >= BINANCE_CONFIRM_SPIKE
        and price_change_10m >= BINANCE_CONFIRM_PRICE
    )

    return {
        "available": True,
        "api_error": False,
        "confirmed": confirmed,
        "p30": p30,
        "price_change_10m": price_change_10m
    }


def calculate_support_30m(data):
    candles = data[-SUPPORT_LOOKBACK:]

    lows = []

    for x in candles:
        try:
            low = safe_float(x[4])
            if low > 0:
                lows.append(low)
        except:
            continue

    if not lows:
        return None

    return min(lows)


def trade_plan(a):
    current_price = a["price"]
    support = a["support_30m"]

    if not support or support <= 0:
        entry = current_price
    else:
        entry = support

    stop_loss = entry * 0.985
    target1 = entry * 1.02
    target2 = entry * 1.04

    risk = entry - stop_loss
    reward = target1 - entry
    rr = reward / risk if risk > 0 else 0

    distance = ((current_price - entry) / entry) * 100 if entry > 0 else 0

    if distance <= 0.5:
        entry_status = "✅ السعر قريب من الدعم"
    elif distance <= MAX_ENTRY_DISTANCE_PERCENT:
        entry_status = "🟡 مقبول لكن الأفضل انتظار نزول بسيط"
    else:
        entry_status = "⏳ السعر بعيد عن الدعم — لا تدخل ماركت"

    return {
        "entry": entry,
        "support": support,
        "stop_loss": stop_loss,
        "target1": target1,
        "target2": target2,
        "rr": rr,
        "distance": distance,
        "entry_status": entry_status
    }


def analyze(symbol):
    if is_bad_symbol(symbol):
        return None

    data = get_gate_klines(symbol)

    if not isinstance(data, list) or len(data) < 120:
        return None

    data = sorted(data, key=lambda x: int(x[0]))

    vol30 = sum(safe_float(x[1]) for x in data[-30:])
    prev30 = sum(safe_float(x[1]) for x in data[-60:-30])

    vol60 = sum(safe_float(x[1]) for x in data[-60:])
    prev60 = sum(safe_float(x[1]) for x in data[-120:-60])

    if vol30 <= 0 or prev30 <= 0 or vol60 <= 0 or prev60 <= 0:
        return None

    if vol30 < MIN_VOLUME_30M_USDT:
        return None

    p30 = ((vol30 - prev30) / prev30) * 100
    p60 = ((vol60 - prev60) / prev60) * 100

    if p30 > MAX_VOLUME_SPIKE_PERCENT or p60 > MAX_VOLUME_SPIKE_PERCENT:
        return None

    price = safe_float(data[-1][2])
    price_10 = safe_float(data[-10][2])
    price_30 = safe_float(data[-30][2])

    if price <= 0 or price_10 <= 0 or price_30 <= 0:
        return None

    price_change_10m = ((price - price_10) / price_10) * 100
    price_change_30m = ((price - price_30) / price_30) * 100

    if price_change_10m <= MAX_DUMP_10M_PERCENT:
        return None

    if price_change_10m >= MAX_PRICE_10M_PERCENT:
        return None

    if price_change_30m >= MAX_PRICE_30M_PERCENT:
        return None

    if p30 >= 300 and price_change_10m < -0.5:
        return None

    if abs(price_change_10m) < 0.2 and p30 < 80:
        return None

    support_30m = calculate_support_30m(data)

    binance = analyze_binance(symbol)

    volume_score = p30 * 0.5
    price_score = price_change_10m * 25
    liquidity_score = min(vol30 / 10000, 50)
    binance_bonus = 35 if binance["confirmed"] else 0

    early_bonus = 25 if (
        p30 >= 90
        and -0.2 <= price_change_10m <= 1
        and price_change_30m >= -0.5
        and vol30 >= 50000
    ) else 0

    score = volume_score + price_score + liquidity_score + early_bonus + binance_bonus

    return {
        "symbol": symbol,
        "pair": fmt(symbol),
        "vol30": vol30,
        "vol60": vol60,
        "p30": p30,
        "p60": p60,
        "price": price,
        "price_change_10m": price_change_10m,
        "price_change_30m": price_change_30m,
        "vol_diff30": vol30 - prev30,
        "vol_diff60": vol60 - prev60,
        "score": score,
        "support_30m": support_30m,
        "binance_available": binance["available"],
        "binance_api_error": binance["api_error"],
        "binance_confirmed": binance["confirmed"],
        "binance_p30": binance["p30"],
        "binance_price_change_10m": binance["price_change_10m"]
    }


def binance_line(a):
    if a["binance_api_error"]:
        return "⚠️ Binance: <b>موجودة غالبًا لكن فشل الفحص مؤقتًا</b>"

    if not a["binance_available"]:
        return "🟠 Binance: <b>العملة غير مدرجة على Binance Spot — تم إرسال الإشارة عادي</b>"

    if a["binance_confirmed"]:
        return f"""✅ Binance Confirmed:
• Spike: <b>{a['binance_p30']:.2f}%</b>
• 10د: <b>{a['binance_price_change_10m']:.2f}%</b>"""

    return f"""⚠️ Binance موجودة لكن غير مؤكدة:
• Spike: <b>{a['binance_p30']:.2f}%</b>
• 10د: <b>{a['binance_price_change_10m']:.2f}%</b>"""


def trade_plan_text(a, full=True):
    plan = trade_plan(a)

    if full:
        return f"""🎯 <b>خطة الصفقة المحتملة - دعم 30د</b>
📌 دعم 30د: <b>${plan['support']:.6f}</b>
🟢 Entry: <b>${plan['entry']:.6f}</b>
📍 بُعد السعر عن الدخول: <b>{plan['distance']:.2f}%</b>
🛑 Stop Loss: <b>${plan['stop_loss']:.6f}</b>
🎯 Target 1: <b>${plan['target1']:.6f}</b>
🚀 Target 2: <b>${plan['target2']:.6f}</b>
⚖️ R/R: <b>{plan['rr']:.2f}</b>
{plan['entry_status']}"""

    return f"""👀 <b>منطقة مراقبة</b>
📌 دعم 30د: <b>${plan['support']:.6f}</b>
🟢 دخول أفضل قرب: <b>${plan['entry']:.6f}</b>
📍 بُعد السعر: <b>{plan['distance']:.2f}%</b>
{plan['entry_status']}"""


def msg30(a):
    icon = direction_icon(a["price_change_30m"])
    strength = strength_label(a)

    return f"""📊 <b>مراقبة الفوليوم [30 دقيقة]</b>
<b>{a['pair']}</b> على Gate.io

💰 السعر: <b>${a['price']:.6f}</b>
{icon} التغير 30د: <b>{a['price_change_30m']:.2f}%</b>

📊 الفوليوم 30د: <b>{a['vol30']:,.0f} USDT</b>
🚀 ارتفاع الفوليوم: <b>{a['p30']:.2f}%</b>
⬆️ الزيادة: <b>{a['vol_diff30']:,.0f} USDT</b>

{binance_line(a)}

⭐ قوة الإشارة: <b>{strength}</b>

{trade_plan_text(a, full=False)}

⚠️ هذه مراقبة وليست صفقة مؤكدة."""


def msg60(a):
    icon = direction_icon(a["price_change_30m"])
    strength = strength_label(a)

    return f"""📊 <b>مراقبة الفوليوم [60 دقيقة]</b>
<b>{a['pair']}</b> على Gate.io

💰 السعر: <b>${a['price']:.6f}</b>
{icon} التغير 30د: <b>{a['price_change_30m']:.2f}%</b>

📊 الفوليوم 60د: <b>{a['vol60']:,.0f} USDT</b>
🚀 ارتفاع الفوليوم: <b>{a['p60']:.2f}%</b>
⬆️ الزيادة: <b>{a['vol_diff60']:,.0f} USDT</b>

{binance_line(a)}

⭐ قوة الإشارة: <b>{strength}</b>

{trade_plan_text(a, full=False)}

⚠️ هذه مراقبة وليست صفقة مؤكدة."""


def pump(a):
    strength = strength_label(a)

    return f"""🔥🚀 <b>تنبيه ضخ قوي</b>
<b>{a['pair']}</b> على Gate.io

💰 السعر الحالي: <b>${a['price']:.6f}</b>

🟢 10د: <b>{a['price_change_10m']:.2f}%</b>
📈 30د: <b>{a['price_change_30m']:.2f}%</b>

📊 الفوليوم 30د: <b>{a['vol30']:,.0f} USDT</b>
⚡ ارتفاع الفوليوم: <b>{a['p30']:.2f}%</b>
⬆️ الزيادة: <b>{a['vol_diff30']:,.0f} USDT</b>

{binance_line(a)}

⭐ قوة الإشارة: <b>{strength}</b>

{trade_plan_text(a, full=True)}

⚠️ ليست توصية شراء مباشرة. لا تدخل ماركت إذا السعر بعيد عن الدعم."""


def early_pump(a):
    strength = strength_label(a)

    return f"""👀🚀 <b>اكتشاف ضخ مبكر</b>
<b>{a['pair']}</b> على Gate.io

💰 السعر الحالي: <b>${a['price']:.6f}</b>

🟢 10د: <b>{a['price_change_10m']:.2f}%</b>
📈 30د: <b>{a['price_change_30m']:.2f}%</b>

📊 الفوليوم 30د: <b>{a['vol30']:,.0f} USDT</b>
⚡ ارتفاع الفوليوم: <b>{a['p30']:.2f}%</b>
⬆️ الزيادة: <b>{a['vol_diff30']:,.0f} USDT</b>

{binance_line(a)}

⭐ قوة الإشارة: <b>{strength}</b>

{trade_plan_text(a, full=True)}

⚠️ ليست توصية شراء مباشرة. الأفضل انتظار رجوع السعر لمنطقة الدخول."""


def get_alert_type(a):
    if (
        a["price_change_10m"] >= PUMP_PRICE_PERCENT
        and a["p30"] >= PUMP_VOLUME_PERCENT
        and a["vol_diff30"] > 0
    ):
        return "pump"

    if (
        a["p30"] >= 90
        and -0.2 <= a["price_change_10m"] <= 1
        and a["price_change_30m"] >= -0.5
        and a["vol30"] >= 50000
        and a["vol_diff30"] > 0
    ):
        return "early"

    if a["p30"] >= VOLUME_30_ALERT_PERCENT and a["vol_diff30"] > 0:
        return "v30"

    if a["p60"] >= VOLUME_60_ALERT_PERCENT and a["vol_diff60"] > 0:
        return "v60"

    return None


def process_symbol(symbol):
    try:
        a = analyze(symbol)
        if not a:
            return None

        alert_type = get_alert_type(a)
        if not alert_type:
            return None

        return (a["score"], alert_type, a)

    except Exception as e:
        print(f"Error with {symbol}: {e}")
        return None


load_binance_symbols(force=True)

symbols = get_usdt_symbols()
print(f"Loaded Gate symbols: {len(symbols)}")

while True:
    try:
        print("Scanning...")

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            results = list(executor.map(process_symbol, symbols))

        candidates = [r for r in results if r]
        candidates.sort(key=lambda x: x[0], reverse=True)

        print(f"Candidates: {len(candidates)}")

        sent = 0

        for score, alert_type, a in candidates:
            if sent >= MAX_ALERTS_PER_CYCLE:
                break

            s = a["symbol"]

            if not can_alert(s, alert_type):
                continue

            print(
                f"Sending {s} | Type: {alert_type} | Score: {score:.2f} | "
                f"Gate 30m: {a['p30']:.2f}% | "
                f"Binance available: {a['binance_available']} | "
                f"Binance confirmed: {a['binance_confirmed']}"
            )

            if alert_type == "pump":
                send(pump(a), s, TRADE_CHAT_ID)

            elif alert_type == "early":
                send(early_pump(a), s, TRADE_CHAT_ID)

            elif alert_type == "v30":
                send(msg30(a), s, CHAT_ID)

            elif alert_type == "v60":
                send(msg60(a), s, CHAT_ID)

            sent += 1
            time.sleep(1)

        print(f"Cycle done | Sent: {sent}\n")
        time.sleep(CHECK_EVERY_SECONDS)

    except Exception as e:
        print("Main Error:", e)
        time.sleep(10)