"""Real-account panel. Every order here needs a confirmation tap."""
import time, balance

BACK = [("🔴 لوحة الحقيقي", "real"), ("🏠 القائمة", "menu")]

async def wallet(bot):
    assets = await bot.ex.call(bot.http, "GET", "/api/v2/spot/account/assets")
    prices = {t["symbol"]: float(t["lastPr"] or 0) for t in await bot.market("tickers")}
    usdt, frozen, coins = 0.0, 0.0, []
    for a in assets:
        coin, free = a["coin"].upper(), float(a["available"])
        held = float(a.get("frozen") or 0) + float(a.get("locked") or 0)
        if coin == "USDT":
            usdt, frozen = free, held
            continue
        value = (free + held) * prices.get(coin + "USDT", 0)
        if value >= 1:
            coins.append((value, coin, free + held))
    return usdt, frozen, sorted(coins, reverse=True)

def explain(e):
    return f"❌ تعذر الاتصال بـ Bitget\n{e}\n\nراجع: المفتاح والسر وعبارة المرور، صلاحية Spot، تقييد IP، ونوع الحساب (Classic)."

async def panel(bot):
    if not bot.ex.enabled():
        return await bot.say("أضف في Railway: BITGET_API_KEY و BITGET_API_SECRET و BITGET_PASSPHRASE")
    on = await bot.cfg("live") == "1"
    run = await bot.cfg("running") == "1"
    try:
        usdt, frozen, coins = await wallet(bot)
    except Exception as e:
        return await bot.say(explain(e), [[("🔄 إعادة المحاولة", "real"), ("🏠 القائمة", "menu")]])
    r = await bot.db.fetchrow("""select coalesce(sum(pnl) filter (where closed is not null),0) total,
        coalesce(sum(pnl) filter (where closed >= date_trunc('day', now())),0) today,
        count(*) filter (where closed is null) opened from trades where live""")
    held = sum(c[0] for c in coins)
    await bot.say(f"🔴 لوحة الحساب الحقيقي\n{'✅ التداول الحقيقي مفعّل' if on else '⏸ الوضع الحالي وهمي'} | البوت {'يعمل' if run else 'متوقف'}\n\n"
        f"💼 قيمة المحفظة: {usdt + frozen + held:.2f} USDT\n💵 USDT متاح: {usdt:.2f}\n🔒 محجوز: {frozen:.2f}\n🪙 عملات: {held:.2f}\n\n"
        f"📅 ربح البوت اليوم: {r['today']:+.2f}\n📈 الإجمالي: {r['total']:+.2f}\n📂 صفقات مفتوحة: {r['opened']}\n"
        f"🛡 أقصى صفقة {await bot.cfg('maxorder')} | خسارة يومية {await bot.cfg('maxloss')}\n🕒 {balance.clock(time.time(), True)}", [
        [("🔄 تحديث", "real"), ("💰 محفظتي", "r:wallet")],
        [("🛒 شراء يدوي", "r:buy"), ("📂 صفقاتي", "r:trades")],
        [("📜 سجل Bitget", "r:orders"), ("📊 الأداء", "livestats")],
        [("أقصى صفقة", "ask:maxorder"), ("خسارة يومية", "ask:maxloss")],
        [("الرجوع للوهمي", "paper") if on else ("تشغيل الحقيقي", "live?"), ("⏯ تشغيل/إيقاف", "toggle")],
        [("📌 رصيد مباشر", "card"), ("🚨 بيع الكل", "r:panic?")],
        [("🏠 القائمة", "menu")]])

