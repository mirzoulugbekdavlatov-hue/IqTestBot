"""IQ uslubidagi mantiq testi boti.
Sozlama: BOT_TOKEN (majburiy), DB_PATH, CHANNEL,
ADMIN_ID (statistika oluvchi, bir nechta bo'lsa vergul bilan) - ixtiyoriy.
Kanal tekshiruvi ishlashi uchun bot CHANNEL kanalida admin bo'lishi kerak.
Story tugmasi uchun Railway'da domen kerak (RAILWAY_PUBLIC_DOMAIN o'zi keladi)."""
import asyncio
import html
import json
import logging
import os
import random
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from statistics import NormalDist
from urllib.parse import quote

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BotCommand, BotCommandScopeChat, BufferedInputFile, CallbackQuery, ChosenInlineResult,
                           FSInputFile, InlineKeyboardButton as Btn,
                           InlineKeyboardMarkup, InlineQuery, InlineQueryResultCachedPhoto,
                           InlineQueryResultsButton, InputMediaPhoto, KeyboardButton, Message, ReplyKeyboardMarkup, WebAppInfo,
                           SwitchInlineQueryChosenChat)

import puzzles

LIMIT = {1: 30, 2: 45, 3: 60}      # savolga beriladigan soniya: oson, o'rta, qiyin
WEIGHT = {1: 1, 2: 2, 3: 3}        # savol bali
GRACE = 2                          # internet sekinligi uchun qo'shimcha soniya
PERCENT_FROM = 30                  # shuncha odamdan keyin "necha foizdan yaxshi" chiqadi
CALIBRATE_FROM = 300               # shuncha odamdan keyin IQ haqiqiy natijalarga qarab hisoblanadi
# Boshlang'ich shkala (bal -> IQ). Bu taxmin, 300 kishidan keyin ishlatilmaydi.
SCALE = [(0, 72), (3.5, 82), (11, 100), (16, 115), (20, 130), (23, 142)]
DOMAIN = os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
ADMINS = [int(x) for x in os.getenv("ADMIN_ID", "").replace(" ", "").split(",") if x.isdecimal()]
REPORT_HOUR = 21                    # kunlik hisobot vaqti, Toshkent bo'yicha
TASHKENT = timezone(timedelta(hours=5))
DEFAULT_NAME = "Do'stingiz"
CHANNEL = os.getenv("CHANNEL", "@IELTS_UlugbekDavlatov").strip()   # bo'sh bo'lsa, obuna so'ralmaydi
SHARE = "⚔️ Do'stim bilan bellashish"
GO, ABOUT = "🧠 IQ darajamni aniqlash", "📚 IQ haqida ma'lumot"
RETRY = "🔄 Yana urinish"
WELCOME = """🧠 <b>IQ darajangizni bilib oling!</b>

• 10 ta rasmli savol, har safar yangi
• Har savolga 30–60 soniya
• Oxirida IQ natijangiz chiqadi

Har rasmda bitta katak bo'sh. Qoidani toping va mos variantni tanlang.

Boshlash uchun pastdagi tugmani bosing 👇"""
INFO = """📚 <b>IQ haqida qisqacha</b>

IQ mantiq va fikrlash tezligini o'lchaydi. O'rtacha ball 100, ko'pchilik odamlar 85–115 oralig'ida.

🏅 <b>Mashhur odamlarning IQ balli</b>

<b>Juda yuqori</b>
• Merilin vos Savant, yozuvchi: <b>228</b>. Ginnes kitobiga kirgan, bolaligida eski usulda o'lchangan
• Garri Kasparov, shaxmat chempioni: <b>135</b>

<b>O'rtachadan yuqori</b>
• Richard Feynman, Nobel mukofoti sohibi: <b>125</b>
• Jon Kennedi, AQSH prezidenti: <b>119</b>

<b>O'rtachadan past</b>
• Muhammad Ali, boks afsonasi: <b>78–83</b>, armiya testida

🤔 <b>Eynshteyn-chi?</b> U IQ test topshirgani ma'lum emas. Mashhur "160" shunchaki taxmin.

💡 IQ hamma narsani hal qilmaydi: mehnat va qiziqish ham buyuk qiladi."""
NOTE = "ℹ️ <i>Bu sizning taxminiy IQ darajangiz, rasmiy natija emas.</i>"

dp = Dispatcher()
db = sqlite3.connect(os.getenv("DB_PATH", "results.db"))
db.execute("CREATE TABLE IF NOT EXISTS results(id INTEGER PRIMARY KEY, user_id INTEGER, raw REAL, "
           "iq INTEGER, correct INTEGER, created INTEGER, file_id TEXT)")
for col in ("file_id", "name", "token", "seed"):            # eski bazaga yangi ustunlar
    if col not in [c[1] for c in db.execute("PRAGMA table_info(results)")]:
        db.execute(f"ALTER TABLE results ADD COLUMN {col} TEXT")
