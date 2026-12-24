"""IQ uslubidagi mantiq testi boti.
Sozlama: BOT_TOKEN (majburiy), DB_PATH, CHANNEL (ixtiyoriy).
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
from statistics import NormalDist
from urllib.parse import quote

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BufferedInputFile, CallbackQuery, ForceReply, FSInputFile, InlineKeyboardButton as Btn,
                           InlineKeyboardMarkup, InlineQuery, InlineQueryResultCachedPhoto,
                           InlineQueryResultsButton, InputMediaPhoto, Message, WebAppInfo,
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
DEFAULT_NAME = "Do'stingiz"
CHANNEL = os.getenv("CHANNEL", "@IELTS_UlugbekDavlatov").strip()   # bo'sh bo'lsa, obuna so'ralmaydi
SHARE = "⚔️ Do'stim bilan bellashish"
RETRY = "🔄 Yana urinish"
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


def start_keyboard(text="🧠 IQ darajamni aniqlash"):
    return InlineKeyboardMarkup(inline_keyboard=[[Btn(text=text, callback_data="go")],
                                                 [Btn(text="📚 IQ haqida ma'lumot", callback_data="info")]])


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
    if not CHANNEL:
        return True
    try:
        m = await call(lambda: bot.get_chat_member(CHANNEL, uid))
    except TelegramAPIError as e:    # bot kanalda admin emas: odamlar to'xtab qolmasin
        logging.error("Obuna tekshirilmadi. Botni %s kanaliga admin qiling: %s", CHANNEL, e)
        return True
    return m.status in ("creator", "administrator", "member") or bool(getattr(m, "is_member", False))


def share_button(row, me):
    """Natijani do'stga yuborish. Inline Mode o'chiq bo'lsa, uzatiladigan xabar yuboriladi."""
    if me.supports_inline_queries:
        return Btn(text=SHARE, switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
            query=str(row), allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True))
    return Btn(text=SHARE, callback_data=f"fw:{row}")


async def send_logo(bot, uid, **kw):
    """Start rasmini yuboradi; birinchi safar yuklab, keyin Telegram'dagi nusxasini ishlatadi."""
    row = db.execute("SELECT value FROM settings WHERE key = 'invite'").fetchone()
    saved = row[0] if row else None
    sent = await call(lambda: bot.send_photo(uid, saved or FSInputFile(puzzles.LOGO), **kw))
    if not saved:
        db.execute("INSERT OR REPLACE INTO settings VALUES('invite', ?)", (sent.photo[-1].file_id,))
        db.commit()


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


@dp.message(CommandStart())
async def cmd_start(m: Message, bot: Bot, command: CommandObject):
    token = command.args[2:] if (command.args or "").startswith("d_") else ""
    owner = duel_owner(token, m.from_user.id)
    waiting_name.pop(m.from_user.id, None)
    if owner:
        kb = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="⚔️ Bellashuvni boshlash", callback_data=f"go:{token}")]])
        await send_logo(bot, m.chat.id, parse_mode="HTML", reply_markup=kb, caption=(
            f"⚔️ <b>{html.escape(owner[1] or DEFAULT_NAME)} sizni bellashuvga chaqirdi!</b>\n\n"
            f"Uning natijasi: <b>{owner[2]}</b>\n"
            "Sizga ham o'sha 10 ta rasmli savol tushadi. Yuta olasizmi?"))
        return
    await send_logo(
        bot, m.chat.id, parse_mode="HTML", reply_markup=start_keyboard(), caption=
        "🧠 <b>IQ darajangizni bilib oling!</b>\n\n"
        "• 10 ta rasmli savol, har safar yangi\n"
        "• Har savolga 30–60 soniya\n"
        "• Oxirida IQ natijangiz chiqadi\n\n"
        "Har rasmda bitta katak bo'sh. Qoidani toping va mos variantni tanlang.")


@dp.callback_query(F.data == "info")
async def on_info(c: CallbackQuery, bot: Bot):
    await c.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="🧠 IQ darajamni aniqlash", callback_data="go")]])
    await call(lambda: bot.send_message(c.from_user.id, INFO, parse_mode="HTML", reply_markup=kb))


# "go" - boshlash, "sub" - "Obuna bo'ldim"; ikki nuqtadan keyin bellashuv kodi kelishi mumkin
@dp.callback_query(F.data.regexp(r"^(go|sub)(:|$)"))
async def on_go(c: CallbackQuery, bot: Bot):
    action, _, token = c.data.partition(":")
    uid = c.from_user.id
    if not await subscribed(bot, uid):
        if action == "sub":
            await c.answer("Hali obuna bo'lmagansiz. Avval kanalga a'zo bo'ling.", show_alert=True)
            return
        await c.answer()
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [Btn(text="📢 Kanalga obuna bo'lish", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
            [Btn(text="✅ Obuna bo'ldim, boshlash", callback_data=f"sub:{token}")]])
        await call(lambda: bot.send_message(
            uid, "📢 Testni boshlash uchun avval kanalimizga obuna bo'ling, keyin pastdagi tugmani bosing.",
            reply_markup=kb))
        return
    await c.answer()
    if saved_name(uid):
        await begin(bot, uid, token)
    else:
        await ask_name(bot, uid, token)


