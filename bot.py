import asyncio, json, os, re, secrets, time
import aiohttp, asyncpg
from aiohttp import web
import exchange as ex
import balance, grid, live as panel, sys

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT = os.environ["TELEGRAM_CHAT_ID"]
BITGET = "https://api.bitget.com/api/v2/spot/market/"
DEFAULTS = dict(balance="1000", pct="10", symbols="BTCUSDT,ETHUSDT", tf="5min", fee="0.1", running="0", source="internal", live="0", maxorder="10", maxloss="5", maxopen="5", tp1r="1", tp2r="2", half="1", be="1", exit="both", report_day="", card="", tz="2", secret="")
warned = {}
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

async def secret():
    """Set from the bot; falls back to the old Railway value, else generated once."""
    v = await cfg("secret") or os.getenv("WEBHOOK_SECRET", "")
    if not v:
        v = secrets.token_hex(16)
        await setcfg("secret", v)
    return v

async def webhook_info():
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "YOUR-DOMAIN")
    await say(f"🔗 رابط الويب هوك (سري، لا ترسله لأحد):\nhttps://{domain}/webhook/{await secret()}\n\n"
              'رسالة التنبيه:\n{"symbol":"{{ticker}}","message":"{{message}}"}',
              [[("♻️ تغيير كلمة السر", "newsecret?")], [("🏠 القائمة", "menu")]])

async def note(reason, text):
    """Trade message plus the balance after it."""
    try:
        text += "\n\n" + await balance.record(sys.modules[__name__], reason)
    except Exception as e:
        print("note", type(e).__name__)
    await say(text)

async def account():
    start = float(await cfg("balance"))
    realized = await db.fetchval("select coalesce(sum(pnl),0) from trades where not live")
    locked = await db.fetchval("select coalesce(sum(entry*left_qty),0) from trades where closed is null and not live")
    return start, start + realized - locked, start + realized

async def open_trade(sym, sl=None, tp1=None, tp2=None, risk=None, usdt=None):
    async with lock:
        if await db.fetchval("select 1 from trades where symbol=$1 and closed is null", sym):
            return
        if await db.fetchval("select count(*) from trades where closed is null") >= int(float(await cfg("maxopen"))):
            return await say(f"⚠️ {sym}: وصلت أقصى عدد صفقات مفتوحة")
        p, fee = await price(sym), float(await cfg("fee")) / 100
        if risk:
            sl, tp1, tp2 = p - risk, p + risk * float(await cfg("tp1r")), p + risk * float(await cfg("tp2r"))
        if not (0 < sl < p < tp1 < tp2):
            raise ValueError("levels")
        live = await cfg("live") == "1"
        if live:
            if not ex.enabled():
                return await say("⚠️ مفاتيح Bitget غير موجودة في Railway")
            lost = await db.fetchval("select coalesce(sum(pnl),0) from trades where live and (closed is null or closed >= date_trunc('day', now()))")
            if lost <= -float(await cfg("maxloss")):
                return await say(f"🛑 وصلت حد الخسارة اليومي (اليومي)، لن أشتري")
            cash = await ex.available(http, "USDT")
            size = round(min(usdt or cash * float(await cfg("pct")) / 100, float(await cfg("maxorder")), cash) - 0.005, 2)
        else:
            _, cash, equity = await account()
            size = min(equity * float(await cfg("pct")) / 100, cash / (1 + fee))
        if size < (2 if live else 1):
            return await say(f"⚠️ قيمة الصفقة صغيرة: {size:.2f} USDT")
        if live:
            coin, _ = await ex.info(http, sym)
            before = await ex.available(http, coin)
            try:
                await ex.market_order(http, sym, "buy", f"{size:.2f}")
                qty = await ex.available(http, coin) - before
                if qty <= 0:
                    raise ex.Unknown("balance not updated")
            except ex.Unknown as e:
                await setcfg("running", "0")
                return await say(f"🚨 نتيجة شراء {sym} غير مؤكدة، أوقفت البوت. راجع Bitget يدويًا.\n{e}")
            p, cost = size / qty, 0
        else:
            qty, cost = size / p, -size * fee
        await db.execute("insert into trades(symbol,entry,qty,left_qty,sl,tp1,tp2,pnl,live) values($1,$2,$3,$3,$4,$5,$6,$7,$8)", sym, p, qty, sl, tp1, tp2, cost, live)
    await note(f"شراء {sym}", f"{'🔴 شراء حقيقي' if live else '🟢 شراء وهمي'} {sym}\nالدخول: {p:g}\nالقيمة: {size:.2f} USDT\nالوقف: {sl:g}\nهدف1: {tp1:g}\nهدف2: {tp2:g}")