async def button(bot, d):
    if not bot.ex.enabled():
        return await panel(bot)
    cmd, _, arg = d[2:].partition(":")
    if cmd == "wallet":
        usdt, frozen, coins = await wallet(bot)
        text = f"💰 محفظتك\n\nUSDT: {usdt:.2f}" + "".join(f"\n{c}: {q:g} ≈ {v:.2f}" for v, c, q in coins[:20])
        await bot.say(text, [[(f"💸 بيع {c}", f"r:sell:{c}")] for v, c, q in coins[:8]] + [BACK])
    elif cmd == "sell":
        await bot.say(f"⚠️ بيع كل رصيدك المتاح من {arg} بسعر السوق (حقيقي)؟", [[("نعم، بع", f"r:dosell:{arg}"), ("إلغاء", "real")]])
    elif cmd == "dosell":
        sym = arg + "USDT"
        t = await bot.db.fetchrow("select id from trades where symbol=$1 and live and closed is null", sym)
        if t:
            return await bot.sell(t["id"], 1, "بيع يدوي", await bot.price(sym))
        _, digits = await bot.ex.info(bot.http, sym)
        amount = bot.ex.floor(await bot.ex.available(bot.http, arg), digits)
        if amount <= 0:
            return await bot.say("لا يوجد رصيد متاح", [BACK])
        await bot.ex.market_order(bot.http, sym, "sell", f"{amount:.{digits}f}")
        await bot.note(f"بيع يدوي {arg}", f"✅ تم بيع {amount:g} {arg}")
    elif cmd == "buy":
        if await bot.cfg("live") != "1":
            return await bot.say("فعّل التداول الحقيقي أولا", [BACK])
        bot.waiting = "r:sym"
        await bot.say("اكتب رمز العملة، مثل SOL", [BACK])
    elif cmd == "dobuy":
        sym, amount = arg.split(":")
        if await bot.cfg("live") == "1":
            await bot.open_trade(sym, risk=await bot.chart_risk(sym), usdt=float(amount))
    elif cmd == "trades":
        rows = await bot.db.fetch("select * from trades where live and closed is null order by id")
        for t in rows:
            p = await bot.price(t["symbol"])
            await bot.say(f"🔴 {t['symbol']}\nدخول {t['entry']:g} | الآن {p:g} ({(p / t['entry'] - 1) * 100:+.2f}%)\n"
                          f"القيمة {p * t['left_qty']:.2f}\nوقف {t['sl']:g} | هدف {t['tp2']:g}",
                          [[("✂️ النصف", f"half:{t['id']}"), ("❌ الكل", f"close:{t['id']}")], [("🛡 الوقف للدخول", f"safe:{t['id']}")], BACK])
        if not rows:
            await bot.say("لا توجد صفقات حقيقية مفتوحة", [BACK])
    elif cmd == "orders":
        rows = await bot.ex.call(bot.http, "GET", "/api/v2/spot/trade/history-orders?limit=15")
        lines = [f"{balance.clock(int(o['cTime']) / 1000)} {'🟢 شراء' if o['side'] == 'buy' else '🔴 بيع'} {o['symbol']} {float(o.get('quoteVolume') or 0):.2f} @ {float(o.get('priceAvg') or 0):g}" for o in rows]
        await bot.say("📜 آخر أوامر حسابك\n\n" + ("\n".join(lines) or "لا توجد أوامر"), [BACK])
    elif cmd == "panic?":
        await bot.say("⚠️ بيع كل صفقات البوت الحقيقية وإيقافه؟", [[("نعم، بع الكل", "panic"), ("إلغاء", "real")]])

async def text(bot, value):
    value = value.strip().upper().replace("/", "")
    if bot.waiting == "r:sym":
        sym = value if value.endswith("USDT") else value + "USDT"
        try:
            p = await bot.price(sym)
        except Exception:
            return await bot.say("العملة غير موجودة، اكتبها مرة أخرى", [BACK])
        bot.waiting = "r:amt:" + sym
        return await bot.say(f"{sym} سعرها {p:g}\nاكتب المبلغ بالـ USDT (حد الصفقة {await bot.cfg('maxorder')})", [BACK])
    sym = bot.waiting.split(":")[2]
    try:
        amount = float(value)
        if not 2 <= amount <= float(await bot.cfg("maxorder")):
            raise ValueError
    except ValueError:
        return await bot.say("مبلغ غير صحيح، من 2 حتى حد الصفقة", [BACK])
    bot.waiting = None
    await bot.say(f"⚠️ شراء حقيقي {sym} بـ {amount:.2f} USDT؟\nسيتابع البوت الوقف والأهداف.", [[("✅ تأكيد", f"r:dobuy:{sym}:{amount}"), ("إلغاء", "real")]])
