import asyncio, os, time
import aiohttp, asyncpg
from aiohttp import web

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT = os.environ["TELEGRAM_CHAT_ID"]
SECRET = os.environ["WEBHOOK_SECRET"]
BITGET = "https://api.bitget.com/api/v2/spot/market/"
DEFAULTS = dict(balance="1000", pct="10", symbols="BTCUSDT,ETHUSDT", tf="5min", fee="0.1", running="0", source="internal")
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

async def account():
    start = float(await cfg("balance"))
    realized = await db.fetchval("select coalesce(sum(pnl),0) from trades")
    locked = await db.fetchval("select coalesce(sum(entry*left_qty),0) from trades where closed is null")
    return start, start + realized - locked, start + realized

async def open_trade(sym, sl=None, tp1=None, tp2=None, risk=None):
    async with lock:
        if await db.fetchval("select 1 from trades where symbol=$1 and closed is null", sym):
            return
        p, fee = await price(sym), float(await cfg("fee")) / 100
        if risk:
            sl, tp1, tp2 = p - risk, p + risk, p + 2 * risk
        if not (0 < sl < p < tp1 < tp2):
            raise ValueError("levels")
        _, cash, equity = await account()
        size = min(equity * float(await cfg("pct")) / 100, cash / (1 + fee))
        if size < 1:
            return await say("⚠️ الرصيد المتاح لا يكفي")
        qty = size / p
        await db.execute("insert into trades(symbol,entry,qty,left_qty,sl,tp1,tp2,pnl) values($1,$2,$3,$3,$4,$5,$6,$7)", sym, p, qty, sl, tp1, tp2, -size * fee)
    await say(f"🟢 شراء وهمي {sym}\nالدخول: {p:g}\nالقيمة: {size:.2f} USDT\nالوقف: {sl:g}\nهدف1: {tp1:g}\nهدف2: {tp2:g}")

async def sell(tid, part, reason, p):
    async with lock:
        t = await db.fetchrow("select * from trades where id=$1 and closed is null", tid)
        if not t or (part < 1 and t["got1"]):
            return
        qty = t["left_qty"] * part
        fee = float(await cfg("fee")) / 100
        pnl = (p - t["entry"]) * qty - p * qty * fee
        if part < 1:
            await db.execute("update trades set left_qty=left_qty-$2, pnl=pnl+$3, got1=true, sl=entry where id=$1", tid, qty, pnl)
        else:
            await db.execute("update trades set left_qty=0, pnl=pnl+$2, closed=now() where id=$1", tid, pnl)
    await say(f"🔔 {reason} {t['symbol']}\nالسعر: {p:g}\nربح/خسارة البيع: {pnl:+.2f} USDT")

async def watch():
    while True:
        try:
            for t in await db.fetch("select * from trades where closed is null"):
                p = await price(t["symbol"])
                if p <= t["sl"]:
                    await sell(t["id"], 1, "وقف الخسارة", p)
                elif p >= t["tp2"]:
                    await sell(t["id"], 1, "الهدف الثاني", p)
                elif p >= t["tp1"] and not t["got1"]:
                    await sell(t["id"], 0.5, "الهدف الأول", p)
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
    rows = await db.fetch("select pnl from trades where closed is not null")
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
    await say(f"🤖 تداول وهمي (Spot)\nالحالة: {'يعمل ✅' if on else 'متوقف ⏸'}", [
        [("⏸ إيقاف" if on else "▶️ تشغيل", "toggle")],
        [("📊 الأداء", "stats"), ("📂 المفتوحة", "open")],
        [("🧾 السجل", "history"), ("⚙️ الإعدادات", "settings")]])

async def settings():
    s = {k: await cfg(k) for k in DEFAULTS}
    await say(f"⚙️ الإعدادات\nالرصيد: {s['balance']}\nنسبة الصفقة: {s['pct']}%\nالعملات: {s['symbols']}\nالفريم: {s['tf']}\nالعمولة: {s['fee']}%\nمصدر الإشارة: {s['source']}", [
        [("💰 الرصيد", "ask:balance"), ("📐 نسبة الصفقة", "ask:pct")],
        [("🪙 العملات", "ask:symbols"), ("💸 العمولة", "ask:fee")],
        [("1m", "tf:1min"), ("5m", "tf:5min"), ("15m", "tf:15min")],
        [("🔁 داخلي / ويب هوك", "source")],
        [("🗑 تصفير الحساب", "reset?"), ("🏠 القائمة", "menu")]])

async def button(d):
    global waiting
    waiting = None
    if d == "toggle":
        await setcfg("running", "0" if await cfg("running") == "1" else "1")
        await menu()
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
        await db.execute("delete from trades")
        await say("تم تصفير الحساب")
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
        await db.execute("delete from trades")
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

