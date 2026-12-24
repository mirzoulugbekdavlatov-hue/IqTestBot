"""IQ uslubidagi mantiq testi boti. Sozlama: BOT_TOKEN (majburiy), DB_PATH (ixtiyoriy)."""
import asyncio
import html
import logging
import os
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass, field
from statistics import NormalDist
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import CommandStart
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton as Btn,
                           InlineKeyboardMarkup, InlineQuery, InlineQueryResultCachedPhoto,
                           InlineQueryResultsButton, InputMediaPhoto, Message,
                           SwitchInlineQueryChosenChat)

import puzzles

LIMIT = {1: 30, 2: 45, 3: 60}      # savolga beriladigan soniya: oson, o'rta, qiyin
WEIGHT = {1: 1, 2: 2, 3: 3}        # savol bali
GRACE = 2                          # internet sekinligi uchun qo'shimcha soniya
PERCENT_FROM = 30                  # shuncha odamdan keyin "necha foizdan yaxshi" chiqadi
CALIBRATE_FROM = 300               # shuncha odamdan keyin IQ haqiqiy natijalarga qarab hisoblanadi
# Boshlang'ich shkala (bal -> IQ). Bu taxmin, 300 kishidan keyin ishlatilmaydi.
SCALE = [(0, 72), (3.5, 82), (11, 100), (16, 115), (20, 130), (23, 142)]
NOTE = "ℹ️ <i>Bu sizning taxminiy IQ darajangiz, rasmiy natija emas.</i>"

dp = Dispatcher()
db = sqlite3.connect(os.getenv("DB_PATH", "results.db"))
db.execute("CREATE TABLE IF NOT EXISTS results(id INTEGER PRIMARY KEY, user_id INTEGER, raw REAL, "
           "iq INTEGER, correct INTEGER, created INTEGER, file_id TEXT)")
if "file_id" not in [c[1] for c in db.execute("PRAGMA table_info(results)")]:   # eski baza uchun
    db.execute("ALTER TABLE results ADD COLUMN file_id TEXT")
db.commit()


@dataclass
class Session:
    id: str
    name: str
    questions: list
    index: int = -1
    raw: float = 0
    correct: int = 0
    missed: int = 0                # ketma-ket javobsiz savollar
    shown: float = 0
    open: bool = False             # savol javob kutyaptimi
    message: Message | None = None
    timer: asyncio.Task | None = field(default=None, repr=False)


sessions: dict[int, Session] = {}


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
    name = unicodedata.normalize("NFKC", name)
    name = "".join(ch for ch in name if ord(ch) < 0x530 and (ch.isalpha() or ch in " '-.’‘"))
    return " ".join(name.split())[:32]


def share_text(iq):
    return f"🧠 Mening taxminiy IQ darajam: {iq} ({puzzles.level(iq)[0]}). Seniki nechchi?"


def start_keyboard(text="🧠 Testni boshlash"):
    return InlineKeyboardMarkup(inline_keyboard=[[Btn(text=text, callback_data="go")]])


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


@dp.message(CommandStart())
async def cmd_start(m: Message):
    await m.answer(
        "🧠 <b>IQ darajangizni bilib oling!</b>\n\n"
        "• 10 ta rasmli savol, har safar yangi\n"
        "• Har savolga 30–60 soniya\n"
        "• Oxirida IQ natijangiz chiqadi\n\n"
        "Har rasmda bitta katak bo'sh. Qoidani toping va mos variantni tanlang.",
        parse_mode="HTML", reply_markup=start_keyboard())


@dp.callback_query(F.data == "go")
async def on_go(c: CallbackQuery, bot: Bot):
    await c.answer()
    uid = c.from_user.id
    old = sessions.get(uid)
    if old and time.monotonic() - old.shown < 3:
        return                      # tugma ikki marta bosildi
    if old:
        old.open = False
        if old.timer:
            old.timer.cancel()
    s = Session(secrets.token_hex(4), c.from_user.full_name, [], shown=time.monotonic())
    sessions[uid] = s
    s.questions = await asyncio.to_thread(puzzles.make_test)
    await advance(bot, uid, s)


