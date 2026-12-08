import os
import json
import threading
from datetime import datetime, timezone
import urllib.request
import urllib.parse
import urllib.error
import hmac
from flask import Flask, request, abort

TOKEN = os.getenv("BOT_TOKEN")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")
PAPER_CRON_SECRET = os.getenv("PAPER_CRON_SECRET")
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL")
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_SECRET_KEY")

if not TOKEN:
    raise RuntimeError("BOT_TOKEN is missing")
if not WEBHOOK_SECRET:
    raise RuntimeError("WEBHOOK_SECRET is missing")
if not SUPABASE_URL or not SUPABASE_KEY:
    raise RuntimeError("Supabase credentials are missing")

API = f"https://api.telegram.org/bot{TOKEN}/"
app = Flask(__name__)

# Paper-trading settings
TRADE_AMOUNT_USD = 100.0
STOP_LOSS_PERCENT = 0.02
TAKE_PROFIT_PERCENT = 0.04
SYMBOL = "BTC/USD"

# Prevent overlapping paper actions inside this Python process.
PAPER_LOCK = threading.RLock()


def supabase_request(table, method="GET", query="", payload=None, prefer=None):
    url = SUPABASE_URL.rstrip("/") + "/rest/v1/" + table
    if query:
        url += "?" + query

    body = None
    if payload is not None:
        body = json.dumps(payload).encode()

    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": "Bearer " + SUPABASE_KEY,
        "Content-Type": "application/json"
    }
    if prefer:
        headers["Prefer"] = prefer

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read().decode()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        details = e.read().decode(errors="replace")
        print("Supabase HTTP Error:", e.code, details)
        raise RuntimeError(f"Supabase error {e.code}: {details}")
    except Exception as e:
        print("Supabase Request Error:", str(e))
        raise


def save_market_signal(data):
    payload = {
        "symbol": SYMBOL,
        "price": data["price"],
        "rsi": data["rsi"],
        "macd": data["macd"],
        "macd_signal": data["macd_signal"],
        "histogram": data["histogram"],
        "trend": data["trend"]
    }
    try:
        supabase_request(
            "market_signals",
            method="POST",
            payload=payload,
            prefer="return=minimal"
        )
        print("Supabase market signal saved")
        return True
    except Exception as e:
        print("Save market signal failed:", str(e))
        return False


def send_message(chat_id, text):
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text
    }).encode()
    req = urllib.request.Request(API + "sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read().decode()


def get_market_data():
    url = "https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=60"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AshkanAITrader/1.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        data = json.loads(response.read().decode())

    if data.get("error"):
        raise RuntimeError(str(data["error"]))

    result = data["result"]
    pair = next(key for key in result if key != "last")
    candles = result[pair]

    # Ignore the currently forming candle.
    closes = [float(candle[4]) for candle in candles[:-1]]
    if len(closes) < 100:
        raise RuntimeError("Not enough market data")
    return closes


def get_market_price():
    url = "https://api.kraken.com/0/public/Ticker?pair=XBTUSD"

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AshkanAITrader/1.0"}
    )

    with urllib.request.urlopen(req, timeout=20) as response:
        data = json.loads(response.read().decode())

    if data.get("error"):
        raise RuntimeError(str(data["error"]))

    result = data["result"]
    pair = next(iter(result))

    return float(result[pair]["c"][0])

def ema_series(values, period):
    if len(values) < period:
        raise ValueError("Not enough values for EMA")

    alpha = 2 / (period + 1)
    current = sum(values[:period]) / period
    output = [None] * (period - 1) + [current]

    for price in values[period:]:
        current = price * alpha + current * (1 - alpha)
        output.append(current)
    return output


def calculate_rsi(closes, period=14):
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def calculate_macd(closes):
    ema12 = ema_series(closes, 12)
    ema26 = ema_series(closes, 26)
    macd_values = [
        fast - slow
        for fast, slow in zip(ema12, ema26)
        if fast is not None and slow is not None
    ]
    signal_values = ema_series(macd_values, 9)
    macd = macd_values[-1]
    signal = signal_values[-1]
    return macd, signal, macd - signal


