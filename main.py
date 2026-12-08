import os
import csv
import logging
import threading
from datetime import datetime

import jdatetime
from pytz import timezone
from flask import Flask
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# =========================
# تنظیمات
# =========================

TOKEN = os.environ.get("BOT_TOKEN")

# آیدی عددی کانال پرایوت، مثل: -1002846725494
CHANNEL_ID = int(os.environ.get("CHANNEL_ID"))

# متنی که پایین پیام کانال نمایش داده می‌شود (لینک یا اسم کانال)
CHANNEL_LINK = os.environ.get("CHANNEL_LINK", "")

ADMINS = [
    int(x)
    for x in os.environ.get("ADMINS", "").split(",")
    if x.strip()
]

TZ = os.environ.get("TIMEZONE", "Asia/Tehran")

DATA_FILE = "prices.csv"

# تبدیل مثقال به گرم
MESGHAL_TO_GRAM = 4.3318

state = {}

weekday_map = {
    "Saturday": "شنبه",
    "Sunday": "یک‌شنبه",
    "Monday": "دوشنبه",
    "Tuesday": "سه‌شنبه",
    "Wednesday": "چهارشنبه",
    "Thursday": "پنج‌شنبه",
    "Friday": "جمعه",
}


# =========================
# منوی اصلی
# =========================

async def send_main_menu(update_or_query, context):
    keyboard = [
        [InlineKeyboardButton("✅ ثبت قیمت جدید", callback_data="start_price")]
    ]
    markup = InlineKeyboardMarkup(keyboard)

    if isinstance(update_or_query, Update):
        await update_or_query.message.reply_text(
            "می‌خوای چیکار کنی؟", reply_markup=markup
        )
    else:
        await update_or_query.edit_message_text(
            "می‌خوای چیکار کنی؟", reply_markup=markup
        )


# =========================
# /start
# =========================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if user_id not in ADMINS:
        await update.message.reply_text("⛔ فقط ادمین‌ها به ربات دسترسی دارند.")
        return

    await send_main_menu(update, context)


# =========================
# پیام‌های متنی
# =========================

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if user_id not in ADMINS:
        return

    if user_id not in state or state[user_id].get("step") not in ["buy", "sell"]:
        return

    text = update.message.text.replace(",", "")

    if not text.isdigit():
        await update.message.reply_text("❗ لطفاً فقط عدد وارد کنید.")
        return

    value = int(text)

    # -------------------------
    # قیمت خرید
    # -------------------------

    if state[user_id]["step"] == "buy":
        state[user_id]["buy_price"] = value
        state[user_id]["step"] = "sell"
        await update.message.reply_text("قیمت فروش مثقال رو وارد کن:")
        return

    # -------------------------
    # قیمت فروش
    # -------------------------

    buy = state[user_id]["buy_price"]
    sell = value

    if sell < buy:
        await update.message.reply_text(
            "❗ قیمت فروش نباید کمتر از قیمت خرید باشد. قیمت فروش را دوباره وارد کنید."
        )
        return

    state[user_id]["sell_price"] = sell

    buy_gram = int(buy / MESGHAL_TO_GRAM)
    sell_gram = int(sell / MESGHAL_TO_GRAM)

    tehran_now = datetime.now(timezone(TZ))
    jdate = jdatetime.date.fromgregorian(date=tehran_now.date())
    fa_day = weekday_map.get(jdate.strftime("%A"), "")
    date_str = jdate.strftime("%Y/%m/%d")

    msg = f"""📅 {fa_day} {date_str}
💰 آبشده نقدی ⬇️
◀️ هر مثقال:
🟢 فروش ما به شما : {sell:,}
🔴 خرید ما از شما : {buy:,}

◀️ هر گرم:
🟢 فروش ما به شما : {sell_gram:,}
🔴 خرید ما از شما : {buy_gram:,}

📞 جهت انجام معاملات لطفا تماس بگیرید:
09133650701 - 03132239231
📢 {CHANNEL_LINK}
"""

    state[user_id]["preview"] = msg
    state[user_id]["step"] = "confirm"

    keyboard = [
        [InlineKeyboardButton("📤 ارسال به کانال", callback_data="send_confirm")],
        [InlineKeyboardButton("❌ لغو", callback_data="cancel")],
    ]

    await update.message.reply_text(
        "👀 پیش‌نمایش پیام کانال:\n\n" + msg + "\n— — — — —\nارسال کنم؟",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


# =========================
# هندلر دکمه‌ها
# =========================

async def handle_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id

    if user_id not in ADMINS:
        await query.answer("⛔ دسترسی ندارید.", show_alert=True)
        return

    await query.answer()

    # -------------------------
    # ثبت قیمت جدید
    # -------------------------

    if query.data == "start_price":
        state[user_id] = {"step": "buy"}
        await query.edit_message_text("قیمت خرید مثقال رو وارد کن:")

    # -------------------------
    # ارسال به کانال
    # -------------------------

    elif query.data == "send_confirm":
        user_state = state.get(user_id)

        if not user_state or user_state.get("step") != "confirm":
            await query.edit_message_text(
                "⚠️ اطلاعات منقضی شده. دوباره از /start شروع کن."
            )
            return

        try:
            await context.bot.send_message(
                chat_id=CHANNEL_ID,
                text=user_state["preview"],
            )
        except Exception as e:
            logger.exception("Failed to send to channel")
            await query.edit_message_text(f"❌ ارسال به کانال ناموفق بود:\n{e}")
            return

        try:
            with open(DATA_FILE, "a", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow([
                    datetime.now(timezone(TZ)),
                    user_state["buy_price"],
                    user_state["sell_price"],
                    user_id,
                ])
        except Exception:
            logger.exception("Failed to write CSV")

        state.pop(user_id, None)
        await query.edit_message_text("✅ قیمت ارسال شد.")

    # -------------------------
    # لغو
    # -------------------------

    elif query.data == "cancel":
        state.pop(user_id, None)
        await query.edit_message_text("❌ عملیات لغو شد.")


# =========================
# هندلر خطاهای کلی
# =========================

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled error", exc_info=context.error)


# =========================
# Telegram Application
# =========================

app = ApplicationBuilder().token(TOKEN).build()

app.add_handler(CommandHandler("start", start))
app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
app.add_handler(CallbackQueryHandler(handle_buttons))
app.add_error_handler(error_handler)


# =========================
# Flask برای Render / UptimeRobot
# =========================

flask_app = Flask(__name__)


@flask_app.route("/")
def home():
    return "Bot is running", 200


@flask_app.route("/health")
def health():
    return "OK", 200


def run_flask():
    port = int(os.environ.get("PORT", 8080))
    flask_app.run(host="0.0.0.0", port=port)


# =========================
# اجرای Flask + Telegram
# =========================

if __name__ == "__main__":
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()

    app.run_polling()
