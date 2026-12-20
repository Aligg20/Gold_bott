import os
import re
import csv
import time
import asyncio
import logging
import threading
import html as htmllib
from datetime import datetime

import requests
import jdatetime
from pytz import timezone
from flask import Flask
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest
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

# ---- خواندن خودکار از کانال مبدأ ----
SOURCE_URL = os.environ.get("SOURCE_URL", "https://t.me/s/dntala")
AUTO_INTERVAL = int(os.environ.get("AUTO_INTERVAL", 120))  # ثانیه
# مبلغی که از قیمت مبدأ کم می‌شود تا «خرید ما از شما» به دست بیاید (تومان)
BUY_DISCOUNT = int(os.environ.get("BUY_DISCOUNT", 300000))

# مبلغ کسر فعلی؛ از دکمه‌های ربات قابل تغییر است و با ری‌استارت به BUY_DISCOUNT برمی‌گردد
settings = {"discount": BUY_DISCOUNT}


def current_discount() -> int:
    return settings["discount"]


# قیمت‌های قابل انتخاب: شمارهٔ محصول در سایت -> نام روی دکمه
PRODUCT_NAMES = {
    1: "نقدی",
    2: os.environ.get("PRODUCT2_NAME", "مظنه حواله"),
}

# تیتر پیام کانال برای هر قیمت
PRODUCT_TITLES = {
    1: "آبشده نقدی",
    2: os.environ.get("PRODUCT2_TITLE", "آبشده"),
}


def product_title(product_id: int) -> str:
    return PRODUCT_TITLES.get(product_id, "آبشده")


# آخرین قیمت ارسال‌شده (برای نشان‌دادن 🔺/🔻 نسبت به پیام قبلی)
last_posted = {"date": None, "sell": None, "buy": None}


def get_prev():
    today = datetime.now(timezone(TZ)).date()
    if last_posted["date"] != today:
        return None, None
    return last_posted["sell"], last_posted["buy"]


def set_last_posted(buy: int, sell: int):
    last_posted.update(
        date=datetime.now(timezone(TZ)).date(),
        sell=sell,
        buy=buy,
    )


def change_arrow(now: int, prev) -> str:
    if prev is None or now == prev:
        return ""
    diff = abs(now - prev)
    return f" 🔺 {diff:,}" if now > prev else f" 🔻 {diff:,}"
# منبع قیمت: "site" (سایت لاگین‌دار، پیش‌فرض) یا "channel" (کانال تلگرام مبدأ)
PRICE_SOURCE = os.environ.get("PRICE_SOURCE", "site")
# ساعتی که ارسال خودکار هر روز، در هر حالتی، متوقف می‌شود (به وقت تهران)
STOP_HOUR = int(os.environ.get("STOP_HOUR", 19))

# پیامی که ساعت توقف، قبل از بسته‌شدن ارسال خودکار روی کانال گذاشته می‌شود
CLOSING_ANNOUNCEMENT = """📢 اطلاعیه
از ساعت ۷ شب به بعد، مظنه در کانال اعلام نخواهد شد.
📞 جهت دریافت مظنه و قیمت، لطفاً به‌صورت تلفنی تماس بگیرید.
با تشکر از همراهی شما 🙏
شماره تماس معاملات : 09133650701
"""

# وضعیت ارسال خودکار (هر بار ری‌استارت سرویس، خاموش شروع می‌شود)
auto_state = {
    "enabled": False,
    "last_post": 0.0,
    "failed": False,
    "product_id": 1,
}

state = {}

# آمار قیمت امروز (در حافظه؛ با ری‌استارت سرویس صفر می‌شود)
day_stats = {
    "date": None,
    "count": 0,
    "changes": 0,
    "sell_first": None,
    "sell_last": None,
    "sell_high": None,
    "sell_low": None,
    "sell_high_time": "",
    "sell_low_time": "",
    "buy_high": None,
    "buy_low": None,
}