db.execute("CREATE TABLE IF NOT EXISTS people(user_id INTEGER PRIMARY KEY, first_seen INTEGER, last_seen INTEGER)")
db.execute("CREATE TABLE IF NOT EXISTS events(user_id INTEGER, kind TEXT, created INTEGER)")
db.execute("CREATE INDEX IF NOT EXISTS events_kind ON events(kind, user_id)")
db.execute("INSERT OR IGNORE INTO people SELECT user_id, MIN(created), MAX(created) FROM results GROUP BY user_id")
db.execute("CREATE TABLE IF NOT EXISTS shown(user_id INTEGER, message_id INTEGER, kind TEXT, "
           "PRIMARY KEY(user_id, message_id))")
db.execute("CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY, name TEXT)")
db.execute("CREATE TABLE IF NOT EXISTS duels(token TEXT, user_id INTEGER, PRIMARY KEY(token, user_id))")
db.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
db.commit()


@dataclass
class Session:
    id: str
    name: str
    questions: list
    seed: int = 0
    duel: str = ""                 # bellashuvga chaqirgan natija kodi
    index: int = -1
    raw: float = 0
    correct: int = 0
    missed: int = 0                # ketma-ket javobsiz savollar
    shown: float = 0
    open: bool = False             # savol javob kutyaptimi
    message: Message | None = None
    timer: asyncio.Task | None = field(default=None, repr=False)


sessions: dict[int, Session] = {}
waiting_name: dict[int, str | None] = {}   # ismi kutilayotganlar: bellashuv kodi, None - faqat ism almashtirish


def first_scores(exclude):
    """Har bir foydalanuvchining birinchi natijasi (qayta ishlaganlar shkalani buzmasin)."""
    return [r[0] for r in db.execute(
        "SELECT raw FROM results WHERE id IN (SELECT MIN(id) FROM results GROUP BY user_id) AND user_id != ?",
        (exclude,))]


def estimate_iq(raw, others):
    if len(others) >= CALIBRATE_FROM:
        below = sum(x < raw for x in others) + .5 * sum(x == raw for x in others)
        p = (below + .5) / (len(others) + 1)
        iq = NormalDist(100, 15).inv_cdf(p)
    else:
        iq = SCALE[-1][1]
        for (x0, y0), (x1, y1) in zip(SCALE, SCALE[1:]):
            if raw <= x1:
                iq = y0 + (y1 - y0) * (raw - x0) / (x1 - x0)
                break
    return round(min(145, max(70, iq)))


def card_name(name):
    """Rasm shriftida bor harflargina qoladi (emoji va bezakli belgilar chiqarib tashlanadi)."""
    name = unicodedata.normalize("NFKC", name.replace("`", "'").replace("´", "'"))
    name = "".join(ch for ch in name if ord(ch) < 0x530 and (ch.isalpha() or ch in " '-.’‘"))
    return " ".join(w[:1].upper() + w[1:] for w in name.split())[:40].strip()


def share_text(iq):
    return f"🧠 Mening taxminiy IQ darajam: {iq} ({puzzles.level(iq)[0]}). Seniki nechchi?"


# Yozish joyidagi doimiy tugmalar
MENU = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=GO)], [KeyboardButton(text=ABOUT)]],
                           resize_keyboard=True, is_persistent=True)
RETRY_KB = InlineKeyboardMarkup(inline_keyboard=[[Btn(text=RETRY, callback_data="go")]])

# Chat toza turishi uchun yangi xabar chiqqach, eskisi o'chadi.
# home - start xabari (o'chsa, pastdagi tugmalar ham yo'qoladi), result - oxirgi natija,
# temp - savol yoki ko'rsatma, note - test paytidagi eslatma, extra - bellashuv va ulashish xabarlari
DROPS = {"home": ("home", "temp", "note", "extra"), "temp": ("temp", "note", "extra"),
         "result": ("result", "temp", "note"), "note": ("note",), "extra": ()}


async def clear(bot, uid, kinds, keep=0):
    if not kinds:
        return
    rows = db.execute(f"SELECT message_id FROM shown WHERE user_id = ? AND kind IN ({','.join('?' * len(kinds))}) "
                      "AND message_id != ?", (uid, *kinds, keep)).fetchall()
    for (mid,) in rows:
        db.execute("DELETE FROM shown WHERE user_id = ? AND message_id = ?", (uid, mid))
        try:
            await call(lambda: bot.delete_message(uid, mid))
        except TelegramAPIError:     # 48 soatdan eski yoki odam o'zi o'chirgan
            pass
    db.commit()


async def show(bot, uid, kind, make):
    """Xabarni yuboradi, keyin o'rnini bo'shatishi kerak bo'lgan eskilarini o'chiradi."""
    sent = await call(make)
    db.execute("INSERT OR REPLACE INTO shown VALUES(?, ?, ?)", (uid, sent.message_id, kind))
    db.commit()
    await clear(bot, uid, DROPS[kind], keep=sent.message_id)
    return sent


