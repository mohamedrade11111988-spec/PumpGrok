import asyncio, os, time, json, hmac, hashlib, base64, uuid
from urllib.parse import urlencode
from decimal import Decimal, ROUND_DOWN
import aiohttp, asyncpg
from aiohttp import web

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT = os.environ["TELEGRAM_CHAT_ID"]
SECRET = os.environ["WEBHOOK_SECRET"]
BITGET = "https://api.bitget.com/api/v2/spot/market/"
BITGET_API = "https://api.bitget.com"
DEFAULTS = dict(balance="1000", pct="10", symbols="BTCUSDT,ETHUSDT", tf="5min", fee="0.1", running="0", source="internal", mode="paper")
db = http = None
lock = asyncio.Lock()
waiting = None
seen = {}

async def cfg(k):
    v = await db.fetchval("select v from settings where k=$1", k)
    return DEFAULTS[k] if v is None else v

async def setcfg(k, v):
    await db.execute("insert into settings values($1,$2) on conflict(k) do update set v=$2", k, str(v))

async def tg(method, **data):
    async with http.post(f"https://api.telegram.org/bot{TOKEN}/{method}", json=data) as r:
        return await r.json()

def kb(rows):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}

async def say(text, rows=None):
    await tg("sendMessage", chat_id=CHAT, text=text, reply_markup=kb(rows or [[("🏠 القائمة", "menu")]]))

async def market(path):
    async with http.get(BITGET + path) as r:
        j = await r.json()
        if j.get("code") != "00000":
            raise ValueError(j.get("msg"))
        return j["data"]

async def price(sym):
    return float((await market(f"tickers?symbol={sym}"))[0]["lastPr"])

def ema(x, n):
    out, e, k = [], sum(x[:n]) / n, 2 / (n + 1)
    for i, v in enumerate(x):
        if i >= n:
            e += (v - e) * k
        out.append(e)
    return out

def wilder(x, n):
    out, e = [], sum(x[:n]) / n
    for i, v in enumerate(x):
        if i >= n:
            e += (v - e) / n
        out.append(e)
    return out

def signal(c):
    """c = closed candles [ts,o,h,l,c,vol]. Returns risk (price units) or None."""
    ts, o, h, l, cl, v = (list(col) for col in zip(*c))
    n = len(c)
    if n < 100:
        return None
    fast, slow = ema(cl, 21), ema(cl, 50)
    diff = [0] + [cl[i] - cl[i-1] for i in range(1, n)]
    up = wilder([max(d, 0) for d in diff], 14)
    dn = wilder([max(-d, 0) for d in diff], 14)
    rsi = [100 * u / (u + d) if u + d else 50 for u, d in zip(up, dn)]
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - cl[i-1]), abs(l[i] - cl[i-1])) for i in range(1, n)]
    atr = wilder(tr, 14)[-1]
    delta = [v[i] * (2 * cl[i] - h[i] - l[i]) / (h[i] - l[i]) if h[i] > l[i] else 0 for i in range(n)]
    cvd, total = [], 0
    for d in delta:
        total += d
        cvd.append(total)
    last_low, div_at = None, -1000
    for i in range(6, n):
        p = i - 3
        if l[p] == min(l[i-6:i+1]):
            if last_low is not None and p - last_low <= 60 and l[p] < l[last_low] and (rsi[p] > rsi[last_low] or cvd[p] > cvd[last_low]):
                div_at = i
            last_low = p
    day = [i for i in range(n) if ts[i] // 86400000 == ts[-1] // 86400000]
    vol = sum(v[i] for i in day)
    vwap = sum((h[i] + l[i] + cl[i]) / 3 * v[i] for i in day) / vol if vol else cl[-1]
    div = n - 1 - div_at <= 8
    score = sum([fast[-1] > slow[-1], cl[-1] > vwap, sum(delta[-5:]) > 0, v[-1] > sum(v[-20:]) / 20 * 1.2, div])
    pull = min(l[i] - fast[i] for i in range(n - 4, n)) <= 0
    if cl[-1] > o[-1] and cl[-1] > h[-2] and (pull or div) and score >= 3 and rsi[-1] < 72:
        return min(max(cl[-1] - (min(l[-5:]) - 0.2 * atr), 0.8 * atr), 2.5 * atr)

def bitget_credentials():
    key = os.getenv("BITGET_API_KEY", "").strip()
    secret = os.getenv("BITGET_API_SECRET", "").strip()
    phrase = os.getenv("BITGET_API_PASSPHRASE", "").strip()
    if not all((key, secret, phrase)):
        raise RuntimeError("أضف BITGET_API_KEY وBITGET_API_SECRET وBITGET_API_PASSPHRASE في Railway")
    return key, secret, phrase

async def bitget_private(method, path, params=None, payload=None):
    key, secret, phrase = bitget_credentials()
    method = method.upper()
    query = "?" + urlencode(params) if params else ""
    request_path = path + query
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False) if payload is not None else ""
    timestamp = str(int(time.time() * 1000))
    prehash = timestamp + method + request_path + body
    sign = base64.b64encode(hmac.new(secret.encode(), prehash.encode(), hashlib.sha256).digest()).decode()
    headers = {"ACCESS-KEY": key, "ACCESS-SIGN": sign, "ACCESS-TIMESTAMP": timestamp,
               "ACCESS-PASSPHRASE": phrase, "Content-Type": "application/json", "locale": "ar-SA"}
    async with http.request(method, BITGET_API + request_path, headers=headers,
                            data=body if body else None) as response:
        result = await response.json(content_type=None)
    if result.get("code") != "00000":
        raise RuntimeError(f"Bitget {result.get('code')}: {result.get('msg', 'API error')}")
    return result.get("data")