def analyze_market():
    closes = get_market_data()
    price = get_market_price()
    rsi = calculate_rsi(closes)
    macd, macd_signal, histogram = calculate_macd(closes)

    if histogram > 0 and rsi > 50:
        trend = "روند صعودی 📈"
    elif histogram < 0 and rsi < 50:
        trend = "روند نزولی 📉"
    else:
        trend = "بازار خنثی ⚖️"

    if rsi >= 70:
        rsi_status = "اشباع خرید"
    elif rsi <= 30:
        rsi_status = "اشباع فروش"
    else:
        rsi_status = "متعادل"

    return {
        "price": price,
        "rsi": rsi,
        "rsi_status": rsi_status,
        "macd": macd,
        "macd_signal": macd_signal,
        "histogram": histogram,
        "trend": trend
    }


def get_trade_signal(data):
    if data["histogram"] > 0 and data["rsi"] > 50:
        return "BUY"
    if data["histogram"] < 0 and data["rsi"] < 50:
        return "SELL"
    return "HOLD"


def get_paper_account():
    rows = supabase_request(
        "paper_accounts",
        query="select=id,initial_balance,balance&order=created_at.asc&limit=1"
    )
    if not rows:
        raise RuntimeError(
            "No paper account found. Create the 1000 USD account in Supabase first."
        )
    return rows[0]


def get_open_trade():
    rows = supabase_request(
        "paper_trades",
        query="select=id,symbol,side,entry_price,quantity,stop_loss,take_profit,pnl,status"
              "&status=eq.open&order=created_at.asc&limit=1"
    )
    return rows[0] if rows else None


def get_recent_trades(limit=5):
    return supabase_request(
        "paper_trades",
        query=(
            "select=id,symbol,side,entry_price,exit_price,quantity,"
            "stop_loss,take_profit,pnl,status,created_at,closed_at"
            f"&order=created_at.desc&limit={int(limit)}"
        )
    ) or []


def open_paper_trade(side, price):
    account = get_paper_account()
    balance = float(account["balance"])

    if balance < TRADE_AMOUNT_USD:
        raise RuntimeError(
            f"Insufficient paper balance. Current balance: ${balance:.2f}"
        )

    quantity = TRADE_AMOUNT_USD / price

    if side == "BUY":
        stop_loss = price * (1 - STOP_LOSS_PERCENT)
        take_profit = price * (1 + TAKE_PROFIT_PERCENT)
    else:  # SELL means a simulated short position, not a real exchange order.
        stop_loss = price * (1 + STOP_LOSS_PERCENT)
        take_profit = price * (1 - TAKE_PROFIT_PERCENT)

    payload = {
        "symbol": SYMBOL,
        "side": side,
        "entry_price": price,
        "quantity": quantity,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "pnl": 0,
        "status": "open"
    }

    supabase_request(
        "paper_trades",
        method="POST",
        payload=payload,
        prefer="return=minimal"
    )

    return {
        "side": side,
        "entry_price": price,
        "quantity": quantity,
        "stop_loss": stop_loss,
        "take_profit": take_profit
    }


def close_paper_trade(trade, exit_price, reason):
    side = trade["side"]
    entry = float(trade["entry_price"])
    quantity = float(trade["quantity"])

    if side == "BUY":
        pnl = (exit_price - entry) * quantity
    else:
        pnl = (entry - exit_price) * quantity

    account = get_paper_account()
    new_balance = float(account["balance"]) + pnl

    # Update the trade first. Then update the account balance.
    supabase_request(
        "paper_trades",
        method="PATCH",
        query="id=eq." + urllib.parse.quote(str(trade["id"])),
        payload={
            "exit_price": exit_price,
            "pnl": round(pnl, 8),
            "status": "closed",
            "closed_at": datetime.now(timezone.utc).isoformat()
        },
        prefer="return=minimal"
    )

    supabase_request(
        "paper_accounts",
        method="PATCH",
        query="id=eq." + urllib.parse.quote(str(account["id"])),
        payload={"balance": round(new_balance, 8)},
        prefer="return=minimal"
    )

    return pnl, new_balance, reason