async def wipe(m):
    """Odam yozgan xabarni o'chiradi."""
    try:
        await m.delete()
    except TelegramAPIError:
        pass


def friend_keyboard(me, token):
    """Do'stga boradigan xabar ostidagi tugma."""
    return InlineKeyboardMarkup(inline_keyboard=[[Btn(
        text="⚔️ Bellashuvni qabul qilish", url=f"https://t.me/{me.username}?start=d_{token}")]])


def duel_text(iq):
    return (f"⚔️ Men IQ testda {iq} oldim ({puzzles.level(iq)[0]}). Meni yuta olasanmi?\n\n"
            "Ikkalamizga bir xil 10 ta savol tushadi 👇")


def duel_owner(token, uid):
    """Bellashuvga chaqirgan odam: (user_id, ism, iq, seed). O'zi bilan bellashib bo'lmaydi."""
    row = db.execute("SELECT user_id, name, iq, seed FROM results WHERE token = ? AND seed IS NOT NULL", (token,)).fetchone() if token else None
    return row if row and row[0] != uid else None


async def subscribed(bot, uid):
    """True - a'zo, False - a'zo emas, None - tekshirib bo'lmadi (odam to'xtatilmaydi)."""
    if not CHANNEL:
        return None
    try:
        m = await call(lambda: bot.get_chat_member(CHANNEL, uid))
    except TelegramAPIError as e:    # bot kanalda admin emas
        logging.error("Obuna tekshirilmadi. Botni %s kanaliga admin qiling: %s", CHANNEL, e)
        return None
    return m.status in ("creator", "administrator", "member") or bool(getattr(m, "is_member", False))


def share_button(row, me):
    """Natijani do'stga yuborish. Inline Mode o'chiq bo'lsa, uzatiladigan xabar yuboriladi."""
    if me.supports_inline_queries:
        return Btn(text=SHARE, switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
            query=str(row), allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True))
    return Btn(text=SHARE, callback_data=f"fw:{row}")


async def send_home(bot, uid):
    """Start xabari. Rasm birinchi safar yuklanadi, keyin Telegram'dagi nusxasi ishlatiladi."""
    row = db.execute("SELECT value FROM settings WHERE key = 'invite'").fetchone()
    saved = row[0] if row else None
    sent = await show(bot, uid, "home", lambda: bot.send_photo(
        uid, saved or FSInputFile(puzzles.LOGO), caption=WELCOME, parse_mode="HTML", reply_markup=MENU))
    if not saved:
        db.execute("INSERT OR REPLACE INTO settings VALUES('invite', ?)", (sent.photo[-1].file_id,))
        db.commit()


async def ensure_home(bot, uid):
    """Eski foydalanuvchilarda ham pastdagi tugmalar chiqsin."""
    if not db.execute("SELECT 1 FROM shown WHERE user_id = ? AND kind = 'home'", (uid,)).fetchone():
        await send_home(bot, uid)


def find_result(uid, wanted):
    """Faqat o'zining natijasi: so'ralgani, bo'lmasa oxirgisi."""
    wanted = int(wanted) if wanted.isdecimal() and len(wanted) < 16 else 0
    return db.execute("SELECT id, iq, file_id, token FROM results WHERE user_id = ? AND file_id IS NOT NULL AND seed IS NOT NULL "
                      "ORDER BY id = ? DESC, id DESC LIMIT 1", (uid, wanted)).fetchone()


def answer_keyboard(s):
    b = [Btn(text=c, callback_data=f"a:{s.id}:{s.index}:{i}") for i, c in enumerate("ABCDEF")]
    return InlineKeyboardMarkup(inline_keyboard=[b[:3], b[3:]])


async def call(make):
    """Telegram 'sekinroq' desa kutib, qayta uradi."""
    for _ in range(3):
        try:
            return await make()
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
    return await make()


# ---------- statistika ----------
def log_event(uid, kind):
    db.execute("INSERT INTO events VALUES(?, ?, ?)", (uid, kind, int(time.time())))
    db.commit()


def happened(uid, kind):
    return db.execute("SELECT 1 FROM events WHERE kind = ? AND user_id = ? LIMIT 1", (kind, uid)).fetchone()


@dp.update.outer_middleware()
async def track(handler, event, data):
    user = data.get("event_from_user")
    if user and (event.message or event.callback_query):
        now = int(time.time())
        db.execute("INSERT INTO people VALUES(?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET last_seen = excluded.last_seen",
                   (user.id, now, now))
        db.commit()
    return await handler(event, data)