def record_price(buy: int, sell: int):
    now = datetime.now(timezone(TZ))
    today = now.date()
    hhmm = now.strftime("%H:%M")

    if day_stats["date"] != today:
        day_stats.update(
            date=today,
            count=1,
            changes=0,
            sell_first=sell,
            sell_last=sell,
            sell_high=sell,
            sell_low=sell,
            sell_high_time=hhmm,
            sell_low_time=hhmm,
            buy_high=buy,
            buy_low=buy,
        )
        return

    if sell != day_stats["sell_last"]:
        day_stats["changes"] += 1

    if sell > day_stats["sell_high"]:
        day_stats["sell_high"] = sell
        day_stats["sell_high_time"] = hhmm

    if sell < day_stats["sell_low"]:
        day_stats["sell_low"] = sell
        day_stats["sell_low_time"] = hhmm

    day_stats["buy_high"] = max(day_stats["buy_high"], buy)
    day_stats["buy_low"] = min(day_stats["buy_low"], buy)
    day_stats["sell_last"] = sell
    day_stats["count"] += 1


def _stats_valid() -> bool:
    today = datetime.now(timezone(TZ)).date()
    return day_stats["date"] == today and day_stats["sell_high"] is not None


def build_analysis() -> str:
    """گزارش توصیفی امروز، فقط از روی قیمت‌های ثبت‌شده (بدون پیش‌بینی)."""
    if not _stats_valid() or day_stats["count"] < 2:
        return ""

    first = day_stats["sell_first"]
    last = day_stats["sell_last"]
    high = day_stats["sell_high"]
    low = day_stats["sell_low"]

    change = last - first
    pct = change / first * 100

    if change > 0:
        move = f"افزایش {change:,} تومان، {abs(pct):.2f} درصد"
    elif change < 0:
        move = f"کاهش {abs(change):,} تومان، {abs(pct):.2f} درصد"
    else:
        move = "بدون تغییر نسبت به ابتدای روز"

    lines = [
        "📊 گزارش قیمت امروز:",
        f"قیمت فروش مثقال از {first:,} شروع شد و روی {last:,} بسته شد ({move}).",
        f"بیشترین قیمت ساعت {day_stats['sell_high_time']} ({high:,}) "
        f"و کمترین قیمت ساعت {day_stats['sell_low_time']} ({low:,}) ثبت شد.",
    ]

    return "\n".join(lines)


weekday_map = {
    "Saturday": "شنبه",
    "Sunday": "یک‌شنبه",
    "Monday": "دوشنبه",
    "Tuesday": "سه‌شنبه",
    "Wednesday": "چهارشنبه",
    "Thursday": "پنج‌شنبه",
    "Friday": "جمعه",
}

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٬،", "01234567890123456789,,")


def is_after_stop_time() -> bool:
    return datetime.now(timezone(TZ)).hour >= STOP_HOUR


# =========================
# ساخت متن پیام کانال
# =========================

def build_message(buy: int, sell: int, product_id: int = 1) -> str:
    buy_gram = int(buy / MESGHAL_TO_GRAM)
    sell_gram = int(sell / MESGHAL_TO_GRAM)

    tehran_now = datetime.now(timezone(TZ))
    jdate = jdatetime.date.fromgregorian(date=tehran_now.date())
    fa_day = weekday_map.get(jdate.strftime("%A"), "")
    date_str = jdate.strftime("%Y/%m/%d")

    prev_sell, prev_buy = get_prev()
    sell_arrow = change_arrow(sell, prev_sell)
    buy_arrow = change_arrow(buy, prev_buy)

    return f"""📅 {fa_day} {date_str}
💰 {product_title(product_id)} ⬇️
◀️ هر مثقال:
🟢 فروش ما به شما : {sell:,}{sell_arrow}
🔴 خرید ما از شما : {buy:,}{buy_arrow}

◀️ هر گرم:
🟢 فروش ما به شما : {sell_gram:,}
🔴 خرید ما از شما : {buy_gram:,}

📞 جهت انجام معاملات لطفا تماس بگیرید:
09133650701 - 03132239231
📢 {CHANNEL_LINK}
"""


def log_price(buy: int, sell: int, who):
    try:
        with open(DATA_FILE, "a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow([
                datetime.now(timezone(TZ)),
                buy,
                sell,
                who,
            ])
    except Exception:
        logger.exception("Failed to write CSV")


# =========================
# منوی اصلی
# =========================