async def live_usdt_available():
    data = await bitget_private("GET", "/api/v2/spot/account/assets", {"coin": "USDT"})
    if isinstance(data, dict):
        data = [data]
    for item in data or []:
        if item.get("coin") == "USDT":
            return float(item.get("available", 0))
    return 0.0

async def live_coin_available(coin):
    data = await bitget_private("GET", "/api/v2/spot/account/assets", {"coin": coin})
    for item in ([data] if isinstance(data, dict) else data or []):
        if item.get("coin", "").upper() == coin:
            return float(item.get("available", 0))
    return 0.0

async def live_order(symbol, side, amount):
    # Bitget market BUY size is quote currency; market SELL size is base currency.
    async with http.get(BITGET_API + f"/api/v2/spot/public/symbols?symbol={symbol}") as response:
        spec_response = await response.json(content_type=None)
    if spec_response.get("code") != "00000":
        raise RuntimeError(f"تعذر قراءة مواصفات {symbol}: {spec_response.get('msg')}")
    specs = spec_response.get("data") or []
    spec = next((x for x in specs if x.get("symbol") == symbol), None)
    if not spec or spec.get("status") != "online":
        raise RuntimeError(f"زوج {symbol} غير متاح للتداول الفوري حاليًا على Bitget")
    precision_key = "quotePrecision" if side == "buy" else "quantityPrecision"
    precision = int(spec.get(precision_key, 8))
    rounded = Decimal(str(amount)).quantize(Decimal("1").scaleb(-precision), rounding=ROUND_DOWN)
    if rounded <= 0:
        raise RuntimeError("الكمية أقل من دقة التداول المسموحة")
    notional = float(rounded) if side == "buy" else float(rounded) * await price(symbol)
    minimum = float(spec.get("minTradeUSDT", 1) or 1)
    if notional < minimum:
        raise RuntimeError(f"قيمة الأمر {notional:.4f} USDT أقل من الحد الأدنى للزوج ({minimum:g} USDT)")
    payload = {"symbol": symbol, "side": side, "orderType": "market",
               "size": format(rounded, "f"),
               "clientOid": uuid.uuid4().hex[:32]}
    result = await bitget_private("POST", "/api/v2/spot/trade/place-order", payload=payload)
    order_id = result.get("orderId")
    if not order_id:
        raise RuntimeError("Bitget لم يرجع رقم الأمر")
    # Confirm fills. An ACK is not proof that the order has filled.
    info = None
    for _ in range(5):
        await asyncio.sleep(0.7)
        rows = await bitget_private("GET", "/api/v2/spot/trade/orderInfo", {"symbol": symbol, "orderId": order_id})
        info = (rows or [{}])[0] if isinstance(rows, list) else rows
        if info.get("status") in ("filled", "cancelled"):
            break
    if not info or float(info.get("baseVolume", 0) or 0) <= 0:
        raise RuntimeError(f"الأمر {order_id} لم يتأكد تنفيذه بالكامل؛ راجع سجل Bitget قبل إعادة المحاولة")
    return {"order_id": order_id, "qty": float(info.get("baseVolume", 0)),
            "quote": float(info.get("quoteVolume", 0)),
            "price": float(info.get("priceAvg", 0) or 0), "status": info.get("status")}

