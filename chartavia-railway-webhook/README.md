# Chartavia Webhook for Railway

## What it does
- Receives Chartavia POST requests at `/webhook`
- Shows the latest 100 received alerts on the home page
- Health check: `/health`

## Deploy
1. Upload these files to a GitHub repository.
2. In Railway, create a new project and choose **Deploy from GitHub repo**.
3. Select this repository and deploy.
4. In the Railway service, open **Settings → Networking → Generate Domain**.
5. (Recommended) In **Variables**, add `WEBHOOK_SECRET` with a long random value, then redeploy.
6. Your Chartavia webhook URL is:
   `https://YOUR-RAILWAY-DOMAIN/webhook?key=YOUR-WEBHOOK-SECRET`
   If you did not set `WEBHOOK_SECRET`, use `https://YOUR-RAILWAY-DOMAIN/webhook`.

## Chartavia
Paste the webhook URL into the Webhook URL field when creating the alert.
Use an alert message such as `{"signal":"BUY","symbol":"BTCUSDT","timeframe":"15m"}` if Chartavia lets you set a custom message.

## Notes
- This starter keeps alerts in memory only. They disappear when the service restarts or redeploys.
- Do not put exchange API keys, passwords, or other private credentials in alert messages.
- The webhook endpoint accepts POST requests. The dashboard is read-only.
