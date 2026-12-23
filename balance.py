"""Live balance: snapshot, ledger, pinned card and today's curve."""
import os, time

TZ = float(os.getenv("TZ_OFFSET", "2")) * 3600

def clock(ts, sec=False):
    return time.strftime("%H:%M:%S" if sec else "%H:%M", time.gmtime(ts + TZ))

async def snapshot(bot):
    live = await bot.cfg("live") == "1"
    rows = await bot.db.fetch("select * from trades where closed is null and live=$1 order by id", live)
    cash = await bot.ex.available(bot.http, "USDT") if live else (await bot.account())[1]
    held, lines = 0.0, []
    for t in rows:
        p = await bot.price(t["symbol"])
        value, move = p * t["left_qty"], (p / t["entry"] - 1) * 100
        held += value
        lines.append(f"{'🟢' if move >= 0 else '🔴'} {t['symbol']}  {value:.2f}  ({move:+.2f}%)")
    return live, cash, held, lines

async def day_start(bot, live, now):
    v = await bot.db.fetchval("select equity from balance_log where live=$1 and ts >= date_trunc('day', now()) order by id limit 1", live)
    return now if v is None else v

async def record(bot, reason):
    """Saves a movement and returns a one-line summary of it."""
    live, cash, held, _ = await snapshot(bot)
    total = cash + held
    last = await bot.db.fetchval("select equity from balance_log where live=$1 order by id desc limit 1", live)
    await bot.db.execute("insert into balance_log(live,equity,cash,reason) values($1,$2,$3,$4)", live, total, cash, reason)
    change = "" if last is None else f" ({total - last:+.2f})"
    return f"💼 رصيدك: {total:.2f} USDT{change}\n💵 المتاح: {cash:.2f}"

async def card(bot):
    live, cash, held, lines = await snapshot(bot)
    total = cash + held
    start = await day_start(bot, live, total)
    diff = total - start
    pct = diff / start * 100 if start else 0
    return (f"{'🔴 رصيد حقيقي' if live else '🟢 رصيد وهمي'} — مباشر\n\n"
            f"💼 الإجمالي: {total:.2f} USDT\n"
            f"{'📈' if diff >= 0 else '📉'} اليوم: {diff:+.2f} ({pct:+.2f}%)\n\n"
            f"💵 المتاح: {cash:.2f}\n🪙 في الصفقات: {held:.2f}\n"
            + ("\n" + "\n".join(lines[:15]) + "\n" if lines else "\nلا توجد صفقات مفتوحة\n")
            + f"\n🕒 آخر تحديث {clock(time.time(), True)}")

async def ledger(bot):
    live = await bot.cfg("live") == "1"
    rows = await bot.db.fetch("select * from balance_log where live=$1 and reason<>'auto' order by id desc limit 15", live)
    return "📒 حركة الرصيد (الأحدث أولا)\n\n" + ("\n".join(f"{clock(r['ts'].timestamp())} | {r['equity']:.2f} | {r['reason']}" for r in rows) or "لا توجد حركات بعد")

async def today(bot):
    live, cash, held, _ = await snapshot(bot)
    rows = await bot.db.fetch("select equity from balance_log where live=$1 and ts >= date_trunc('day', now()) order by id", live)
    values = [r["equity"] for r in rows] + [cash + held]
    low, high = min(values), max(values)
    peak, drop = values[0], 0
    for v in values:
        peak = max(peak, v)
        drop = max(drop, peak - v)
    points = [values[i * len(values) // 24] for i in range(24)] if len(values) > 24 else values
    bars = "".join("▁▂▃▄▅▆▇█"[int((v - low) / (high - low) * 7)] if high > low else "▄" for v in points)
    return (f"📈 رصيد اليوم\n\n{bars}\n\nالبداية: {values[0]:.2f}\nالآن: {values[-1]:.2f}\n"
            f"أعلى: {high:.2f}\nأقل: {low:.2f}\nأكبر تراجع: {drop:.2f}")

async def loop(bot):
    saved = 0
    while True:
        try:
            if time.time() - saved >= 300:
                await record(bot, "auto")
                saved = time.time()
            mid = await bot.cfg("card")
            if mid:
                await bot.tg("editMessageText", chat_id=bot.CHAT, message_id=int(mid), text=await card(bot),
                             reply_markup=bot.kb([[("📒 الحركة", "ledger"), ("📈 اليوم", "today")], [("🏠 القائمة", "menu"), ("⏹ إيقاف التحديث", "cardoff")]]))
        except Exception as e:
            print("balance", type(e).__name__)
        await bot.asyncio.sleep(10)