async def account():
    start = float(await cfg("balance"))
    realized = await db.fetchval("select coalesce(sum(pnl),0) from trades where mode='paper'")
    locked = await db.fetchval("select coalesce(sum(entry*left_qty),0) from trades where closed is null and mode='paper'")
    return start, start + realized - locked, start + realized

async def open_trade(sym, sl=None, tp1=None, tp2=None, risk=None):
    async with lock:
        if await db.fetchval("select 1 from trades where symbol=$1 and closed is null", sym):
            return
        mode = await cfg("mode")
        p, fee = await price(sym), float(await cfg("fee")) / 100
        if risk:
            sl, tp1, tp2 = p - risk, p + risk, p + 2 * risk
        if not (0 < sl < p < tp1 < tp2):
            raise ValueError("مستويات وقف الخسارة والأهداف غير صحيحة")
        if mode == "live":
            available = await live_usdt_available()
            size = min(available * float(await cfg("pct")) / 100, available / (1 + fee))
            if size < 5:
                return await say("⚠️ رصيد USDT المتاح أقل من الحد الآمن المبدئي (5 USDT)")
            fill = await live_order(sym, "buy", size)
            qty, entry = fill["qty"], fill["price"] or (fill["quote"] / fill["qty"])
            if qty <= 0 or entry <= 0:
                raise RuntimeError("تعذر تأكيد كمية أو متوسط سعر تنفيذ الشراء")
            await db.execute("""insert into trades(symbol,entry,qty,left_qty,sl,tp1,tp2,pnl,mode,buy_order_id)
                values($1,$2,$3,$3,$4,$5,$6,$7,'live',$8)""", sym, entry, qty, sl, tp1, tp2,
                -fill["quote"] * fee, fill["order_id"])
            message = f"🟢 شراء حقيقي مؤكد {sym}\nمتوسط التنفيذ: {entry:g}\nالكمية: {qty:.8g}\nقيمة الأمر: {fill['quote']:.2f} USDT\nالوقف: {sl:g}\nهدف1: {tp1:g}\nهدف2: {tp2:g}\nOrder ID: {fill['order_id']}"
        else:
            _, cash, equity = await account()
            size = min(equity * float(await cfg("pct")) / 100, cash / (1 + fee))
            if size < 1:
                return await say("⚠️ الرصيد المتاح لا يكفي")
            qty = size / p
            await db.execute("""insert into trades(symbol,entry,qty,left_qty,sl,tp1,tp2,pnl,mode)
                values($1,$2,$3,$3,$4,$5,$6,$7,'paper')""", sym, p, qty, sl, tp1, tp2, -size * fee)
            message = f"🟢 شراء وهمي {sym}\nالدخول: {p:g}\nالقيمة: {size:.2f} USDT\nالوقف: {sl:g}\nهدف1: {tp1:g}\nهدف2: {tp2:g}"
    await say(message)

