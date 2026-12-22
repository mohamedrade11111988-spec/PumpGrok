# بوت تداول وهمي (Bitget Spot)
1. أنشئ Repo خاص على GitHub وارفع هذه الملفات.
2. في Railway: New Project ← Deploy from GitHub، ثم أضف PostgreSQL.
3. في Variables ضع القيم الموجودة في .env.example (مفاتيح Bitget غير مطلوبة).
4. شغّل نسخة واحدة فقط، ثم أرسل /start للبوت.

## تنبيهات شارتاڤيا
من البوت: المصدر webhook، ثم تشغيل.

رابط الويب هوك:
`https://pumpgrok-production-5fdce87f.up.railway.app/webhook/WEBHOOK_SECRET`

رسالة التنبيه:

    {"symbol":"{{ticker}}","message":"{{message}}"}