def run_paper_cycle():
    with PAPER_LOCK:
        market = analyze_market()
        save_market_signal(market)
        price = market["price"]
        signal = get_trade_signal(market)

        open_trade = get_open_trade()

        # First manage an existing position. Do not open another one in
        # the same cycle after closing it.
        if open_trade:
            side = open_trade["side"]
            stop = float(open_trade["stop_loss"])
            target = float(open_trade["take_profit"])
            reason = None

            if side == "BUY":
                if price <= stop:
                    reason = "Stop Loss"
                elif price >= target:
                    reason = "Take Profit"
            else:
                if price >= stop:
                    reason = "Stop Loss"
                elif price <= target:
                    reason = "Take Profit"

            if reason:
                pnl, balance, _ = close_paper_trade(open_trade, price, reason)
                return (
                    f"✅ معامله آزمایشی بسته شد\n"
                    f"علت: {reason}\n"
                    f"جهت: {side}\n"
                    f"قیمت خروج: ${price:,.2f}\n"
                    f"سود/زیان: ${pnl:+.2f}\n"
                    f"موجودی جدید: ${balance:,.2f}\n\n"
                    "این نتیجه شبیه‌سازی است و کارمزد/لغزش قیمت در آن لحاظ نشده."
                )

            return (
                f"📌 یک معامله {side} هنوز باز است.\n"
                f"قیمت فعلی: ${price:,.2f}\n"
                f"ورود: ${float(open_trade['entry_price']):,.2f}\n"
                f"حد ضرر: ${stop:,.2f}\n"
                f"حد سود: ${target:,.2f}\n"
                "برای جلوگیری از معاملات تکراری، معامله جدید باز نشد."
            )

        if signal == "HOLD":
            return (
                f"⏸ سیگنال مشخصی وجود ندارد.\n"
                f"قیمت BTC/USD: ${price:,.2f}\n"
                f"RSI: {market['rsi']:.2f}\n"
                "فعلاً معامله‌ای باز نشد."
            )

        trade = open_paper_trade(signal, price)
        return (
            f"🧪 معامله آزمایشی جدید باز شد\n"
            f"جهت: {signal}\n"
            f"بازار: {SYMBOL}\n"
            f"قیمت ورود: ${trade['entry_price']:,.2f}\n"
            f"ارزش معامله: ${TRADE_AMOUNT_USD:.2f}\n"
            f"مقدار BTC: {trade['quantity']:.8f}\n"
            f"حد ضرر: ${trade['stop_loss']:,.2f} ({STOP_LOSS_PERCENT:.0%})\n"
            f"حد سود: ${trade['take_profit']:,.2f} ({TAKE_PROFIT_PERCENT:.0%})\n\n"
            "این معامله کاملاً مجازی است؛ هیچ سفارشی به Kraken ارسال نشد."
        )


def send_market_signal(chat_id):
    try:
        result = analyze_market()
        save_market_signal(result)
        message = (
            "📊 ASHKAN AI TRADER\n\n"
            "🪙 BTC/USD\n"
            f"💰 قیمت: {result['price']:,.2f} دلار\n\n"
            f"📈 RSI: {result['rsi']:.2f}\n"
            f"🔎 وضعیت RSI: {result['rsi_status']}\n\n"
            f"📉 MACD: {result['macd']:.2f}\n"
            f"📊 MACD Signal: {result['macd_signal']:.2f}\n"
            f"📊 Histogram: {result['histogram']:.2f}\n\n"
            f"🔍 وضعیت بازار: {result['trend']}\n"
            f"🧪 سیگنال آزمایشی: {get_trade_signal(result)}\n\n"
            "⚠️ این تحلیل آزمایشی است و توصیه معاملاتی نیست."
        )
        send_message(chat_id, message)
    except Exception as e:
        print("Signal Error:", str(e))
        send_message(
            chat_id,
            "❌ دریافت اطلاعات بازار ناموفق بود. لطفاً بعداً تلاش کن."
        )


def send_balance(chat_id):
    account = get_paper_account()
    balance = float(account["balance"])
    initial = float(account["initial_balance"])
    change = balance - initial
    send_message(
        chat_id,
        "💰 حساب آزمایشی ASHKAN AI TRADER\n\n"
        f"موجودی اولیه: ${initial:,.2f}\n"
        f"موجودی فعلی: ${balance:,.2f}\n"
        f"سود/زیان تحقق‌یافته: ${change:+.2f}\n"
        f"مبلغ هر معامله: ${TRADE_AMOUNT_USD:.2f}\n"
        "حساب کاملاً مجازی است."
    )