async def sell(tid, part, reason, p, manual=False):
    async with lock:
        t = await db.fetchrow("select * from trades where id=$1 and closed is null", tid)
        if not t or (part < 1 and t["got1"]):
            return
        be = await cfg("be") == "1"
        if part < 1 and not manual and await cfg("half") != "1":
            await db.execute("update trades set got1=true, sl=case when $2 then entry else sl end where id=$1", tid, be)
            return
        qty = t["left_qty"] * part
        fee = float(await cfg("fee")) / 100
        pnl = (p - t["entry"]) * qty - p * qty * fee
        if t["live"]:
            if part < 1 and qty * p < 2:
                part, qty = 1, t["left_qty"]
            try:
                coin, digits = await ex.info(http, t["symbol"])
                amount = ex.floor(min(qty, await ex.available(http, coin)), digits)
                before = await ex.available(http, "USDT")
                await ex.market_order(http, t["symbol"], "sell", f"{amount:.{digits}f}")
                got = await ex.available(http, "USDT") - before
                pnl = got - t["entry"] * qty
            except Exception as e:
                if isinstance(e, ex.Unknown):
                    await setcfg("running", "0")
                if time.time() - warned.get(tid, 0) > 300:
                    warned[tid] = time.time()
                    await say(f"🚨 فشل بيع {t['symbol']}، راجع Bitget: {e}")
                return
        if part < 1:
            await db.execute("update trades set left_qty=left_qty-$2, pnl=pnl+$3, got1=true, sl=case when $4 then entry else sl end where id=$1", tid, qty, pnl, be)
        else:
            await db.execute("update trades set left_qty=0, pnl=pnl+$2, closed=now() where id=$1", tid, pnl)
    await note(f"{reason} {t['symbol']} {pnl:+.2f}", f"🔔 {reason} {t['symbol']}\nالسعر: {p:g}\nربح/خسارة البيع: {pnl:+.2f} USDT")

async def watch():
    while True:
        try:
            for t in await db.fetch("select * from trades where closed is null"):
                p = await price(t["symbol"])
                if p <= t["sl"]:
                    await sell(t["id"], 1, "وقف الخسارة", p)
                elif await cfg("exit") == "signal":
                    continue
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

async def stats(live=False):
    start = float(await cfg("balance"))
    fee = float(await cfg("fee")) / 100
    closed = [r["pnl"] for r in await db.fetch("select pnl from trades where closed is not null and live=$1", live)]
    opened = await db.fetch("select * from trades where closed is null and live=$1", live)
    open_pnl = 0.0
    for t in opened:
        p = await price(t["symbol"])
        open_pnl += t["pnl"] + (p - t["entry"]) * t["left_qty"] - p * t["left_qty"] * fee
    done = sum(closed)
    total = done + open_pnl
    wins = [x for x in closed if x > 0]
    losses = [x for x in closed if x <= 0]
    n = len(closed)
    mark = lambda x: "🟢" if x > 0 else "🔴" if x < 0 else "⚪️"
    text = (f"📊 ملخص حسابك (وهمي)\n\n"
            f"💰 بدأت بـ: {start:.2f}\n"
            f"💼 قيمته الآن: {start + total:.2f}\n"
            f"{mark(total)} النتيجة: {total:+.2f} USDT ({total / start * 100:+.2f}%)\n\n"
            f"✅ من صفقات مقفولة: {done:+.2f}\n"
            f"⏳ من صفقات مفتوحة ({len(opened)}): {open_pnl:+.2f}\n\n"
            f"🏁 المقفولة: {n} (كسبت {len(wins)} | خسرت {len(losses)})")
    if live:
        text = (f"🔴 أداء الحساب الحقيقي\n\nالنتيجة: {total:+.2f} USDT\n✅ مقفولة: {done:+.2f}\n"
                f"⏳ مفتوحة ({len(opened)}): {open_pnl:+.2f}\n🏁 المقفولة: {n} (كسبت {len(wins)} | خسرت {len(losses)})")
    if n:
        text += f"\n🎯 نسبة النجاح: {len(wins) / n * 100:.0f}%"
    if wins:
        text += f"\n📈 متوسط المكسب: {sum(wins) / len(wins):+.2f}"
    if losses:
        text += f"\n📉 متوسط الخسارة: {sum(losses) / len(losses):+.2f}"
    if n < 30:
        text += f"\n\nℹ️ {n} صفقات من 30 على الأقل قبل ما تحكم على الاستراتيجية"
    return text

