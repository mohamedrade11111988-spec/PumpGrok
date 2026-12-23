"""Bitget Classic-account Spot (API v2). Keys come from Railway variables only."""
import asyncio, base64, hashlib, hmac, json, math, os, time, uuid

HOST = "https://api.bitget.com"
KEYS = ("BITGET_API_KEY", "BITGET_API_SECRET", "BITGET_PASSPHRASE")

def enabled():
    return os.getenv("LIVE_ENABLED", "").lower() == "yes" and all(os.getenv(k) for k in KEYS)

async def call(http, method, path, body=None):
    raw = json.dumps(body) if body else ""
    ts = str(int(time.time() * 1000))
    key, secret, phrase = (os.environ[k].strip() for k in KEYS)
    sign = base64.b64encode(hmac.new(secret.encode(), (ts + method + path + raw).encode(), hashlib.sha256).digest()).decode()
    head = {"ACCESS-KEY": key, "ACCESS-SIGN": sign, "ACCESS-TIMESTAMP": ts, "ACCESS-PASSPHRASE": phrase, "Content-Type": "application/json"}
    async with http.request(method, HOST + path, data=raw or None, headers=head) as r:
        j = await r.json(content_type=None)
    if j.get("code") != "00000":
        raise ValueError(f"Bitget {j.get('code')}: {j.get('msg')}")
    return j["data"]

async def available(http, coin):
    data = await call(http, "GET", f"/api/v2/spot/account/assets?coin={coin}")
    return float(data[0]["available"]) if data else 0.0

async def info(http, sym):
    async with http.get(f"{HOST}/api/v2/spot/public/symbols?symbol={sym}") as r:
        d = (await r.json())["data"][0]
    return d["baseCoin"], int(d["quantityPrecision"])

def floor(x, digits):
    return math.floor(x * 10 ** digits) / 10 ** digits

class Unknown(Exception):
    """The order may or may not have executed."""

async def market_order(http, sym, side, size):
    """size: USDT for a buy, coin quantity for a sell. Returns after a final status."""
    oid = uuid.uuid4().hex
    error = None
    try:
        await call(http, "POST", "/api/v2/spot/trade/place-order",
                   dict(symbol=sym, side=side, orderType="market", force="gtc", size=size, clientOid=oid))
    except ValueError:
        raise
    except Exception as e:
        error = e
    for _ in range(15):
        await asyncio.sleep(1)
        try:
            data = await call(http, "GET", f"/api/v2/spot/trade/orderInfo?clientOid={oid}")
        except Exception:
            continue
        if data and data[0]["status"] in ("filled", "cancelled"):
            if float(data[0].get("baseVolume") or 0) > 0:
                return
            raise ValueError("order cancelled")
    raise Unknown(f"{side} {sym}: {type(error).__name__ if error else 'no final status'}")