async def send_main_menu(update_or_query, context, notice: str = ""):
    if auto_state["enabled"]:
        status = f"🟢 روشن ({PRODUCT_NAMES.get(auto_state['product_id'], '')})"
        auto_button = InlineKeyboardButton(
            "⏹ توقف ارسال خودکار", callback_data="auto_stop"
        )
    else:
        status = "🔴 خاموش"
        auto_button = InlineKeyboardButton(
            "▶️ شروع ارسال خودکار", callback_data="auto_start"
        )

    keyboard = [
        [InlineKeyboardButton("✅ ثبت قیمت جدید", callback_data="start_price")],
        [auto_button],
        [
            InlineKeyboardButton(
                f"💰 مبلغ کسر خرید: {current_discount():,}",
                callback_data="disc_menu",
            )
        ],
    ]
    markup = InlineKeyboardMarkup(keyboard)

    text = ""
    if notice:
        text += notice + "\n\n"
    text += (
        f"🤖 ارسال خودکار: {status}\n"
        f"💰 مبلغ کسر خرید: {current_discount():,} تومان\n\n"
        "می‌خوای چیکار کنی؟"
    )

    if isinstance(update_or_query, Update):
        await update_or_query.message.reply_text(text, reply_markup=markup)
    else:
        try:
            await update_or_query.edit_message_text(text, reply_markup=markup)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                raise