async def menu():
    live = await cfg("live") == "1"
    on = await cfg("running") == "1"
    r = await db.fetchrow("""select coalesce(sum(pnl) filter (where closed is not null),0) total,
        coalesce(sum(pnl) filter (where closed >= date_trunc('day', now())),0) today,
        count(*) filter (where closed is null) opened from trades where live=$1""", live)
    money = ""
    if not live:
        money = f"\n💵 المتاح: {(await account())[1]:.2f} USDT"
    await say(f"{'🔴 حقيقي' if live else '🟢 وهمي'} | {'يعمل ✅' if on else 'متوقف ⏸'}{money}\n"
              f"📅 اليوم: {r['today']:+.2f}\n💼 الإجمالي المقفول: {r['total']:+.2f}\n📂 المفتوحة: {r['opened']}", [
        [("⏸ إيقاف" if on else "▶️ تشغيل", "toggle"), ("🔄 تحديث", "menu")],
        [("📌 رصيد مباشر", "card")],
        [("📒 حركة الرصيد", "ledger"), ("📈 رصيد اليوم", "today")],
        [("📂 الصفقات", "open"), ("📊 الأداء", "stats")],
        [("🧾 السجل", "history"), ("🪙 العملات", "coins")],
        [("🕸 الشبكة", "g:list")],
        [("⚙️ الإعدادات", "settings"), ("🔴 الحقيقي", "real")]])

async def settings():
    await say("⚙️ الإعدادات: اختر القسم", [
        [("💰 المال والمخاطرة", "s:money")],
        [("🎯 البيع والأهداف", "s:exit")],
        [("📡 الإشارة", "s:signal")],
        [("🔗 الويب هوك", "webhook"), ("🕒 التوقيت", "ask:tz")],
        [("🏠 القائمة", "menu")]])

async def section(name):
    s = {k: await cfg(k) for k in DEFAULTS}
    yes = lambda k: "✅" if s[k] == "1" else "❌"
    back = [("⬅️ رجوع", "settings"), ("🏠 القائمة", "menu")]
    if name == "money":
        await say(f"💰 الرصيد الوهمي: {s['balance']}\nنسبة الصفقة: {s['pct']}%\nأقصى صفقات مفتوحة: {s['maxopen']}\n"
                  f"العمولة: {s['fee']}%\nللحقيقي فقط: أقصى صفقة {s['maxorder']} | خسارة يومية {s['maxloss']}", [
            [("الرصيد", "ask:balance"), ("النسبة", "ask:pct")],
            [("عدد الصفقات", "ask:maxopen"), ("العمولة", "ask:fee")],
            [("أقصى صفقة", "ask:maxorder"), ("خسارة يومية", "ask:maxloss")],
            [("🗑 تصفير الوهمي", "reset?")], back])
    elif name == "exit":
        who = {"both": "الإشارة والبوت", "signal": "الإشارة (مع وقف حماية)", "bot": "البوت فقط"}[s["exit"]]
        await say(f"🎯 من يبيع: {who}\nهدف 1: {s['tp1r']}R | هدف 2: {s['tp2r']}R\nبيع النصف: {yes('half')}\nنقل الوقف للدخول: {yes('be')}\n(الأهداف تطبق على الصفقات الجديدة)", [
            [("🔁 من يبيع", "who")],
            [("هدف 1", "ask:tp1r"), ("هدف 2", "ask:tp2r")],
            [(f"بيع النصف {yes('half')}", "t:half"), (f"نقل الوقف {yes('be')}", "t:be")], back])
    else:
        await say(f"📡 المصدر: {s['source']}\nالفريم: {s['tf']}\nعملات الوضع الداخلي: {s['symbols']}", [
            [("🔁 داخلي / ويب هوك", "source")],
            [("1m", "tf:1min"), ("3m", "tf:3min"), ("5m", "tf:5min"), ("15m", "tf:15min")],
            [("العملات", "ask:symbols")], back])