async def stats_text(bot):
    now = int(time.time())
    day = now - 86400

    def one(sql, *args):
        return db.execute(sql, args).fetchone()[0] or 0

    def did(kind):
        n = one("SELECT COUNT(DISTINCT user_id) FROM events WHERE kind = ?", kind)
        new = one("SELECT COUNT(DISTINCT user_id) FROM events WHERE kind = ? AND created > ?", kind, day)
        return f"<b>{n}</b> (24 soatda: {new})"

    def seen(seconds):
        return one("SELECT COUNT(*) FROM people WHERE last_seen > ?", now - seconds)
    if CHANNEL:
        try:
            members = await call(lambda: bot.get_chat_member_count(CHANNEL))
        except TelegramAPIError:
            members = "aniqlab bo'lmadi"
        channel = f"\n\n📢 <b>Kanal</b>\nBot orqali ulandi: {did('joined')}\nKanaldagi jami a'zolar: <b>{members}</b>"
    else:
        channel = ""
    return (
        f"📊 <b>Statistika</b> · {datetime.now(TASHKENT):%d.%m.%Y %H:%M}\n\n"
        f"👥 <b>Foydalanuvchilar</b>\n"
        f"Jami: <b>{one('SELECT COUNT(*) FROM people')}</b> "
        f"(24 soatda yangi: {one('SELECT COUNT(*) FROM people WHERE first_seen > ?', day)})\n"
        f"Hozir faol (5 daqiqa): <b>{seen(300)}</b>\n"
        f"Hozir test ishlayapti: <b>{len(sessions)}</b>\n"
        f"24 soatda faol: <b>{seen(86400)}</b>\n"
        f"7 kunda faol: <b>{seen(7 * 86400)}</b>\n\n"
        f"🧠 <b>Test</b>\n"
        f"Tugatganlar: <b>{one('SELECT COUNT(DISTINCT user_id) FROM results')}</b> kishi\n"
        f"Jami ishlangan: <b>{one('SELECT COUNT(*) FROM results')}</b> marta "
        f"(24 soatda: {one('SELECT COUNT(*) FROM results WHERE created > ?', day)})"
        f"{channel}\n\n"
        f"⚔️ <b>Do'stini taklif qilish</b>\n"
        f"Taklif yubordi: {did('invite')}\n"
        f"Taklif orqali keldi: {did('invited')}\n\n"
        f"📱 <b>Story</b>\n"
        f"Ulashishni bosdi: {did('story')}")


STATS_KB = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="🔄 Yangilash", callback_data="stats")]])


@dp.message(Command("id"))
async def cmd_id(m: Message, bot: Bot):
    await wipe(m)
    await show(bot, m.from_user.id, "extra", lambda: bot.send_message(
        m.from_user.id, f"Sizning ID raqamingiz: <code>{m.from_user.id}</code>", parse_mode="HTML"))


@dp.message(Command("stats"), F.from_user.id.in_(ADMINS))
async def cmd_stats(m: Message, bot: Bot):
    await wipe(m)
    text = await stats_text(bot)
    await show(bot, m.from_user.id, "extra", lambda: bot.send_message(
        m.from_user.id, text, parse_mode="HTML", reply_markup=STATS_KB))


@dp.callback_query(F.data == "stats", F.from_user.id.in_(ADMINS))
async def on_stats(c: CallbackQuery, bot: Bot):
    await c.answer("Yangilandi")
    text = await stats_text(bot)
    try:
        await call(lambda: bot.edit_message_text(text, chat_id=c.from_user.id, message_id=c.message.message_id,
                                                 parse_mode="HTML", reply_markup=STATS_KB))
    except TelegramAPIError:         # raqamlar o'zgarmagan
        pass


async def send_report(bot):
    """Kuniga bir marta REPORT_HOUR dan keyin yuboradi; bot qayta ishga tushsa ham takrorlanmaydi."""
    now = datetime.now(TASHKENT)
    today = f"{now:%Y-%m-%d}"
    row = db.execute("SELECT value FROM settings WHERE key = 'report'").fetchone()
    if not ADMINS or now.hour < REPORT_HOUR or (row and row[0] == today):
        return
    db.execute("INSERT OR REPLACE INTO settings VALUES('report', ?)", (today,))
    db.commit()
    text = await stats_text(bot)
    for admin in ADMINS:
        try:
            await call(lambda: bot.send_message(admin, text, parse_mode="HTML", reply_markup=STATS_KB))
        except TelegramAPIError as e:
            logging.warning("hisobot yuborilmadi (%s): %s", admin, e)


async def report_loop(bot):
    while True:
        try:
            await send_report(bot)
        except Exception:
            logging.exception("hisobotda xato")
        await asyncio.sleep(60)