async def show_discount_menu(query, notice: str = ""):
    cur = current_discount()

    keyboard = [
        [
            InlineKeyboardButton(
                f"🔄 بازگشت به پیش‌فرض ({BUY_DISCOUNT:,})",
                callback_data="disc_reset",
            )
        ],
        [InlineKeyboardButton("🔙 بازگشت به منو", callback_data="back_to_menu")],
    ]

    text = ""
    if notice:
        text += notice + "\n\n"
    text += (
        "💰 مبلغ کسر برای «خرید ما از شما»\n"
        f"مقدار فعلی: {cur:,} تومان\n\n"
        "✏️ مبلغ جدید را به‌صورت عدد بفرست (مثلاً 250000).\n\n"
        "از قیمت بعدی اعمال می‌شود. اگر ربات دوباره راه‌اندازی شود، "
        "به مقدار پیش‌فرض برمی‌گردد."
    )

    try:
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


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
# پیام‌های متنی (ثبت دستی)
# =========================

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if user_id not in ADMINS:
        return

    if user_id not in state or state[user_id].get("step") not in ["buy", "sell", "discount"]:
        return

    text = update.message.text.translate(_DIGITS).replace(",", "").strip()

    if not text.isdigit():
        await update.message.reply_text("❗ لطفاً فقط عدد وارد کنید.")
        return

    value = int(text)

    if state[user_id]["step"] == "discount":
        settings["discount"] = value
        state.pop(user_id, None)
        logger.info("Discount set to %s by admin %s", value, user_id)
        await send_main_menu(
            update,
            context,
            f"✅ مبلغ کسر شد {value:,} تومان و از قیمت بعدی اعمال می‌شود.",
        )
        return

    if state[user_id]["step"] == "buy":
        state[user_id]["buy_price"] = value
        state[user_id]["step"] = "sell"
        await update.message.reply_text("قیمت فروش مثقال رو وارد کن:")
        return

    buy = state[user_id]["buy_price"]
    sell = value

    if sell < buy:
        await update.message.reply_text(
            "❗ قیمت فروش نباید کمتر از قیمت خرید باشد. قیمت فروش را دوباره وارد کنید."
        )
        return

    state[user_id]["sell_price"] = sell

    msg = build_message(buy, sell)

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

    if query.data == "start_price":
        state[user_id] = {"step": "buy"}
        await query.edit_message_text("قیمت خرید مثقال رو وارد کن:")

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
            await query.edit_message_text(
                "❌ ارسال به کانال ناموفق بود. چند لحظه بعد دوباره امتحان کن."
            )
            return

        log_price(user_state["buy_price"], user_state["sell_price"], user_id)
        record_price(user_state["buy_price"], user_state["sell_price"])
        set_last_posted(user_state["buy_price"], user_state["sell_price"])

        state.pop(user_id, None)
        await query.edit_message_text("✅ قیمت ارسال شد.")

    elif query.data == "cancel":
        state.pop(user_id, None)
        await query.edit_message_text("❌ عملیات لغو شد.")

    # -------------------------
    # شروع ارسال خودکار
    # -------------------------

    elif query.data == "auto_start":
        if auto_state["enabled"]:
            await send_main_menu(query, context, "ℹ️ ارسال خودکار از قبل روشن است.")
            return

        if is_after_stop_time():
            await send_main_menu(
                query,
                context,
                f"⛔ بعد از ساعت {STOP_HOUR} امکان شروع ارسال خودکار نیست. "
                "از فردا می‌توانید روشن کنید.",
            )
            return

        keyboard = [
            [InlineKeyboardButton(f"💰 {PRODUCT_NAMES[1]}", callback_data="auto_go:1")],
            [InlineKeyboardButton(f"💰 {PRODUCT_NAMES[2]}", callback_data="auto_go:2")],
            [InlineKeyboardButton("🔙 بازگشت به منو", callback_data="back_to_menu")],
        ]
        await query.edit_message_text(
            "با کدام قیمت ارسال شود؟",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )

    elif query.data.startswith("auto_go:"):
        product_id = int(query.data.split(":", 1)[1])

        if product_id not in PRODUCT_NAMES:
            return

        if auto_state["enabled"]:
            await send_main_menu(query, context, "ℹ️ ارسال خودکار از قبل روشن است.")
            return

        if is_after_stop_time():
            await send_main_menu(
                query,
                context,
                f"⛔ بعد از ساعت {STOP_HOUR} امکان شروع ارسال خودکار نیست. "
                "از فردا می‌توانید روشن کنید.",
            )
            return

        if product_id != auto_state["product_id"]:
            day_stats["date"] = None  # آمار روز مربوط به قیمت دیگری بوده

        auto_state["product_id"] = product_id
        auto_state["enabled"] = True
        auto_state["failed"] = False
        auto_state["last_post"] = 0.0  # اولین ارسال بلافاصله
        last_posted.update(date=None, sell=None, buy=None)  # 🔺/🔻 از نو شروع شود
        logger.info(
            "Auto posting started by admin %s with product %s", user_id, product_id
        )

        await send_main_menu(
            query,
            context,
            f"✅ ارسال خودکار با قیمت «{PRODUCT_NAMES[product_id]}» شروع شد "
            f"و ساعت {STOP_HOUR} خودکار متوقف می‌شود.",
        )

    # -------------------------
    # توقف ارسال خودکار
    # -------------------------

    elif query.data == "auto_stop":
        auto_state["enabled"] = False
        logger.info("Auto posting stopped by admin %s", user_id)
        await send_main_menu(query, context, "⏹ ارسال خودکار متوقف شد.")

    # -------------------------
    # تنظیم مبلغ کسر خرید (با دکمه)
    # -------------------------

    elif query.data == "disc_menu":
        state[user_id] = {"step": "discount"}
        await show_discount_menu(query)

    elif query.data == "disc_reset":
        state.pop(user_id, None)
        settings["discount"] = BUY_DISCOUNT
        logger.info("Discount reset to default %s by admin %s", BUY_DISCOUNT, user_id)
        await show_discount_menu(query, f"🔄 به مقدار پیش‌فرض برگشت ({BUY_DISCOUNT:,}).")

    elif query.data == "back_to_menu":
        state.pop(user_id, None)
        await send_main_menu(query, context)


# =========================
# خواندن خودکار قیمت از کانال مبدأ
# =========================

