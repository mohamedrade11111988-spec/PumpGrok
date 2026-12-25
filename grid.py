"""Spot grid (paper only). The range follows price up, and after a breakdown moves on the rebound."""
import asyncio

BACK = [("🕸 الشبكة", "g:list"), ("🏠 القائمة", "menu")]

def decide(g, lots, p, fee):
    """Pure logic. g: dict of the grid, lots: open lots. Returns actions."""
    s, n = g["gap"] / 100, g["n"]
    acts = [("sell", l) for l in lots if p >= l["target"]]
    keep = [l for l in lots if p < l["target"]]
    result = g["realized"] + sum((p - l["buy"]) * l["qty"] - p * l["qty"] * fee for l in keep)
    if result <= -g["usdt"] * n * g["stop"] / 100:
        return [("stop", None)]
    auto = not g["chart"]
    if p < g["center"] * (1 - s * (n + 1)):
        g["low"] = min(g["low"] or p, p)
    if g["low"]:
        g["low"] = min(g["low"], p)
        if auto and p >= g["low"] * (1 + s):
            return acts + [("move", p)]
        return acts
    if auto and not keep and p >= g["center"] * (1 + s):
        return acts + [("move", p)]
    used = sum(l["buy"] * l["qty"] for l in keep)
    if used + g["usdt"] <= g["usdt"] * n * 1.001:
        for i in range(1, n + 1):
            if p <= g["center"] * (1 - s * i) and all(l["level"] != i for l in keep):
                acts.append(("buy", i))
                break
    return acts

async def init(bot):
    await bot.db.execute("""create table if not exists grids(symbol text primary key, center float8, gap float8, n int, usdt float8,
        active bool default true, low float8 default 0, realized float8 default 0, deals int default 0,
        cut bool default false, chart bool default false, stop float8 default 10);
        create table if not exists lots(id serial primary key, symbol text, level int, buy float8, qty float8, target float8)""")

async def close_lot(bot, sym, l, p, fee):
    pnl = (p - l["buy"]) * l["qty"] - p * l["qty"] * fee
    await bot.db.execute("update grids set realized=realized+$2, deals=deals+1 where symbol=$1", sym, pnl)
    await bot.db.execute("delete from lots where id=$1", l["id"])
    return pnl

async def move(bot, sym, p):
    g = await bot.db.fetchrow("select * from grids where symbol=$1", sym)
    if not g:
        return
    fee, loss = float(await bot.cfg("fee")) / 100, 0.0
    for l in await bot.db.fetch("select * from lots where symbol=$1", sym):
        if g["cut"]:
            loss += await close_lot(bot, sym, l, p, fee)
        else:
            await bot.db.execute("update lots set level=0 where id=$1", l["id"])
    await bot.db.execute("update grids set center=$2, low=0 where symbol=$1", sym, p)
    await bot.say(f"↕️ {sym}: انتقلت الشبكة، المركز {p:g}" + (f"\nبيع القديم: {loss:+.2f}" if loss else ""), [BACK])

async def close_all(bot, sym, why):
    fee, p = float(await bot.cfg("fee")) / 100, await bot.price(sym)
    for l in await bot.db.fetch("select * from lots where symbol=$1", sym):
        await close_lot(bot, sym, l, p, fee)
    await bot.db.execute("update grids set active=false where symbol=$1", sym)
    await bot.say(f"🛑 {sym}: {why}، تم بيع كل الشبكة وإيقافها", [BACK])

async def step(bot, row):
    sym, g = row["symbol"], dict(row)
    fee, p = float(await bot.cfg("fee")) / 100, await bot.price(sym)
    lots = await bot.db.fetch("select * from lots where symbol=$1", sym)
    for act, x in decide(g, lots, p, fee):
        if act == "stop":
            return await close_all(bot, sym, "وصلت حد الخسارة")
        if act == "move":
            await move(bot, sym, x)
            return
        if act == "sell":
            pnl = await close_lot(bot, sym, x, p, fee)
            await bot.say(f"✅ {sym} بيع شبكة @ {p:g} ({pnl:+.2f})", [BACK])
        else:
            qty = g["usdt"] / p
            await bot.db.execute("insert into lots(symbol,level,buy,qty,target) values($1,$2,$3,$4,$5)", sym, x, p, qty, p * (1 + g["gap"] / 100))
            await bot.db.execute("update grids set realized=realized-$2 where symbol=$1", sym, g["usdt"] * fee)
            await bot.say(f"🟦 {sym} شراء مستوى {x} @ {p:g}", [BACK])
    await bot.db.execute("update grids set low=$2 where symbol=$1", sym, g["low"])

