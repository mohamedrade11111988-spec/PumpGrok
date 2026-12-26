# Bitget Spot Trading Bot: Paper + Live

This project preserves the original Telegram bot, PostgreSQL settings/trade history, internal signal scanner, market-data network calls, and webhook endpoint. It supports two Spot-only execution modes:

- **Paper (default):** uses live Bitget market prices but never submits exchange orders.
- **Live:** submits market Spot orders to Bitget using the authenticated API. Existing trades retain the mode in which they were opened, even after switching the global mode.

## Deploy
1. Upload all six project files to the root of a private GitHub repository.
2. Deploy from GitHub on Railway and add a PostgreSQL service.
3. Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DATABASE_URL`, and a strong `WEBHOOK_SECRET` in Railway Variables.
4. Keep one running replica of the bot because Telegram polling and the scanner are single-instance workers.
5. Deploy. Database migrations add the `mode` and `buy_order_id` columns without deleting existing trade history.

## Enable Live Spot
1. Create a Bitget API key with **Spot read/trade** permissions only. Do not enable withdrawals or transfers. Use IP restrictions where available.
2. Add `BITGET_API_KEY`, `BITGET_API_SECRET`, and `BITGET_API_PASSPHRASE` to Railway Variables. Never put credentials in Telegram messages, webhook payloads, GitHub, or this chat.
3. Start in Paper mode. Test Telegram controls, signal source, symbols, and webhook first.
4. In Telegram open **Settings** or the main menu and choose **Paper / Live mode**. The bot checks that the credentials work and reads available USDT before allowing Live mode.
5. Switching back to Paper affects new trades only. Open trades keep their own Paper/Live mode and are managed accordingly.

## Risk and execution notes
- Live orders are real market orders on Bitget Spot. Market-buy `size` is quote currency (USDT); market-sell `size` is base currency, as specified by Bitget's Spot API.
- The bot confirms the order through Bitget order info before recording the fill. Exchange execution price and configured fee estimates may differ; the PnL shown is an estimate, not an exchange statement.
- Stop loss and take-profit monitoring is performed by this bot's worker, not guaranteed exchange-hosted stop orders. If Railway is offline, the bot cannot monitor those levels. Do not rely on this as a guaranteed stop-loss system.
- Use small amounts first. Check Bitget's order history and account balances after each test.

## Webhook
Select `webhook` as the signal source in Settings. Send POST requests to:

`https://YOUR-RAILWAY-DOMAIN/webhook/WEBHOOK_SECRET`

Buy:

```json
{"action":"buy","symbol":"BTCUSDT","sl":60000,"tp1":62000,"tp2":64000}
```

Exit:

```json
{"action":"exit","symbol":"BTCUSDT"}
```

TP1 partial exit:

```json
{"action":"tp1","symbol":"BTCUSDT"}
```

`symbol` may also be supplied as `ticker`, `pair`, or `market`. `alert` is notification-only and does not close a position.