def fetch_source_price() -> int:
    """آخرین قیمت آبشده (خرید) را از صفحهٔ عمومی کانال مبدأ می‌خواند."""
    r = requests.get(
        SOURCE_URL,
        timeout=15,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    r.raise_for_status()

    text = re.sub(r"<[^>]+>", " ", r.text)
    text = htmllib.unescape(text).translate(_DIGITS)

    matches = re.findall(r"آبشده[^0-9]{0,40}?خرید\s*:\s*([\d,]+)", text)
    if not matches:
        raise ValueError("قیمت آبشده در صفحهٔ مبدأ پیدا نشد (فرمت پیام عوض شده؟)")

    # آخرین پیام صفحه جدیدترین است
    return int(matches[-1].replace(",", ""))


async def notify_admins(application, text: str):
    for admin_id in ADMINS:
        try:
            await application.bot.send_message(chat_id=admin_id, text=text)
        except Exception:
            logger.exception("Failed to notify admin %s", admin_id)


async def auto_loop(application):
    while True:
        await asyncio.sleep(5)

        if not auto_state["enabled"]:
            continue

        # توقف اجباری در ساعت مقرر، در هر حالتی
        if is_after_stop_time():
            auto_state["enabled"] = False  # اول خاموش، تا پیام اطلاعیه فقط یک بار برود

            # تحلیل روز، قبل از اطلاعیه (اگر خطا داد، اطلاعیه باز هم ارسال می‌شود)
            try:
                analysis = build_analysis()
                if analysis:
                    await application.bot.send_message(
                        chat_id=CHANNEL_ID,
                        text=analysis,
                    )
            except Exception:
                logger.exception("Failed to send daily analysis")

            try:
                await application.bot.send_message(
                    chat_id=CHANNEL_ID,
                    text=CLOSING_ANNOUNCEMENT,
                )
                result = "اطلاعیهٔ پایان مظنه روی کانال گذاشته شد."
            except Exception as e:
                logger.exception("Failed to send closing announcement")
                result = "⚠️ ارسال اطلاعیه روی کانال ناموفق بود."

            await notify_admins(
                application,
                f"⏹ ساعت {STOP_HOUR} شد؛ ارسال خودکار متوقف شد.\n{result}\n"
                "برای شروع دوباره، از منوی ربات روشنش کنید.",
            )
            continue

        if time.monotonic() - auto_state["last_post"] < AUTO_INTERVAL and auto_state["last_post"] != 0.0:
            continue

        auto_state["last_post"] = time.monotonic()

        try:
            if PRICE_SOURCE == "site":
                sell, buy = await asyncio.to_thread(fetch_site_prices)
            else:
                sell = await asyncio.to_thread(fetch_source_price)
                buy = sell - current_discount()

            # اگر در حین خواندن، ادمین متوقفش کرد یا ساعت گذشت، نفرست
            if not auto_state["enabled"] or is_after_stop_time():
                continue

            msg = build_message(buy, sell, auto_state["product_id"])
            await application.bot.send_message(chat_id=CHANNEL_ID, text=msg)
            log_price(buy, sell, "auto")
            record_price(buy, sell)
            set_last_posted(buy, sell)

            if auto_state["failed"]:
                auto_state["failed"] = False
                await notify_admins(application, "✅ ارسال خودکار دوباره برقرار شد.")

        except Exception as e:
            logger.exception("Auto post failed")
            global _site_session
            _site_session = None  # دفعهٔ بعد از نو لاگین کن
            # بعد از خطا ۳ دقیقه بیشتر صبر کن تا لاگین‌های پشت‌سرهم باعث قفل‌شدن حساب نشود
            auto_state["last_post"] = time.monotonic() + 180
            if not auto_state["failed"]:
                auto_state["failed"] = True
                await notify_admins(
                    application,
                    "⚠️ دریافت قیمت ناموفق بود و فعلاً چیزی روی کانال ارسال نمی‌شود.\n"
                    "ربات خودش دوباره تلاش می‌کند.",
                )


async def post_init(application):
    application.create_task(auto_loop(application))
    logger.info(
        "Auto loop ready (off until an admin starts it; stops daily at %s:00)",
        STOP_HOUR,
    )


# =========================
# تست دسترسی به سایت (فقط برای عیب‌یابی، دستور /sitetest)
# =========================

SITE_URL = os.environ.get("SITE_URL", "https://p.arafigold.ir")


def inspect_site() -> str:
    try:
        r = requests.get(
            SITE_URL,
            timeout=20,
            headers={"User-Agent": "Mozilla/5.0"},
            allow_redirects=True,
        )
    except Exception as e:
        return f"❌ به سایت نرسید:\n{type(e).__name__}: {e}"

    lines = [
        f"وضعیت: {r.status_code}",
        f"آدرس نهایی: {r.url}",
        f"نوع محتوا: {r.headers.get('content-type', '?')}",
        f"حجم: {len(r.text)} کاراکتر",
    ]

    title = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.S | re.I)
    if title:
        lines.append("عنوان صفحه: " + htmllib.unescape(title.group(1).strip())[:100])

    forms = re.findall(r"<form\b(.*?)>(.*?)</form>", r.text, re.S | re.I)
    if not forms:
        lines.append("فرمی در HTML پیدا نشد (ممکن است لاگین با جاوااسکریپت/API باشد).")

    for i, (attrs, body) in enumerate(forms, 1):
        action = re.search(r'action\s*=\s*["\']([^"\']*)', attrs, re.I)
        method = re.search(r'method\s*=\s*["\']([^"\']*)', attrs, re.I)
        lines.append(
            f"\nفرم {i}: action={action.group(1) if action else '-'} "
            f"method={method.group(1) if method else '-'}"
        )
        for inp in re.findall(r"<input\b([^>]*)>", body, re.I):
            name = re.search(r'name\s*=\s*["\']([^"\']*)', inp, re.I)
            itype = re.search(r'type\s*=\s*["\']([^"\']*)', inp, re.I)
            lines.append(
                f"  - input name={name.group(1) if name else '-'} "
                f"type={itype.group(1) if itype else 'text'}"
            )

    return "\n".join(lines)[:3500]