def webhook_action(data):
    """Normalize common TradingView/Chartavia webhook action names."""
    raw = str(data.get("action") or data.get("signal") or data.get("side") or data.get("type") or "").strip().lower()
    aliases = {
        "buy": "buy", "long": "buy", "entry": "buy", "open": "buy", "open_long": "buy",
        "شراء": "buy", "دخول": "buy",
        "sell": "sell", "exit": "sell", "close": "sell", "close_long": "sell",
        "stop_loss": "sell", "sl": "sell", "خروج": "sell", "بيع": "sell",
        "tp1": "tp1", "take_profit_1": "tp1", "هدف1": "tp1",
        "tp2": "tp2", "take_profit_2": "tp2", "هدف2": "tp2",
    }
    if raw in aliases:
        return aliases[raw]

    # Generic "alert" is accepted only when its message contains a clear direction.
    if raw == "alert":
        msg = " ".join(str(data.get(k, "")) for k in ("message", "text", "alert_message")).lower()
        words = msg.replace("_", " ").replace("-", " ").split()
        if any(w in words for w in ("buy", "long", "شراء", "دخول")):
            return "buy"
        if any(w in words for w in ("sell", "exit", "close", "خروج", "بيع")):
            return "sell"
        if any(w in words for w in ("tp1", "هدف1")):
            return "tp1"
        if any(w in words for w in ("tp2", "هدف2")):
            return "tp2"
    return None


def webhook_symbol(data):
    raw = data.get("symbol") or data.get("ticker") or data.get("pair") or data.get("market")
    if not isinstance(raw, str) or not raw.strip():
        return None
    sym = raw.strip().upper().replace(" ", "")
    # Common chart suffixes, e.g. BTCUSDT.P or BITGET:BTCUSDT.
    if ":" in sym:
        sym = sym.rsplit(":", 1)[-1]
    if sym.endswith(".P"):
        sym = sym[:-2]
    if not sym.isalnum():
        return None
    return sym


async def hook(req):
    if req.match_info["secret"] != SECRET:
        return web.json_response({"ok": False, "error": "forbidden"}, status=403)

    try:
        data = await req.json()
        if not isinstance(data, dict):
            return web.json_response({"ok": False, "error": "json_object_required"}, status=400)
    except Exception:
        return web.json_response({"ok": False, "error": "invalid_json"}, status=400)

    action = webhook_action(data)
    sym = webhook_symbol(data)
    if not action:
        print("webhook rejected: unsupported_or_ambiguous_action")
        return web.json_response({"ok": False, "error": "unsupported_or_ambiguous_action"}, status=400)
    if not sym:
        print(f"webhook rejected: missing_symbol action={action}")
        return web.json_response({"ok": False, "error": "missing_or_invalid_symbol"}, status=400)
    if await cfg("running") != "1" or await cfg("source") != "webhook":
        return web.json_response({"ok": False, "error": "webhook_disabled"}, status=409)

    try:
        if action == "buy":
            try:
                sl, tp1, tp2 = (float(data[k]) for k in ("sl", "tp1", "tp2"))
            except (KeyError, TypeError, ValueError):
                return web.json_response({"ok": False, "error": "buy_requires_numeric_sl_tp1_tp2"}, status=400)
            await open_trade(sym, sl, tp1, tp2)
        else:
            trade = await db.fetchrow("select id from trades where symbol=$1 and closed is null", sym)
            if trade:
                p = await price(sym)
                if action == "tp1":
                    await sell(trade["id"], 0.5, "الهدف الأول من Webhook", p)
                else:
                    reason = "الهدف الثاني من Webhook" if action == "tp2" else "إشارة خروج من Webhook"
                    await sell(trade["id"], 1, reason, p)
            else:
                return web.json_response({"ok": False, "error": "no_open_trade_for_symbol"}, status=404)
    except ValueError as e:
        print(f"webhook value error: action={action} symbol={sym} reason={str(e)[:120]}")
        return web.json_response({"ok": False, "error": "invalid_trade_levels_or_symbol"}, status=400)
    except Exception as e:
        print(f"webhook error: action={action} symbol={sym} type={type(e).__name__}")
        return web.json_response({"ok": False, "error": "processing_failed"}, status=500)

    print(f"webhook accepted: action={action} symbol={sym}")
    return web.json_response({"ok": True, "action": action, "symbol": sym})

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
        sl float8, tp1 float8, tp2 float8, got1 bool default false, pnl float8, opened timestamptz default now(), closed timestamptz)""")
    http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45))
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="ok"))
    app.router.add_post("/webhook/{secret}", hook)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "8080"))).start()
    await asyncio.gather(telegram(), watch(), scan())

asyncio.run(main())