@dp.message(CommandStart())
async def cmd_start(m: Message, bot: Bot, command: CommandObject):
    uid = m.from_user.id
    token = command.args[2:] if (command.args or "").startswith("d_") else ""
    owner = duel_owner(token, uid)
    waiting_name.pop(uid, None)
    s = sessions.pop(uid, None)      # /start ketayotgan testni to'xtatadi
    if s:
        s.open = False
        if s.timer:
            s.timer.cancel()
    await send_home(bot, uid)
    await wipe(m)
    if owner:
        log_event(uid, "invited")
        log_event(owner[0], "invite")    # do'sti keldi, demak taklif aniq yuborilgan
        kb = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="⚔️ Bellashuvni boshlash", callback_data=f"go:{token}")]])
        await show(bot, uid, "temp", lambda: bot.send_message(uid, (
            f"⚔️ <b>{html.escape(owner[1] or DEFAULT_NAME)} sizni bellashuvga chaqirdi!</b>\n\n"
            f"Uning natijasi: <b>{owner[2]}</b>\n"
            "Sizga ham o'sha 10 ta rasmli savol tushadi. Yuta olasizmi?"), parse_mode="HTML", reply_markup=kb))


async def busy_note(bot, uid):
    await show(bot, uid, "note", lambda: bot.send_message(uid, "⏳ Test ketyapti. Avval savollarga javob bering 👆"))


async def show_info(bot, uid):
    waiting_name.pop(uid, None)
    await show(bot, uid, "temp", lambda: bot.send_message(uid, INFO, parse_mode="HTML"))


async def request_test(bot, uid, token):
    """Obuna va ismni tekshirib, testni boshlaydi."""
    member = await subscribed(bot, uid)
    if member and happened(uid, "gate") and not happened(uid, "joined"):
        log_event(uid, "joined")     # bot so'ragandan keyin kanalga qo'shildi
    if member is False:
        if not happened(uid, "gate"):
            log_event(uid, "gate")
        waiting_name.pop(uid, None)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [Btn(text="📢 Kanalga obuna bo'lish", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
            [Btn(text="✅ Obuna bo'ldim, boshlash", callback_data=f"sub:{token}")]])
        await show(bot, uid, "temp", lambda: bot.send_message(
            uid, "📢 Testni boshlash uchun avval kanalimizga obuna bo'ling, keyin pastdagi tugmani bosing.",
            reply_markup=kb))
    elif saved_name(uid):
        await begin(bot, uid, token)
    else:
        await ask_name(bot, uid, token)


@dp.message(F.text.in_({GO, ABOUT}))
async def on_menu(m: Message, bot: Bot):
    uid = m.from_user.id
    await wipe(m)
    if uid in sessions:
        await busy_note(bot, uid)
    elif m.text == ABOUT:
        await show_info(bot, uid)
    else:
        await request_test(bot, uid, "")


@dp.callback_query(F.data == "info")     # eski xabarlardagi tugma
async def on_info(c: CallbackQuery, bot: Bot):
    if c.from_user.id in sessions:
        await c.answer("Avval testni tugating.")
        return
    await c.answer()
    await ensure_home(bot, c.from_user.id)
    await show_info(bot, c.from_user.id)


# "go" - boshlash, "sub" - "Obuna bo'ldim"; ikki nuqtadan keyin bellashuv kodi kelishi mumkin
@dp.callback_query(F.data.regexp(r"^(go|sub)(:|$)"))
async def on_go(c: CallbackQuery, bot: Bot):
    action, _, token = c.data.partition(":")
    uid = c.from_user.id
    if uid in sessions:
        await c.answer("Test ketyapti.")
        return
    if action == "sub" and await subscribed(bot, uid) is False:
        await c.answer("Hali obuna bo'lmagansiz. Avval kanalga a'zo bo'ling.", show_alert=True)
        return
    await c.answer()
    await ensure_home(bot, uid)
    await request_test(bot, uid, token)


def saved_name(uid):
    row = db.execute("SELECT name FROM users WHERE user_id = ?", (uid,)).fetchone()
    return row[0] if row else ""


async def ask_name(bot, uid, token, text="✍️ Ism va familiyangizni yozing.\nMasalan: Ali Valiyev"):
    waiting_name[uid] = token
    await show(bot, uid, "temp", lambda: bot.send_message(uid, text))


@dp.message(Command("ism"))
async def cmd_name(m: Message, bot: Bot):
    await wipe(m)
    if m.from_user.id in sessions:
        await busy_note(bot, m.from_user.id)
        return
    await ask_name(bot, m.from_user.id, None)


@dp.message(lambda m: m.from_user.id in waiting_name)
async def on_name(m: Message, bot: Bot):
    uid, name = m.from_user.id, card_name(m.text or "")
    words = name.split()
    await wipe(m)
    if len(words) < 2 or any(sum(ch.isalpha() for ch in w) < 2 for w in words[:2]):
        await ask_name(bot, uid, waiting_name[uid], "Ism va familiyangizni birga, harflar bilan yozing.\nMasalan: Ali Valiyev")
        return
    db.execute("INSERT OR REPLACE INTO users VALUES(?, ?)", (uid, name))
    db.commit()
    token = waiting_name.pop(uid)
    if token is None:
        await show(bot, uid, "temp", lambda: bot.send_message(uid, f"✅ Saqlandi: {name}"))
    else:
        await begin(bot, uid, token)