async def coins():
    rows = await db.fetch("select symbol, sum(pnl) x, count(*) n from trades where closed is not null and live=$1 group by symbol order by x desc limit 20", await cfg("live") == "1")
    await say("🪙 الأداء لكل عملة\n" + ("\n".join(f"{'🟢' if r['x'] > 0 else '🔴'} {r['symbol']}: {r['x']:+.2f} ({r['n']})" for r in rows) or "لا توجد صفقات مقفولة"))

async def daily():
    while True:
        try:
            today = time.strftime("%Y-%m-%d", time.gmtime())
            last = await cfg("report_day")
            if last != today:
                if last:
                    live = await cfg("live") == "1"
                    r = await db.fetchrow("""select coalesce(sum(pnl),0) x, count(*) n, count(*) filter (where pnl>0) w from trades
                        where live=$1 and closed >= date_trunc('day', now()) - interval '1 day' and closed < date_trunc('day', now())""", live)
                    await say(f"🗓 تقرير أمس ({'حقيقي' if live else 'وهمي'})\nالنتيجة: {r['x']:+.2f}\nالصفقات: {r['n']} | الرابحة: {r['w']}")
                await setcfg("report_day", today)
        except Exception as e:
            print("daily", type(e).__name__)
        await asyncio.sleep(60)