async def sitetest(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMINS:
        return

    await update.message.reply_text("⏳ در حال بررسی دسترسی به سایت...")
    result = await asyncio.to_thread(inspect_site)
    await update.message.reply_text(result)


# =========================
# لاگین به سایت (نام کاربری و رمز فقط از متغیرهای محیطی)
# =========================

SITE_USER = os.environ.get("SITE_USER", "")
SITE_PASS = os.environ.get("SITE_PASS", "")
SITE_LOGIN_URL = os.environ.get(
    "SITE_LOGIN_URL", "https://p.arafigold.ir/professional/auth/login"
)


def site_login():
    """لاگین می‌کند و (session, پاسخ صفحهٔ بعد از ورود) را برمی‌گرداند."""
    if not SITE_USER or not SITE_PASS:
        raise ValueError("اطلاعات ورود به سایت تنظیم نشده است.")

    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0"})

    t0 = time.monotonic()
    try:
        r = s.get(SITE_LOGIN_URL, timeout=60)
    except Exception as e:
        raise ValueError(
            f"مرحلهٔ ۱ (باز کردن صفحهٔ لاگین) خطا داد بعد از {time.monotonic() - t0:.0f} ثانیه: "
            f"{type(e).__name__}"
        )
    r.raise_for_status()
    get_secs = time.monotonic() - t0

    m = (
        re.search(r'name=["\']_token["\'][^>]*value=["\']([^"\']+)', r.text)
        or re.search(r'value=["\']([^"\']+)["\'][^>]*name=["\']_token["\']', r.text)
    )
    if not m:
        raise ValueError("توکن _token در صفحهٔ لاگین پیدا نشد.")

    t1 = time.monotonic()
    try:
        r = s.post(
            SITE_LOGIN_URL,
            data={
                "_token": m.group(1),
                "identity": SITE_USER,
                "password": SITE_PASS,
            },
            timeout=60,
            allow_redirects=True,
        )
    except Exception as e:
        raise ValueError(
            f"مرحلهٔ ۱ (صفحهٔ لاگین) موفق بود ({get_secs:.0f} ثانیه) ولی "
            f"مرحلهٔ ۲ (ارسال نام کاربری و رمز) خطا داد بعد از "
            f"{time.monotonic() - t1:.0f} ثانیه: {type(e).__name__}"
        )
    r.raise_for_status()

    if "/auth/login" in r.url:
        found = re.findall(
            r'class=["\'][^"\']*(?:alert|invalid-feedback|text-danger|error)[^"\']*["\'][^>]*>(.*?)</',
            r.text,
            re.S | re.I,
        )
        msgs = []
        for f in found:
            clean = re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", f))).strip()
            if clean and clean not in msgs:
                msgs.append(clean[:150])
        reason = " | ".join(msgs[:3]) or "سایت پیام خطایی نشان نداد"
        raise ValueError(f"ورود ناموفق بود. پیام سایت: {reason}")

    return s, r


def inspect_after_login() -> str:
    try:
        s, r = site_login()
    except Exception as e:
        return f"❌ {type(e).__name__}: {e}"

    text = r.text
    lines = [f"✅ ورود موفق\nآدرس بعد از ورود: {r.url}"]

    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    if title:
        lines.append("عنوان: " + htmllib.unescape(title.group(1).strip())[:100])

    # لینک‌های صفحه، برای پیدا کردن صفحهٔ قیمت
    lines.append("\nلینک‌ها:")
    seen = 0
    for href, label in re.findall(
        r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', text, re.S | re.I
    ):
        label = htmllib.unescape(re.sub(r"<[^>]+>", " ", label))
        label = re.sub(r"\s+", " ", label).strip()
        if not label or href.startswith(("#", "javascript")):
            continue
        lines.append(f"  - {label[:40]} → {href[:120]}")
        seen += 1
        if seen >= 25:
            break

    # متن‌های اطراف «آبشده»
    plain = htmllib.unescape(re.sub(r"<[^>]+>", " ", text))
    plain = re.sub(r"\s+", " ", plain)
    hits = [m.start() for m in re.finditer("آبشده", plain)][:5]
    lines.append("\nمتن اطراف «آبشده»:" if hits else "\nکلمهٔ «آبشده» در این صفحه پیدا نشد.")
    for pos in hits:
        lines.append("  … " + plain[max(0, pos - 40): pos + 140] + " …")

    return "\n".join(lines)[:3800]


async def sitelogin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMINS:
        return

    await update.message.reply_text("⏳ در حال ورود به سایت...")
    result = await asyncio.to_thread(inspect_after_login)
    await update.message.reply_text(result)


# =========================
# خواندن قیمت آبشده از داشبورد سایت
# =========================

DASHBOARD_URL = os.environ.get(
    "SITE_DASHBOARD_URL", "https://p.arafigold.ir/professional/dashboard"
)

_site_session = None


def _link_number(page: str, kind: str, product_id: int = 1) -> int:
    """عدد داخل لینک سفارش (type=buy یا type=sell) برای محصول ۱ (آبشده)."""
    m = re.search(
        rf"product_id={product_id}(?:&amp;|&)type={kind}" + r"[^>]*>(.*?)</a>",
        page,
        re.S | re.I,
    )
    if not m:
        raise ValueError(f"قیمت {kind} در داشبورد پیدا نشد (ساختار صفحه عوض شده؟)")

    digits = re.sub(r"<[^>]+>", " ", m.group(1)).translate(_DIGITS)
    digits = re.sub(r"[^\d]", "", digits)
    if not digits:
        raise ValueError(f"عدد قیمت {kind} خالی بود.")
    return int(digits)


def fetch_site_prices():
    """(فروش ما به شما، خرید ما از شما) را برمی‌گرداند.

    عدد لینک type=buy در داشبورد همان «فروش ما به شما» است و
    «خرید ما از شما» = آن عدد منهای BUY_DISCOUNT (قیمت type=sell سایت استفاده نمی‌شود).
    """
    global _site_session

    if _site_session is None:
        _site_session, _ = site_login()

    r = _site_session.get(DASHBOARD_URL, timeout=60)
    if "/auth/login" in r.url:  # سشن منقضی شده، دوباره وارد شو
        _site_session, _ = site_login()
        r = _site_session.get(DASHBOARD_URL, timeout=60)
        if "/auth/login" in r.url:
            raise ValueError("بعد از ورود دوباره، باز به صفحهٔ لاگین برگشت.")
    r.raise_for_status()

    sell = _link_number(r.text, "buy", auto_state["product_id"])
    buy = sell - current_discount()

    return sell, buy


# =========================
# هندلر خطاهای کلی
# =========================

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled error", exc_info=context.error)


# =========================
# Telegram Application
# =========================

app = ApplicationBuilder().token(TOKEN).post_init(post_init).build()

app.add_handler(CommandHandler("start", start))
app.add_handler(CommandHandler("sitetest", sitetest))
app.add_handler(CommandHandler("sitelogin", sitelogin))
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