@dp.callback_query(F.data.startswith("a:"))
async def on_answer(c: CallbackQuery, bot: Bot):
    _, sid, index, choice = c.data.split(":")
    s = sessions.get(c.from_user.id)
    if not s or s.id != sid:
        await c.answer("Bu test tugagan. /start ni bosing.", show_alert=True)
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
            await call(lambda: bot.edit_message_reply_markup(chat_id=uid, message_id=s.message.message_id,
                                                             reply_markup=None))
            await call(lambda: bot.send_message(uid, "⏸ 3 ta savol javobsiz qoldi, test to'xtatildi.",
                                                reply_markup=start_keyboard("🔄 Qaytadan boshlash")))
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
        if s.message is None:
            s.message = await call(lambda: bot.send_photo(uid, photo, caption=caption, parse_mode="HTML",
                                                          reply_markup=kb))
        else:
            media = InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML")
            await call(lambda: bot.edit_message_media(media=media, chat_id=uid, message_id=s.message.message_id,
                                                      reply_markup=kb))
        if sessions.get(uid) is not s:
            return                  # shu orada yangi test boshlangan
        s.shown, s.open = time.monotonic(), True
        s.timer = asyncio.create_task(expire(bot, uid, s, s.index))
    except TelegramAPIError as e:   # bot bloklangan, xabar o'chirilgan va h.k.
        logging.warning("test to'xtadi: %s", e)
        if sessions.get(uid) is s:
            del sessions[uid]


async def finish(bot, uid, s):
    if sessions.get(uid) is s:
        del sessions[uid]
    others = first_scores(uid)
    iq, total = estimate_iq(s.raw, others), len(s.questions)
    label, emoji, _ = puzzles.level(iq)
    row = db.execute("INSERT INTO results(user_id, raw, iq, correct, created) VALUES(?,?,?,?,?)",
                     (uid, s.raw, iq, s.correct, int(time.time()))).lastrowid
    db.commit()
    me = await bot.me()
    text = (f"<b>{html.escape(s.name)}, natijangiz: {iq}</b>\n{emoji} Daraja: <b>{label}</b>\n\n"
            f"✅ To'g'ri javoblar: {s.correct}/{total}")
    if len(others) >= PERCENT_FROM:
        better = round(100 * sum(x < s.raw for x in others) / len(others))
        text += f"\n📊 Ishtirokchilarning {better} foizidan yaxshiroq"
    text += "\n📏 O'rtacha: 100, ko'pchilik: 85–115\n\n" + NOTE
    if me.supports_inline_queries:   # rasm bilan ulashish
        share = Btn(text="📤 Do'stimga yuborish", switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
            query=str(row), allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True))
    else:                            # BotFather'da Inline Mode yoqilmagan: faqat matn va havola
        share = Btn(text="📤 Do'stimga yuborish", url="https://t.me/share/url?url=" +
                    quote(f"https://t.me/{me.username}") + "&text=" + quote(share_text(iq)))
    kb = InlineKeyboardMarkup(inline_keyboard=[[share], [Btn(text="🔄 Yana urinish", callback_data="go")]])
    card = BufferedInputFile(await asyncio.to_thread(puzzles.render_result, card_name(s.name), iq, s.correct, total,
                                                     me.username), "natija.png")
    await call(lambda: bot.edit_message_reply_markup(chat_id=uid, message_id=s.message.message_id, reply_markup=None))
    sent = await call(lambda: bot.send_photo(uid, card, caption=text, parse_mode="HTML", reply_markup=kb))
    db.execute("UPDATE results SET file_id = ? WHERE id = ?", (sent.photo[-1].file_id, row))
    db.commit()


@dp.inline_query()
async def on_share(q: InlineQuery, bot: Bot):
    """Odam do'stini tanlagach, o'zining natija kartasi chiqadi (birovniki emas)."""
    wanted = int(q.query) if q.query.isdecimal() and len(q.query) < 16 else 0
    found = db.execute("SELECT id, iq, file_id FROM results WHERE user_id = ? AND file_id IS NOT NULL "
                       "ORDER BY id = ? DESC, id DESC LIMIT 1", (q.from_user.id, wanted)).fetchone()
    if not found:
        await q.answer([], cache_time=0, is_personal=True,
                       button=InlineQueryResultsButton(text="🧠 Avval testni ishlang", start_parameter="test"))
        return
    row, iq, file_id = found
    link = f"https://t.me/{(await bot.me()).username}?start=dost"
    kb = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="🧠 Men ham sinab ko'raman", url=link)]])
    await q.answer([InlineQueryResultCachedPhoto(id=str(row), photo_file_id=file_id, caption=share_text(iq),
                                                 reply_markup=kb)], cache_time=0, is_personal=True)


@dp.message()
async def other(m: Message):
    await m.answer("Testni boshlash uchun tugmani bosing 👇", reply_markup=start_keyboard())


async def main():
    logging.basicConfig(level=logging.INFO)
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN sozlanmagan")
    dp.message.filter(F.chat.type == "private")
    await dp.start_polling(Bot(token))


if __name__ == "__main__":
    asyncio.run(main())