async def button(d):
    global waiting
    waiting = None
    me = sys.modules[__name__]
    if d == "card":
        r = await tg("sendMessage", chat_id=CHAT, text=await balance.card(me))
        mid = r["result"]["message_id"]
        await setcfg("card", mid)
        await tg("unpinAllChatMessages", chat_id=CHAT)
        await tg("pinChatMessage", chat_id=CHAT, message_id=mid, disable_notification=True)
    elif d == "webhook":
        await webhook_info()
    elif d == "newsecret?":
        await say("الرابط القديم سيتوقف ويجب تحديث كل تنبيهاتك. متأكد؟", [[("نعم، غيّر", "newsecret"), ("إلغاء", "menu")]])
    elif d == "newsecret":
        await setcfg("secret", secrets.token_hex(16))
        await webhook_info()
    elif d == "cardoff":
        await setcfg("card", "")
        await tg("unpinAllChatMessages", chat_id=CHAT)
        await say("تم إيقاف التحديث المباشر")
    elif d == "ledger":
        await say(await balance.ledger(me))
    elif d == "today":
        await say(await balance.today(me))
    elif d == "real":
        await panel.panel(me)
    elif d.startswith("g:"):
        await grid.button(me, d)
    elif d.startswith("r:"):
        try:
            await panel.button(me, d)
        except Exception as e:
            await say(panel.explain(e))
    elif d == "live?":
        await say(f"⚠️ سيشتري بفلوس حقيقية، حتى {await cfg('maxorder')} USDT للصفقة. متأكد؟", [[("نعم، حقيقي", "live!"), ("إلغاء", "menu")]])
    elif d in ("live!", "paper"):
        await setcfg("live", "1" if d == "live!" and ex.enabled() else "0")
        await setcfg("running", "0")
        await say("تم تغيير الوضع. اضغط ▶️ تشغيل من القائمة")
    elif d == "livestats":
        await say(await stats(True))
    elif d == "panic":
        await setcfg("running", "0")
        for t in await db.fetch("select * from trades where live and closed is null"):
            warned.pop(t["id"], None)
            await sell(t["id"], 1, "بيع طارئ", await price(t["symbol"]))
        await say("البوت متوقف. تأكد من رصيدك في Bitget")
    elif d == "toggle":
        await setcfg("running", "0" if await cfg("running") == "1" else "1")
        await menu()
    elif d == "stats":
        await say(await stats())
    elif d == "open":
        rows = await db.fetch("select * from trades where closed is null")
        for t in rows:
            p = await price(t["symbol"])
            await say(f"{t['symbol']}\nدخول {t['entry']:g} | الآن {p:g} ({(p / t['entry'] - 1) * 100:+.2f}%)\nوقف {t['sl']:g} | هدف {t['tp2']:g}", [[("✂️ بيع النصف", f"half:{t['id']}"), ("❌ بيع الكل", f"close:{t['id']}")],
                [("🛡 الوقف للدخول", f"safe:{t['id']}"), ("🏠 القائمة", "menu")]])
        if not rows:
            await say("لا توجد صفقات مفتوحة")
    elif d == "history":
        rows = await db.fetch("select * from trades where closed is not null order by closed desc limit 10")
        await say("\n".join(f"{'✅' if t['pnl'] > 0 else '❌'} {t['symbol']} {t['pnl']:+.2f}" for t in rows) or "السجل فارغ")
    elif d == "settings":
        await settings()
    elif d.startswith("s:"):
        await section(d[2:])
    elif d == "coins":
        await coins()
    elif d.startswith("t:"):
        await setcfg(d[2:], "0" if await cfg(d[2:]) == "1" else "1")
        await section("exit")
    elif d == "who":
        order = ["both", "signal", "bot"]
        await setcfg("exit", order[(order.index(await cfg("exit")) + 1) % 3])
        await section("exit")
    elif d.startswith(("half:", "safe:")):
        t = await db.fetchrow("select * from trades where id=$1 and closed is null", int(d[5:]))
        if not t:
            return await say("الصفقة مقفولة")
        p = await price(t["symbol"])
        if d.startswith("half:"):
            if t["got1"]:
                return await say("تم الهدف الأول بالفعل، استخدم بيع الكل")
            await sell(t["id"], 0.5, "بيع يدوي للنصف", p, manual=True)
        elif p <= t["entry"]:
            await say("السعر تحت الدخول، لا يمكن نقل الوقف الآن")
        else:
            await db.execute("update trades set sl=entry where id=$1", t["id"])
            await say(f"🛡 تم نقل وقف {t['symbol']} لسعر الدخول")
    elif d.startswith("ask:"):
        waiting = d[4:]
        hint = {"balance": "الرصيد الوهمي (سيمسح كل الصفقات)", "pct": "نسبة الصفقة من 1 إلى 100", "symbols": "العملات مثل BTCUSDT,SOLUSDT", "fee": "العمولة % مثل 0.1", "maxorder": "أقصى صفقة حقيقية بالـ USDT", "maxloss": "أقصى خسارة يومية بالـ USDT", "maxopen": "أقصى عدد صفقات من 1 إلى 20", "tp1r": "الهدف الأول بالـ R مثل 1", "tp2r": "الهدف الثاني بالـ R مثل 2", "tz": "فرق التوقيت عن UTC مثل 2 أو 3"}
        await say("اكتب " + hint[waiting])
    elif d.startswith("tf:"):
        await setcfg("tf", d[3:])
        await section("signal")
    elif d == "source":
        await setcfg("source", "webhook" if await cfg("source") == "internal" else "internal")
        await section("signal")
    elif d == "reset?":
        await say("متأكد؟ سيتم مسح كل الصفقات", [[("نعم، امسح", "reset"), ("إلغاء", "menu")]])
    elif d == "reset":
        await db.execute("delete from trades where not live; delete from balance_log where not live")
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
    if k == "g:new":
        return await grid.create(sys.modules[__name__], text)
    if k and k.startswith("r:"):
        return await panel.text(sys.modules[__name__], text)
    if not k:
        return await menu()
    try:
        if k == "symbols":
            val = ",".join(s.strip().upper() for s in text.split(",") if s.strip())
            for s in val.split(","):
                await price(s)
        else:
            val = float(text)
            low, high = {"balance": (10, 1e9), "pct": (1, 100), "fee": (0, 5), "maxorder": (2, 100000), "maxloss": (1, 100000), "maxopen": (1, 20), "tp1r": (0.3, 5), "tp2r": (0.5, 10), "tz": (-12, 14)}[k]
            if not low <= val <= high:
                raise ValueError
    except Exception:
        return await say("قيمة غير صحيحة، حاول مرة أخرى")
    if k == "balance":
        await db.execute("delete from trades where not live; delete from balance_log where not live")
    await setcfg(k, val)
    if k == "tz":
        balance.TZ = val * 3600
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

async def chart_risk(sym):
    """Stop distance for a buy that arrives without levels (same rule as the indicator)."""
    tf = await cfg("tf")
    rows = await market(f"candles?symbol={sym}&granularity={tf}&limit=100")
    ms = int(tf.replace("min", "")) * 60000
    c = sorted([int(r[0]), *map(float, r[1:6])] for r in rows)
    c = [x for x in c if x[0] + ms <= time.time() * 1000]
    atr = sum(max(c[i][2] - c[i][3], abs(c[i][2] - c[i-1][4]), abs(c[i][3] - c[i-1][4])) for i in range(-14, 0)) / 14
    return min(max(c[-1][4] - (min(x[3] for x in c[-5:]) - 0.2 * atr), 0.8 * atr), 2.5 * atr)