async def sell(tid, part, reason, p):
    async with lock:
        t = await db.fetchrow("select * from trades where id=$1 and closed is null", tid)
        if not t or (part < 1 and t["got1"]):
            return
        qty = float(t["left_qty"]) * part
        fee = float(await cfg("fee")) / 100
        if t["mode"] == "live":
            qty = min(qty, await live_coin_available(t["symbol"].removesuffix("USDT")))
            fill = await live_order(t["symbol"], "sell", qty)
            sold_qty, exit_price = fill["qty"], fill["price"] or (fill["quote"] / fill["qty"])
            if sold_qty <= 0:
                raise RuntimeError("لم يتم تأكيد كمية البيع")
            # PnL estimate includes configured taker fee; exact exchange fee may differ.
            pnl = (exit_price - float(t["entry"])) * sold_qty - fill["quote"] * fee
            remaining = max(0.0, float(t["left_qty"]) - sold_qty)
            if part < 1:
                await db.execute("update trades set left_qty=$2, pnl=pnl+$3, got1=true, sl=entry where id=$1", tid, remaining, pnl)
            elif sold_qty < qty * 0.999:
                await db.execute("update trades set left_qty=$2, pnl=pnl+$3 where id=$1", tid, remaining, pnl)
            else:
                await db.execute("update trades set left_qty=0, pnl=pnl+$2, closed=now() where id=$1", tid, pnl)
            order_note = f"\nOrder ID: {fill['order_id']}"
            p = exit_price
        else:
            sold_qty = qty
            pnl = (p - float(t["entry"])) * sold_qty - p * sold_qty * fee
            if part < 1:
                await db.execute("update trades set left_qty=left_qty-$2, pnl=pnl+$3, got1=true, sl=entry where id=$1", tid, sold_qty, pnl)
            else:
                await db.execute("update trades set left_qty=0, pnl=pnl+$2, closed=now() where id=$1", tid, pnl)
            order_note = ""
    await say(f"🔔 {reason} {t['symbol']} ({'حقيقي' if t['mode'] == 'live' else 'وهمي'})\nالسعر: {p:g}\nالكمية المباعة: {sold_qty:.8g}\nربح/خسارة تقديري: {pnl:+.2f} USDT{order_note}")

async def watch():
    warned = {}
    while True:
        try:
            for t in await db.fetch("select * from trades where closed is null"):
                try:
                    p = await price(t["symbol"])
                    if p <= t["sl"]:
                        await sell(t["id"], 1, "وقف الخسارة", p)
                    elif p >= t["tp2"]:
                        await sell(t["id"], 1, "الهدف الثاني", p)
                    elif p >= t["tp1"] and not t["got1"]:
                        await sell(t["id"], 0.5, "الهدف الأول", p)
                except Exception as e:
                    print("watch", t["symbol"], type(e).__name__, e)
                    if time.time() - warned.get(t["id"], 0) > 300:
                        warned[t["id"]] = time.time()
                        await say(f"🚨 فشل متابعة أو بيع {t['symbol']}: {str(e)[:200]}\nراجع Bitget الآن")
        except Exception as e:
            print("watch", type(e).__name__)
        await asyncio.sleep(5)

async def scan():
    while True:
        try:
            if await cfg("running") == "1" and await cfg("source") == "internal":
                tf = await cfg("tf")
                ms = int(tf.replace("min", "")) * 60000
                for sym in (await cfg("symbols")).split(","):
                    try:
                        rows = await market(f"candles?symbol={sym}&granularity={tf}&limit=1000")
                        c = sorted([int(r[0]), *map(float, r[1:6])] for r in rows)
                        c = [x for x in c if x[0] + ms <= time.time() * 1000]
                        if c and seen.get((sym, tf)) != c[-1][0]:
                            seen[(sym, tf)] = c[-1][0]
                            risk = signal(c)
                            if risk:
                                await open_trade(sym, risk=risk)
                    except Exception as e:
                        print("scan", sym, type(e).__name__, e)
        except Exception as e:
            print("scan", type(e).__name__)
        await asyncio.sleep(15)

async def stats():
    start, cash, equity = await account()
    rows = await db.fetch("select pnl from trades where closed is not null and mode='paper'")
    wins = [r["pnl"] for r in rows if r["pnl"] > 0]
    losses = [r["pnl"] for r in rows if r["pnl"] <= 0]
    n = len(rows)
    pf = f"{sum(wins) / -sum(losses):.2f}" if sum(losses) < 0 else "-"
    return (f"📊 الأداء العام\nرأس المال: {start:.2f}\nالرصيد المحقق: {equity:.2f}\nالمتاح: {cash:.2f}\n"
            f"صافي المحقق: {equity - start:+.2f} ({(equity / start - 1) * 100:+.2f}%)\n"
            f"الصفقات المغلقة: {n}\nرابحة: {len(wins)} ({len(wins) / n * 100 if n else 0:.1f}%)\n"
            f"خاسرة: {len(losses)} ({len(losses) / n * 100 if n else 0:.1f}%)\nمعامل الربح: {pf}")