def send_trades(chat_id):
    trades = get_recent_trades(5)
    if not trades:
        send_message(chat_id, "هنوز معامله آزمایشی ثبت نشده است.")
        return

    lines = ["📚 پنج معامله اخیر:\n"]
    for trade in trades:
        pnl = trade.get("pnl")
        pnl_text = "باز" if trade["status"] == "open" else f"${float(pnl or 0):+.2f}"
        lines.append(
            f"{trade['side']} | {trade['status']} | "
            f"ورود: ${float(trade['entry_price']):,.2f} | "
            f"P&L: {pnl_text}"
        )
    send_message(chat_id, "\n".join(lines))


def handle_message(message):
    chat_id = message.get("chat", {}).get("id")
    command_text = (message.get("text") or "").strip()
    command = command_text.split()[0].split("@")[0] if command_text else ""

    if not chat_id:
        return

    try:
        print("START COMMAND HANDLER REACHED")
        if command == "/start":
            send_message(
                chat_id,
                "سلام! به ASHKAN AI TRADER خوش اومدی 🤖\n\n"
                "/help - راهنما\n"
                "/signal - تحلیل بازار\n"
                "/paper - اجرای یک چرخه معاملات آزمایشی\n"
                "/balance - موجودی حساب آزمایشی\n"
                "/trades - پنج معامله اخیر"
            )
        elif command == "/help":
            send_message(
                chat_id,
                "راهنمای ربات:\n"
                "/start - شروع\n"
                "/signal - تحلیل بازار\n"
                "/paper - بررسی حد سود/ضرر و در صورت نبود معامله باز، بررسی سیگنال و باز کردن معامله آزمایشی\n"
                "/balance - موجودی حساب آزمایشی\n"
                "/trades - پنج معامله اخیر\n\n"
                "هر بار اجرای /paper فقط یک بررسی انجام می‌دهد؛ پایش خودکار دائمی هنوز فعال نیست."
            )
        elif command == "/signal":
            send_market_signal(chat_id)
        elif command == "/paper":
            try:
                send_message(chat_id, run_paper_cycle())
            except Exception as e:
                print("Paper Trading Error:", str(e))
                send_message(
                    chat_id,
                    "❌ اجرای معامله آزمایشی ناموفق بود.\n"
                    "جزئیات خطا در Render Logs ثبت شده است."
                )
        elif command == "/balance":
            send_balance(chat_id)
        elif command == "/trades":
            send_trades(chat_id)
        else:
            send_message(chat_id, "دستور نامعتبر است. /help را بزن.")
    except Exception as e:
        print("Telegram command error:", str(e))


@app.route("/")
def home():
    return "ASHKAN AI TRADER is running!"
@app.route("/paper-cycle", methods=["POST"])
def paper_cycle_endpoint():
    if not PAPER_CRON_SECRET:
        return {"ok": False, "error": "Paper secret is not configured"}, 503

    supplied_secret = request.headers.get("X-Paper-Cron-Secret", "")

    if not hmac.compare_digest(supplied_secret, PAPER_CRON_SECRET):
        abort(403)

    try:
        result = run_paper_cycle()
        return {"ok": True, "result": str(result)}, 200

    except Exception as e:
        print("Paper cycle endpoint error:", str(e))
        return {"ok": False, "error": "Paper cycle failed"}, 500

@app.route("/webhook", methods=["POST"])
def webhook():
    print("WEBHOOK RECEIVED:", request.get_json(silent=True))
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        abort(403)

    update = request.get_json(silent=True) or {}
    message = update.get("message", {})
    if message:
        handle_message(message)
    return {"ok": True}


def set_webhook():
    if not RENDER_URL:
        print("RENDER_EXTERNAL_URL is missing")
        return

    data = urllib.parse.urlencode({
        "url": RENDER_URL.rstrip("/") + "/webhook",
        "secret_token": WEBHOOK_SECRET
    }).encode()

    req = urllib.request.Request(API + "setWebhook", data=data)

    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            print("SetWebhook:", response.read().decode())

        with urllib.request.urlopen(API + "getMe", timeout=30) as response:
            bot_info = json.loads(response.read().decode())
            print(
                "Connected bot username:",
                bot_info.get("result", {}).get("username")
            )

        with urllib.request.urlopen(API + "getWebhookInfo", timeout=30) as response:
            info = json.loads(response.read().decode()).get("result", {})
            print("Webhook URL:", info.get("url"))
            print("Pending updates:", info.get("pending_update_count"))
            print("Last error:", info.get("last_error_message"))

    except Exception as e:
        print("Webhook diagnostic error:", str(e))


set_webhook()