def classify(d):
    msg = str(d.get("message", ""))
    if "الهدف الأول" in msg:
        return "half"
    if "الهدف الثاني" in msg or "الوقف" in msg:
        return "sell"
    if "شراء" in msg:
        return "buy"
    return str(d.get("action", "")).lower()

EXCHANGES = ("BINANCEUS", "BINANCE", "BYBIT", "BITGET", "OKX", "OKEX", "MEXC", "KUCOIN", "COINBASE", "GATEIO", "KRAKEN", "HTX", "HUOBI", "BINGX", "CRYPTO", "BITSTAMP", "BITFINEX")

def names(raw):
    """Possible Bitget symbols for a chart ticker, most literal first. Never guesses part of a coin name."""
    text = str(raw).upper().split(":")[-1].strip()
    text = re.sub(r"(\.P|[-_ ]?(PERP|SWAP|SPOT))$", "", text)
    text = re.sub(r"[^A-Z0-9]", "", text)
    out = [text]
    for x in EXCHANGES:
        for t in list(out):
            if t.startswith(x) and len(t) > len(x):
                out.append(t[len(x):])
    pairs = []
    for t in out:
        coin = re.sub(r"(USDT|USDC|USD)$", "", t)
        for sym in (t if t.endswith("USDT") else None, coin + "USDT" if coin else None):
            if sym and sym not in pairs:
                pairs.append(sym)
    return pairs

async def bitget_symbol(raw):
    listed = {t["symbol"] for t in await market("tickers")}
    for sym in names(raw):
        if sym in listed:
            return sym
    raise ValueError(f"العملة {raw} غير موجودة في Bitget Spot")

jobs = set()

async def hook(req):
    """Answers at once (chart sites time out quickly), then trades in the background."""
    if req.match_info["secret"] != await secret():
        print("hook: wrong secret")
        return web.Response(status=403)
    task = asyncio.create_task(handle(await req.text()))
    jobs.add(task)
    task.add_done_callback(jobs.discard)
    return web.json_response({"ok": True})

async def handle(body):
    try:
        try:
            d = json.loads(body)
        except ValueError:
            found = re.search(r"[A-Z0-9:/]+USDT", body)
            d = {"symbol": found.group(0) if found else "", "message": body}
        sym = await bitget_symbol(d.get("symbol", ""))
        if "شبكة" in str(d.get("message", "")):
            return await grid.signal(sys.modules[__name__], sym)
        action = classify(d)
        print("hook:", sym, action)
        if await cfg("running") != "1" or await cfg("source") != "webhook":
            await say(f"⚠️ وصلت إشارة {sym} ولم تنفذ: شغّل البوت واختر المصدر webhook")
            return web.json_response({"ok": False, "error": "disabled"}, status=409)
        if action == "buy":
            if "sl" in d:
                await open_trade(sym, float(d["sl"]), float(d["tp1"]), float(d["tp2"]))
            else:
                await open_trade(sym, risk=await chart_risk(sym))
        elif action in ("half", "sell") and await cfg("exit") != "bot":
            t = await db.fetchrow("select id from trades where symbol=$1 and closed is null", sym)
            if t:
                await sell(t["id"], 0.5 if action == "half" else 1, "إشارة المؤشر", await price(sym))
        elif action not in ("half", "sell"):
            raise ValueError("unknown action")
    except Exception as e:
        print("hook error:", type(e).__name__, e)
        await say(f"⚠️ وصلت إشارة ولم تنفذ\nالسبب: {type(e).__name__}: {str(e)[:200]}")
        return web.json_response({"ok": False}, status=400)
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
        alter table trades add column if not exists live bool default false;
        create table if not exists balance_log(id serial primary key, ts timestamptz default now(), live bool, equity float8, cash float8, reason text)""")
    await grid.init(sys.modules[__name__])
    http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45))
    balance.TZ = float(await cfg("tz")) * 3600
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="ok"))
    app.router.add_post("/webhook/{secret}", hook)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "8080"))).start()
    await asyncio.gather(telegram(), watch(), scan(), daily(), balance.loop(sys.modules[__name__]), grid.loop(sys.modules[__name__]))

asyncio.run(main())