async def menu():
    on = await cfg("running") == "1"
    mode = await cfg("mode")
    await say(f"🤖 تداول Spot | الوضع: {'حقيقي 🔴' if mode == 'live' else 'وهمي 🟢'}\nالحالة: {'يعمل ✅' if on else 'متوقف ⏸'}", [
        [("⏸ إيقاف" if on else "▶️ تشغيل", "toggle")],
        [("🔄 تبديل وهمي / حقيقي", "mode")],
        [("📊 الأداء", "stats"), ("📂 المفتوحة", "open")],
        [("🧾 السجل", "history"), ("⚙️ الإعدادات", "settings")]])

async def settings():
    s = {k: await cfg(k) for k in DEFAULTS}
    await say(f"⚙️ الإعدادات\nالرصيد: {s['balance']}\nنسبة الصفقة: {s['pct']}%\nالعملات: {s['symbols']}\nالفريم: {s['tf']}\nالعمولة: {s['fee']}%\nمصدر الإشارة: {s['source']}\nوضع التداول: {'حقيقي' if s['mode'] == 'live' else 'وهمي'}", [
        [("💰 الرصيد", "ask:balance"), ("📐 نسبة الصفقة", "ask:pct")],
        [("🪙 العملات", "ask:symbols"), ("💸 العمولة", "ask:fee")],
        [("1m", "tf:1min"), ("5m", "tf:5min"), ("15m", "tf:15min")],
        [("🔁 داخلي / ويب هوك", "source"), ("🔄 وضع وهمي / حقيقي", "mode")],
        [("🗑 تصفير الحساب", "reset?"), ("🏠 القائمة", "menu")]])

async def button(d):
    global waiting
    waiting = None
    if d == "toggle":
        await setcfg("running", "0" if await cfg("running") == "1" else "1")
        await menu()
    elif d == "mode":
        current = await cfg("mode")
        if current == "paper":
            await say("⚠️ أنت على وشك تفعيل التداول الحقيقي. أوامر الشراء والبيع التالية ستستخدم أموال حساب Bitget الفعلية. هل تؤكد؟",
                      [[("🔴 نعم، فعّل الحقيقي", "mode:confirm_live"), ("إلغاء", "settings")]])
        else:
            await setcfg("mode", "paper")
            await say("🟢 تم تفعيل التداول الوهمي. الصفقات المفتوحة تحتفظ بوضعها الأصلي حتى إغلاقها.")
            await settings()
    elif d == "mode:confirm_live":
        try:
            bitget_credentials()
            available = await live_usdt_available()
            await setcfg("mode", "live")
            await say(f"🔴 تم تفعيل التداول الحقيقي Spot. رصيد USDT المتاح: {available:.2f}\nالأوامر التالية ستنفذ بأموال حقيقية.",
                      [[("🟢 العودة للوهمي", "mode"), ("⚙️ الإعدادات", "settings")]])
            await settings()
        except Exception as e:
            await say(f"❌ لم يتم تفعيل الحقيقي: {e}")
    elif d == "stats":
        await say(await stats())
    elif d == "open":
        rows = await db.fetch("select * from trades where closed is null")
        for t in rows:
            p = await price(t["symbol"])
            await say(f"{t['symbol']}\nدخول {t['entry']:g} | الآن {p:g} ({(p / t['entry'] - 1) * 100:+.2f}%)\nوقف {t['sl']:g} | هدف {t['tp2']:g}", [[("❌ إغلاق", f"close:{t['id']}"), ("🏠 القائمة", "menu")]])
        if not rows:
            await say("لا توجد صفقات مفتوحة")
    elif d == "history":
        rows = await db.fetch("select * from trades where closed is not null order by closed desc limit 10")
        await say("\n".join(f"{'✅' if t['pnl'] > 0 else '❌'} {t['symbol']} {t['pnl']:+.2f}" for t in rows) or "السجل فارغ")
    elif d == "settings":
        await settings()
    elif d.startswith("ask:"):
        waiting = d[4:]
        hint = {"balance": "الرصيد الوهمي (سيمسح كل الصفقات)", "pct": "نسبة الصفقة من 1 إلى 100", "symbols": "العملات مثل BTCUSDT,SOLUSDT", "fee": "العمولة % مثل 0.1"}
        await say("اكتب " + hint[waiting])
    elif d.startswith("tf:"):
        await setcfg("tf", d[3:])
        await settings()
    elif d == "source":
        await setcfg("source", "webhook" if await cfg("source") == "internal" else "internal")
        await settings()
    elif d == "reset?":
        await say("متأكد؟ سيتم مسح كل الصفقات", [[("نعم، امسح", "reset"), ("إلغاء", "menu")]])
    elif d == "reset":
        await db.execute("delete from trades where mode='paper'")
        await say("تم تصفير سجل التداول الوهمي فقط. لم يتم حذف أي سجل تداول حقيقي.")
    elif d.startswith("close:"):
        t = await db.fetchrow("select * from trades where id=$1 and closed is null", int(d[6:]))
        if t:
            await sell(t["id"], 1, "إغلاق يدوي", await price(t["symbol"]))
    else:
        await menu()

