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


## صيغ Webhook المدعومة

شراء (يجب إرسال مستويات سعرية رقمية):
```json
{"action":"buy","symbol":"BTCUSDT","sl":90000,"tp1":92000,"tp2":94000}
```

خروج كامل، أوامر `sell` و`exit` و`close` مدعومة:
```json
{"action":"exit","symbol":"BTCUSDT"}
```

بيع نصف الكمية عند الهدف الأول، ثم إغلاق المتبقي عند الهدف الثاني:
```json
{"action":"tp1","symbol":"BTCUSDT"}
```
```json
{"action":"tp2","symbol":"BTCUSDT"}
```

يقبل `alert` فقط إذا احتوى `message` أو `text` على اتجاه واضح مثل `BUY` أو `EXIT`. لا يتم تخمين الاتجاه من تنبيه عام.

ملاحظة: هذا المشروع ينفذ تداولًا ورقيًا فقط ولا يرسل أوامر شراء/بيع حقيقية إلى Bitget.