lock = asyncio.Lock()

async def loop(bot):
    while True:
        try:
            for row in await bot.db.fetch("select symbol from grids where active"):
                async with lock:
                    g = await bot.db.fetchrow("select * from grids where symbol=$1 and active", row["symbol"])
                    if g:
                        await step(bot, g)
        except Exception as e:
            print("grid", type(e).__name__, e)
        await asyncio.sleep(5)

async def show(bot):
    rows = await bot.db.fetch("select * from grids order by symbol")
    await bot.say("🕸 الشبكات (وهمي)" + ("" if rows else "\nلا توجد شبكات"), [[("➕ شبكة جديدة", "g:new")]] + [
        [(f"{'🟢' if g['active'] else '⏸'} {g['symbol']}", f"g:view:{g['symbol']}")] for g in rows] + [[("🏠 القائمة", "menu")]])

async def view(bot, sym):
    g = await bot.db.fetchrow("select * from grids where symbol=$1", sym)
    if not g:
        return await show(bot)
    lots = await bot.db.fetch("select * from lots where symbol=$1", sym)
    p, fee = await bot.price(sym), float(await bot.cfg("fee")) / 100
    floating = sum((p - l["buy"]) * l["qty"] - p * l["qty"] * fee for l in lots)
    s = g["gap"] / 100
    await bot.say(f"🕸 {sym} {'تعمل' if g['active'] else 'متوقفة'}\nالسعر {p:g} | المركز {g['center']:g}\n"
        f"النطاق {g['center'] * (1 - s * g['n']):g} - {g['center'] * (1 + s):g}\nالمسافة {g['gap']:g}% × {g['n']} | {g['usdt']:g} USDT للمستوى\n"
        f"مفتوح: {len(lots)} | صفقات مغلقة: {g['deals']}\nمحقق: {g['realized']:+.2f} | عائم: {floating:+.2f}\nالإجمالي: {g['realized'] + floating:+.2f}\nحد الخسارة {g['stop']:g}%", [
        [("⏸ إيقاف" if g["active"] else "▶️ تشغيل", f"g:toggle:{sym}"), ("↕️ انقل الآن", f"g:move:{sym}")],
        [(f"القديم: {'يباع' if g['cut'] else 'يُحتفظ'}", f"g:cut:{sym}"), (f"النقل: {'الشارت' if g['chart'] else 'البوت'}", f"g:chart:{sym}")],
        [("❌ بيع الكل وإيقاف", f"g:close:{sym}"), ("🗑 حذف", f"g:del:{sym}")], BACK])

async def button(bot, d):
    cmd, _, sym = d[2:].partition(":")
    if cmd == "list":
        return await show(bot)
    if cmd == "new":
        bot.waiting = "g:new"
        return await bot.say("اكتب: العملة المسافة% عدد_المستويات مبلغ_المستوى\nمثال: SOL 1 5 20", [BACK])
    async with lock:
        if cmd in ("toggle", "cut", "chart"):
            col = "active" if cmd == "toggle" else cmd
            await bot.db.execute(f"update grids set {col}=not {col} where symbol=$1", sym)
        elif cmd == "move":
            await move(bot, sym, await bot.price(sym))
        elif cmd == "close":
            await close_all(bot, sym, "إغلاق يدوي")
        elif cmd == "del":
            if await bot.db.fetchval("select count(*) from lots where symbol=$1", sym):
                return await bot.say("بع الكل أولا", [BACK])
            await bot.db.execute("delete from grids where symbol=$1", sym)
    await view(bot, sym)

async def create(bot, text):
    try:
        name, gap, n, usdt = text.split()
        sym = await bot.bitget_symbol(name)
        gap, n, usdt = float(gap), int(n), float(usdt)
        if not (0.4 <= gap <= 20 and 1 <= n <= 20 and 2 <= usdt <= 100000):
            raise ValueError
    except Exception:
        return await bot.say("غير صحيح. مثال: SOL 1 5 20 (المسافة من 0.4%)", [BACK])
    bot.waiting = None
    if await bot.db.fetchval("select 1 from grids where symbol=$1", sym):
        return await bot.say("توجد شبكة لهذه العملة", [BACK])
    await bot.db.execute("insert into grids(symbol,center,gap,n,usdt) values($1,$2,$3,$4,$5)", sym, await bot.price(sym), gap, n, usdt)
    await view(bot, sym)

async def signal(bot, sym):
    async with lock:
        g = await bot.db.fetchrow("select * from grids where symbol=$1 and active and chart", sym)
        if g:
            await move(bot, sym, await bot.price(sym))