async def text_input(text):
    global waiting
    k = waiting
    if not k:
        return await menu()
    try:
        if k == "symbols":
            val = ",".join(s.strip().upper() for s in text.split(",") if s.strip())
            for s in val.split(","):
                await price(s)
        else:
            val = float(text)
            low, high = {"balance": (10, 1e9), "pct": (1, 100), "fee": (0, 5)}[k]
            if not low <= val <= high:
                raise ValueError
    except Exception:
        return await say("قيمة غير صحيحة، حاول مرة أخرى")
    if k == "balance":
        await db.execute("delete from trades where mode='paper'")
    await setcfg(k, val)
    waiting = None
    await settings()

async def telegram():
    offset = 0
    await tg("deleteWebhook")
    while True:
        try:
            res = await tg("getUpdates", offset=offset, timeout=30)
            for u in res.get("result", []):
                offset = u["update_id"] + 1
                q, m = u.get("callback_query"), u.get("message")
                msg = q["message"] if q else m
                if not msg or str(msg["chat"]["id"]) != CHAT:
                    continue
                if q:
                    await tg("answerCallbackQuery", callback_query_id=q["id"])
                    await button(q["data"])
                elif m.get("text", "").startswith("/"):
                    await button("menu")
                else:
                    await text_input(m.get("text", ""))
            if not res.get("ok"):
                await asyncio.sleep(5)
        except Exception as e:
            print("telegram", type(e).__name__)
            await asyncio.sleep(5)

def parse_message(raw):
    """Accepts JSON, or plain text such as: BUY BTCUSDT price=1 sl=0.9.
    Tolerates extra text after a JSON object (common with Charting.com pings / mixed messages).
    """
    raw = (raw or "").strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        # Try full parse first
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            # Extract the first complete JSON object and ignore trailing junk
            decoder = json.JSONDecoder()
            try:
                obj, end = decoder.raw_decode(raw)
                return obj if isinstance(obj, dict) else {}
            except json.JSONDecodeError:
                pass  # fall through to plain-text parsing
    # Plain text: BUY BTCUSDT sl=123.45  or  action=buy symbol=BTCUSDT
    parts = raw.split()
    d = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            d[k.strip().lower()] = v.strip()
    words = [p for p in parts if "=" not in p]
    if words:
        d.setdefault("action", words[0])
    if len(words) > 1:
        d.setdefault("symbol", words[1])
    return d