def saved_name(uid):
    row = db.execute("SELECT name FROM users WHERE user_id = ?", (uid,)).fetchone()
    return row[0] if row else ""


async def ask_name(bot, uid, token, text="✍️ Ism va familiyangizni yozing.\nMasalan: Ali Valiyev"):
    waiting_name[uid] = token
    await call(lambda: bot.send_message(uid, text, reply_markup=ForceReply(input_field_placeholder="Ism Familiya")))


@dp.message(Command("ism"))
async def cmd_name(m: Message, bot: Bot):
    await ask_name(bot, m.from_user.id, None)


@dp.message(lambda m: m.from_user.id in waiting_name)
async def on_name(m: Message, bot: Bot):
    uid, name = m.from_user.id, card_name(m.text or "")
    words = name.split()
    if len(words) < 2 or any(sum(ch.isalpha() for ch in w) < 2 for w in words[:2]):
        await ask_name(bot, uid, waiting_name[uid], "Ism va familiyangizni birga, harflar bilan yozing.\nMasalan: Ali Valiyev")
        return
    db.execute("INSERT OR REPLACE INTO users VALUES(?, ?)", (uid, name))
    db.commit()
    token = waiting_name.pop(uid)
    if token is None:
        await m.answer(f"✅ Saqlandi: {name}", reply_markup=start_keyboard())
    else:
        await begin(bot, uid, token)


async def begin(bot, uid, token):
    """Testni boshlaydi; token bo'lsa, bellashuvdagi o'sha savollar bilan."""
    owner = duel_owner(token, uid)
    old = sessions.get(uid)
    if old and time.monotonic() - old.shown < 3:
        return                      # tugma ikki marta bosildi
    if old:
        old.open = False
        if old.timer:
            old.timer.cancel()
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
    await call(lambda: bot.edit_message_reply_markup(chat_id=uid, message_id=s.message.message_id, reply_markup=None))
    sent = await call(lambda: bot.send_photo(uid, card, caption=text, parse_mode="HTML", reply_markup=kb))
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
    await call(lambda: bot.send_message(uid, summary(owner_name, iq, owner_iq), parse_mode="HTML"))
    again = InlineKeyboardMarkup(inline_keyboard=[[Btn(text=RETRY, callback_data="go")]])
    await call(lambda: bot.send_message(owner_id, "Do'stingiz bellashuvni qabul qildi!\n\n" +
                                        summary(name, owner_iq, iq), parse_mode="HTML", reply_markup=again))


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
    await call(lambda: bot.send_photo(uid, found[2], caption=duel_text(found[1]), reply_markup=kb))
    await call(lambda: bot.send_message(uid, "☝️ Shu xabarni do'stingizga uzating (Forward)."))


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
        photo = BufferedInputFile(await story_image(bot, row), "story.png")
        await call(lambda: bot.send_photo(c.from_user.id, photo,
                                          caption="📱 Rasmni saqlab, Telegram yoki Instagram storyga qo'ying."))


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


async def web_image(r):
    row = story_row("token = ?", (r.match_info["token"],))
    if not row:
        raise web.HTTPNotFound()
    return web.Response(body=await story_image(r.app["bot"], row), content_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


async def start_web(bot, port):
    app = web.Application()
    app["bot"] = bot
    app.add_routes([web.get(r"/s/{token:[\w-]+}.png", web_image), web.get(r"/s/{token:[\w-]+}", web_page)])
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    logging.info("Story sahifasi: port %s, domen %s", port, DOMAIN or "ulanmagan")
    return runner


@dp.message()
async def other(m: Message):
    await m.answer("Kerakli tugmani tanlang 👇", reply_markup=start_keyboard())


async def main():
    logging.basicConfig(level=logging.INFO)
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN sozlanmagan")
    dp.message.filter(F.chat.type == "private")
    bot = Bot(token)
    if CHANNEL:
        try:
            await bot.get_chat_member(CHANNEL, bot.id)
            logging.info("Obuna tekshiruvi: %s", CHANNEL)
        except TelegramAPIError as e:
            logging.error("Obuna tekshiruvi ISHLAMAYDI. Botni %s kanaliga admin qiling: %s", CHANNEL, e)
    runner = await start_web(bot, int(os.getenv("PORT", "8080")))
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
