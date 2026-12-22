# بوت تداول وهمي (Bitget Spot)
1. أنشئ Repo خاص على GitHub وارفع هذه الملفات.
2. في Railway: New Project ← Deploy from GitHub، ثم أضف PostgreSQL.
3. في Variables ضع القيم الموجودة في .env.example (مفاتيح Bitget غير مطلوبة).
4. شغّل نسخة واحدة فقط، ثم أرسل /start للبوت.

## ويب هوك (اختياري)
اختر "ويب هوك" من الإعدادات. POST إلى:
`https://pumpgrok-production.up.railway.app/webhook/WEBHOOK_SECRET`

{"action":"buy","symbol":"BTCUSDT","sl":1,"tp1":2,"tp2":3}
{"action":"sell","symbol":"BTCUSDT"}

استبدل 1 و2 و3 بأسعار حقيقية.