async def begin(bot, uid, token):
    """Testni boshlaydi; token bo'lsa, bellashuvdagi o'sha savollar bilan."""
    if uid in sessions:
        return                      # tugma ikki marta bosildi
    owner = duel_owner(token, uid)
    s = Session(secrets.token_hex(4), saved_name(uid), [], shown=time.monotonic(),
                duel=token if owner else "", seed=int(owner[3]) if owner else secrets.randbits(48))
    sessions[uid] = s
    s.questions = await asyncio.to_thread(puzzles.make_test, random.Random(s.seed))
    await advance(bot, uid, s)


@dp.callback_query(F.data.startswith("a:"))
async def on_answer(c: CallbackQuery, bot: Bot):
    _, sid, index, choice = c.data.split(":")
    s = sessions.get(c.from_user.id)
    if not s or s.id != sid:
        await c.answer("Bu test tugagan. Yangisini boshlang.", show_alert=True)
        return
    if not s.open or s.index != int(index):
        await c.answer()
        return
    s.open = False                  # await'dan oldin: ikki marta hisoblanmaydi
    s.missed = 0
    s.timer.cancel()
    q = s.questions[s.index]
    if int(choice) == q.answer:
        left = max(0, 1 - (time.monotonic() - s.shown) / LIMIT[q.level])
        s.raw += WEIGHT[q.level] * (1 + .15 * left)
        s.correct += 1
    await c.answer("Qabul qilindi")
    await clear(bot, c.from_user.id, ("note",))
    await advance(bot, c.from_user.id, s)


async def expire(bot, uid, s, index):
    await asyncio.sleep(LIMIT[s.questions[index].level] + GRACE)
    if sessions.get(uid) is s and s.open and s.index == index:
        s.open = False
        s.missed += 1
        if s.missed < 3:
            await advance(bot, uid, s, late=True)
            return
        # odam ketib qolgan: natija saqlanmaydi, shkala buzilmaydi
        del sessions[uid]
        try:
            await show(bot, uid, "temp", lambda: bot.send_message(
                uid, "⏸ 3 ta savol javobsiz qoldi, test to'xtatildi.", reply_markup=RETRY_KB))
        except TelegramAPIError as e:
            logging.warning("xabar yuborilmadi: %s", e)


async def advance(bot, uid, s, late=False):
    """Keyingi savolni ko'rsatadi yoki natijani chiqaradi."""
    try:
        if s.index + 1 == len(s.questions):
            await finish(bot, uid, s)
            return
        s.index += 1
        q, total = s.questions[s.index], len(s.questions)
        photo = BufferedInputFile(await asyncio.to_thread(puzzles.render_question, q, s.index + 1, total), "savol.png")
        caption = ("⌛️ Vaqt tugadi, keyingisi.\n" if late else "") + \
            f"<b>Savol {s.index + 1}/{total}</b> · ⏱ {LIMIT[q.level]} soniya\n\"?\" o'rniga qaysi rasm mos?"
        kb = answer_keyboard(s)
        if sessions.get(uid) is not s:
            return                  # shu orada /start bosilgan
        if s.message is None:
            s.message = await show(bot, uid, "temp", lambda: bot.send_photo(
                uid, photo, caption=caption, parse_mode="HTML", reply_markup=kb))
        else:
            media = InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML")
            await call(lambda: bot.edit_message_media(media=media, chat_id=uid, message_id=s.message.message_id,
                                                      reply_markup=kb))
        if sessions.get(uid) is not s:
            return                  # shu orada /start bosilgan
        s.shown, s.open = time.monotonic(), True
        s.timer = asyncio.create_task(expire(bot, uid, s, s.index))
    except Exception as e:          # bot bloklangan, xabar o'chirilgan va h.k.: test osilib qolmasin
        logging.warning("test to'xtadi: %s", e, exc_info=not isinstance(e, TelegramAPIError))
        if sessions.get(uid) is s:
            del sessions[uid]