async def hook(req):
    if req.match_info["secret"] != SECRET:
        return web.Response(status=403)
    try:
        d = parse_message(await req.text())
        sym_raw = str(d.get("symbol") or d.get("ticker") or d.get("pair") or d.get("market") or "")
        sym = sym_raw.upper().split(":")[-1].replace("/", "").removesuffix(".P").strip()
        action = str(d.get("action") or d.get("side") or "").lower().strip()
        if not sym:
            raise ValueError("missing symbol (symbol/ticker/pair/market)")
        # Charting.com Ping sends placeholders unreplaced (e.g. {{ticker}}). Treat as successful test.
        if "{{" in sym_raw or "{{" in sym:
            await say(f"✅ اختبار Webhook ناجح\nالإجراء: {action or '—'}\nالرمز (placeholder): {sym_raw}")
            return web.json_response({"ok": True, "test": True})
        if await cfg("running") != "1" or await cfg("source") != "webhook":
            return web.json_response({"ok": False, "error": "disabled"}, status=409)
        if action in ("buy", "long", "entry", "enter"):
            if d.get("tp1") and d.get("tp2") and d.get("sl"):
                await open_trade(sym, float(d["sl"]), float(d["tp1"]), float(d["tp2"]))
            else:
                p = await price(sym)
                risk = p - float(d["sl"]) if d.get("sl") else p * float(os.getenv("WEBHOOK_RISK_PCT", "1")) / 100
                if risk <= 0:
                    raise ValueError("sl must be below the current price")
                await open_trade(sym, risk=risk)
        elif action in ("sell", "exit", "close", "stop", "stop_loss", "time_exit", "target"):
            t = await db.fetchrow("select id from trades where symbol=$1 and closed is null", sym)
            if t:
                await sell(t["id"], 1, "إشارة خروج", await price(sym))
        elif action == "move_sl":
            new_sl = float(d["sl"])
            async with lock:
                t = await db.fetchrow("select id, sl from trades where symbol=$1 and closed is null", sym)
                if t and t["sl"] < new_sl < await price(sym):
                    await db.execute("update trades set sl=$2 where id=$1", t["id"], new_sl)
                    await say(f"🔒 تحريك الوقف {sym}: {new_sl:g}")
        elif action == "alert":
            await say(f"🔔 تنبيه Webhook: {sym}\n{str(d.get('message') or d.get('text') or 'تنبيه فقط، لم يتم تنفيذ صفقة')[:500]}")
        elif action in ("tp1", "take_profit_1"):
            t = await db.fetchrow("select id from trades where symbol=$1 and closed is null", sym)
            if t:
                await sell(t["id"], 0.5, "الهدف الأول", await price(sym))
        elif action in ("tp2", "take_profit_2"):
            t = await db.fetchrow("select id from trades where symbol=$1 and closed is null", sym)
            if t:
                await sell(t["id"], 1, "الهدف الثاني", await price(sym))
        elif not action:
            # No action → treat as pure notification (common with Charting Ping / incomplete payloads)
            msg = str(d.get("message") or d.get("text") or json.dumps(d, ensure_ascii=False)[:400])
            await say(f"🔔 تنبيه Webhook: {sym}\n{msg}")
        else:
            raise ValueError(f"unknown action: {action}")
    except Exception as e:
        print("webhook error:", type(e).__name__, str(e))
        try:
            await say(f"⚠️ وصلت إشارة ولم تنفذ\nالسبب: {type(e).__name__}: {str(e)[:200]}")
        except Exception:
            pass
        return web.json_response({"ok": False, "error": str(e)}, status=400)
    return web.json_response({"ok": True})

async def connect_db():
    """Tries DATABASE_URL then DATABASE_PUBLIC_URL. Prints the host only, never the password."""
    for attempt in range(1, 6):
        for name in ("DATABASE_URL", "DATABASE_PUBLIC_URL"):
            url = os.getenv(name, "").strip().strip("\"'")
            if not url:
                print(f"{name}: missing")
                continue
            if not url.startswith(("postgres://", "postgresql://")):
                print(f"{name}: not a postgres URL (unresolved reference or wrong value)")
                continue
            host = url.split("@")[-1].split("/")[0]
            try:
                pool = await asyncpg.create_pool(url, timeout=15)
                print(f"DB connected via {name} ({host})")
                return pool
            except Exception as e:
                print(f"{name} failed, host={host!r}: {type(e).__name__} (try {attempt}/5)")
        await asyncio.sleep(3)
    raise SystemExit("Database unreachable: set DATABASE_URL to ${{Postgres.DATABASE_PUBLIC_URL}} (use your Postgres service name)")

async def main():
    global db, http
    db = await connect_db()
    await db.execute("""create table if not exists settings(k text primary key, v text);
        create table if not exists trades(id serial primary key, symbol text, entry float8, qty float8, left_qty float8,
        sl float8, tp1 float8, tp2 float8, got1 bool default false, pnl float8, opened timestamptz default now(), closed timestamptz);
        alter table trades add column if not exists mode text not null default 'paper';
        alter table trades add column if not exists buy_order_id text""")
    http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45))
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="ok"))
    app.router.add_post("/webhook/{secret}", hook)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "8080"))).start()
    await asyncio.gather(telegram(), watch(), scan())

asyncio.run(main())