async def finish(bot, uid, s):
    if sessions.get(uid) is s:
        del sessions[uid]
    others = first_scores(uid)
    iq, total = estimate_iq(s.raw, others), len(s.questions)
    label, emoji, _ = puzzles.level(iq)
    name, token = s.name, secrets.token_urlsafe(16)
    row = db.execute("INSERT INTO results(user_id, raw, iq, correct, created, name, token, seed) VALUES(?,?,?,?,?,?,?,?)",
                     (uid, s.raw, iq, s.correct, int(time.time()), name, token, str(s.seed))).lastrowid
    db.commit()
    me = await bot.me()
    text = (f"🎉 <b>Tabriklaymiz, {html.escape(s.name)}!</b>\n{puzzles.hero(iq)[1]}\n\n🧠 Natijangiz: <b>{iq}</b>\n{emoji} Daraja: <b>{label}</b>\n\n"
            f"✅ To'g'ri javoblar: {s.correct}/{total}")
    if len(others) >= PERCENT_FROM:
        better = round(100 * sum(x < s.raw for x in others) / len(others))
        text += f"\n📊 Ishtirokchilarning {better} foizidan yaxshiroq"
    text += "\n📏 O'rtacha: 100, ko'pchilik: 85–115\n\n" + NOTE
    story = Btn(text="📱 Storyga ulashish", web_app=WebAppInfo(url=f"https://{DOMAIN}/s/{token}")) if DOMAIN \
        else Btn(text="📱 Storyga ulashish", callback_data=f"st:{row}")
    kb = InlineKeyboardMarkup(inline_keyboard=[[story], [share_button(row, me)],
                                               [Btn(text=RETRY, callback_data="go")]])
    card = BufferedInputFile(await asyncio.to_thread(puzzles.render_result, name, iq,
                                                     me.username), "natija.png")
    sent = await show(bot, uid, "result", lambda: bot.send_photo(uid, card, caption=text, parse_mode="HTML", reply_markup=kb))
    db.execute("UPDATE results SET file_id = ? WHERE id = ?", (sent.photo[-1].file_id, row))
    db.commit()
    if s.duel:
        await finish_duel(bot, uid, s, name, iq)


async def finish_duel(bot, uid, s, name, iq):
    """Ikkala tomonga natijani aytadi. Do'stning faqat birinchi urinishi hisobga olinadi."""
    owner = duel_owner(s.duel, uid)
    new = db.execute("INSERT OR IGNORE INTO duels VALUES(?, ?)", (s.duel, uid)).rowcount
    db.commit()
    if not owner or not new:
        return
    owner_id, owner_name, owner_iq, _ = owner

    def summary(rival, mine, theirs):
        head = "🏆 Siz yutdingiz!" if mine > theirs else "😅 Bu safar do'stingiz yutdi." if mine < theirs else "🤝 Durang!"
        return f"⚔️ <b>{head}</b>\n\nSiz: <b>{mine}</b>\n{html.escape(rival or DEFAULT_NAME)}: <b>{theirs}</b>"
    await show(bot, uid, "extra", lambda: bot.send_message(uid, summary(owner_name, iq, owner_iq), parse_mode="HTML"))
    await show(bot, owner_id, "extra", lambda: bot.send_message(
        owner_id, "Do'stingiz bellashuvni qabul qildi!\n\n" + summary(name, owner_iq, iq), parse_mode="HTML",
        reply_markup=RETRY_KB))


@dp.inline_query()
async def on_share(q: InlineQuery, bot: Bot):
    """Odam do'stini tanlagach chiqadigan rasm: faqat o'zining natijasi."""
    items = []
    found = find_result(q.from_user.id, q.query)
    if found:
        items.append(InlineQueryResultCachedPhoto(id=str(found[0]), photo_file_id=found[2],
                                                  caption=duel_text(found[1]),
                                                  reply_markup=friend_keyboard(await bot.me(), found[3])))
    button = None if items else InlineQueryResultsButton(text="🧠 Avval testni ishlang", start_parameter="test")
    await q.answer(items, cache_time=0, is_personal=True, button=button)


@dp.chosen_inline_result()
async def on_sent(r: ChosenInlineResult):
    """Taklif yuborildi. Telegram buni BotFather'da Inline Feedback yoqilgandagina xabar qiladi."""
    log_event(r.from_user.id, "invite")


@dp.callback_query(F.data.startswith("fw:"))
async def on_forward(c: CallbackQuery, bot: Bot):
    """Inline Mode o'chiq bo'lganda: tayyor xabar, uni do'stga uzatish kerak."""
    uid = c.from_user.id
    found = find_result(uid, c.data[3:])
    if not found:
        await c.answer("Avval testni ishlang.", show_alert=True)
        return
    await c.answer()
    kb = friend_keyboard(await bot.me(), found[3])
    await show(bot, uid, "extra", lambda: bot.send_photo(uid, found[2], caption=duel_text(found[1]), reply_markup=kb))
    await show(bot, uid, "extra", lambda: bot.send_message(uid, "☝️ Shu xabarni do'stingizga uzating (Forward)."))


# ---------- story ----------
def story_row(where, args):
    return db.execute(f"SELECT name, iq FROM results WHERE {where} AND token IS NOT NULL", args).fetchone()


async def story_image(bot, row):
    name, iq = row
    return await asyncio.to_thread(puzzles.render_result, name, iq, (await bot.me()).username, True)


@dp.callback_query(F.data.startswith("st:"))
async def on_story(c: CallbackQuery, bot: Bot):
    """Domen ulanmagan bo'lsa: story o'lchamidagi rasmni o'zi yuboradi."""
    await c.answer()
    row = story_row("id = ? AND user_id = ?", (int(c.data[3:]), c.from_user.id))
    if row:
        log_event(c.from_user.id, "story")
        photo = BufferedInputFile(await story_image(bot, row), "story.png")
        await show(bot, c.from_user.id, "extra", lambda: bot.send_photo(
            c.from_user.id, photo, caption="📱 Rasmni saqlab, Telegram yoki Instagram storyga qo'ying."))


PAGE = """<!DOCTYPE html><html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Storyga ulashish</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>body{margin:0;padding:16px;background:#1c2340;color:#fff;font:16px/1.5 system-ui,sans-serif;text-align:center}
img{display:block;height:62vh;margin:0 auto 16px;border-radius:16px;border:1px solid #343d6b}
button{width:100%;max-width:420px;height:52px;border:0;border-radius:14px;background:#ffd166;color:#1c2340;font:bold 17px system-ui,sans-serif}
p{color:#c3caf5;margin:12px 0}</style></head><body>
<img src="__IMG__" alt="Natija kartasi"><button id="b">Storyga ulashish</button><p id="p" aria-live="polite"></p>
<script>
const w = window.Telegram && Telegram.WebApp, p = document.getElementById("p");
if (w) { w.ready(); w.expand(); }
document.getElementById("b").onclick = () => {
  try {
    if (!w || !w.isVersionAtLeast("7.8")) throw 0;
    w.shareToStory(new URL("__IMG__", location.href).href, {text: __TEXT__});
    navigator.sendBeacon(location.pathname + "/shared");
  } catch (e) {
    p.textContent = "Bu qurilmada ochilmadi. Rasmni bosib turib saqlang va storyga o'zingiz qo'ying.";
  }
};
</script></body></html>"""


async def web_page(r):
    row = story_row("token = ?", (r.match_info["token"],))
    if not row:
        raise web.HTTPNotFound()
    text = f"{share_text(row[1])} @{(await r.app['bot'].me()).username}"
    page = PAGE.replace("__IMG__", f"/s/{r.match_info['token']}.png").replace("__TEXT__", json.dumps(text))
    return web.Response(text=page, content_type="text/html")


async def web_shared(r):
    row = db.execute("SELECT user_id FROM results WHERE token = ?", (r.match_info["token"],)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    log_event(row[0], "story")
    return web.Response(status=204)


async def web_image(r):
    row = story_row("token = ?", (r.match_info["token"],))
    if not row:
        raise web.HTTPNotFound()
    return web.Response(body=await story_image(r.app["bot"], row), content_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


async def start_web(bot, port):
    app = web.Application()
    app["bot"] = bot
    app.add_routes([web.get(r"/s/{token:[\w-]+}.png", web_image), web.get(r"/s/{token:[\w-]+}", web_page),
                    web.post(r"/s/{token:[\w-]+}/shared", web_shared)])
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    logging.info("Story sahifasi: port %s, domen %s", port, DOMAIN or "ulanmagan")
    return runner


@dp.message()
async def other(m: Message, bot: Bot):
    await wipe(m)
    if m.from_user.id in sessions:
        await busy_note(bot, m.from_user.id)
    else:
        await send_home(bot, m.from_user.id)


async def reconnect(make_request, bot, method):
    """Telegram'ga ulanib bo'lmasa, 5 martagacha qayta urinadi.
    Faqat ulanish xatosida: so'rov yetib bormagan, demak xabar ikki marta ketmaydi."""
    for wait in (0.5, 1, 2, 4):
        try:
            return await make_request(bot, method)
        except TelegramNetworkError as e:
            if "ClientConnectorError" not in str(e):
                raise
            logging.warning("Telegram'ga ulanmadi, %s soniyadan keyin qayta: %s", wait, type(method).__name__)
            await asyncio.sleep(wait)
    return await make_request(bot, method)


async def main():
    logging.basicConfig(level=logging.INFO)
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN sozlanmagan")
    dp.message.filter(F.chat.type == "private")
    bot = Bot(token)
    bot.session.middleware(reconnect)
    if CHANNEL:
        try:
            await bot.get_chat_member(CHANNEL, bot.id)
            logging.info("Obuna tekshiruvi: %s", CHANNEL)
        except TelegramAPIError as e:
            logging.error("Obuna tekshiruvi ISHLAMAYDI. Botni %s kanaliga admin qiling: %s", CHANNEL, e)
    for admin in ADMINS:
        try:
            await bot.set_my_commands([BotCommand(command="stats", description="📊 Statistika")],
                                      scope=BotCommandScopeChat(chat_id=admin))
        except TelegramAPIError as e:
            logging.warning("admin menyusi: %s", e)
    logging.info("Statistika adminlari: %s", len(ADMINS))
    reports = asyncio.create_task(report_loop(bot))
    runner = await start_web(bot, int(os.getenv("PORT", "8080")))
    try:
        await dp.start_polling(bot)
    finally:
        reports.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
