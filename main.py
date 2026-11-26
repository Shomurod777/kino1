"""
KINO ZONE — kengaytirilgan Telegram kino/serial bot
Python 3.10+

O'rnatish:
    py -m pip install -r requirements.txt

Ishga tushirish:
    1. .env.example faylini .env deb nomlang va qiymatlarni to'ldiring.
    2. python main.py

Admin buyruqlari:
    /admin       — admin panel
    /addmovie    — kino qo'shish
    /addseries   — serial qo'shish
    /addepisode  — serialga qism qo'shish
    /stats       — statistika
    /broadcast   — xabar tarqatish
    /cancel      — joriy amalni bekor qilish

Bot SQLite bazasidan foydalanadi. Baza avtomatik yaratiladi.
Faqat tarqatish huquqiga ega bo'lgan kino va videolarni joylang.
"""

import asyncio
import html
import logging
import os
import random
from datetime import datetime
from typing import Optional

import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, Update, InlineKeyboardMarkup, ReplyKeyboardMarkup,
    KeyboardButton, InlineKeyboardButton
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

# ───────────────────── CONFIG ─────────────────────

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
REQUIRED_CHANNEL = os.getenv("REQUIRED_CHANNEL", "").strip()  # @kanal yoki bo'sh
ADMIN_CONTACT = os.getenv("ADMIN_CONTACT", "").strip()        # @admin_username
DB_PATH = os.getenv("DB_PATH", "kino_zone.db")
PAGE_SIZE = 7
BROADCAST_DELAY = 0.05

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
log = logging.getLogger("kino_zone")
SEARCH_QUERIES = {}

bot = Bot(
    token=BOT_TOKEN or "000000:PLACEHOLDER",
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
dp = Dispatcher(storage=MemoryStorage())

# ───────────────────── STATES ─────────────────────

class SearchFlow(StatesGroup):
    query = State()

class MovieFlow(StatesGroup):
    title = State()
    description = State()
    year = State()
    genre = State()
    country = State()
    language = State()
    quality = State()
    video = State()
    poster = State()

class SeriesFlow(StatesGroup):
    title = State()
    description = State()
    year = State()
    genre = State()

class EpisodeFlow(StatesGroup):
    series_id = State()
    season = State()
    number = State()
    title = State()
    video = State()

class BroadcastFlow(StatesGroup):
    content = State()

class DeleteFlow(StatesGroup):
    movie_id = State()

class EditFlow(StatesGroup):
    waiting_value = State()

# ───────────────────── DATABASE ─────────────────────

async def db():
    conn = await aiosqlite.connect(DB_PATH)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA foreign_keys = ON")
    return conn

async def init_db():
    conn = await db()
    await conn.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY,
        full_name TEXT NOT NULL,
        username TEXT,
        joined_at TEXT NOT NULL,
        is_blocked INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS movies(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        year TEXT DEFAULT '',
        genre TEXT DEFAULT '',
        country TEXT DEFAULT '',
        language TEXT DEFAULT '',
        quality TEXT DEFAULT '',
        video_id TEXT NOT NULL,
        poster_id TEXT,
        added_at TEXT NOT NULL,
        views INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS favorites(
        user_id INTEGER NOT NULL,
        movie_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(user_id,movie_id),
        FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE,
        FOREIGN KEY(movie_id) REFERENCES movies(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS history(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        movie_id INTEGER NOT NULL,
        watched_at TEXT NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE,
        FOREIGN KEY(movie_id) REFERENCES movies(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS series(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        year TEXT DEFAULT '',
        genre TEXT DEFAULT '',
        added_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS episodes(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        series_id INTEGER NOT NULL,
        season INTEGER NOT NULL DEFAULT 1,
        number INTEGER NOT NULL,
        title TEXT DEFAULT '',
        video_id TEXT NOT NULL,
        added_at TEXT NOT NULL,
        FOREIGN KEY(series_id) REFERENCES series(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_movies_title ON movies(title);
    CREATE INDEX IF NOT EXISTS idx_movies_views ON movies(views);
    CREATE INDEX IF NOT EXISTS idx_episodes_series ON episodes(series_id,season,number);
    CREATE INDEX IF NOT EXISTS idx_favorites_user ON favorites(user_id);
    CREATE INDEX IF NOT EXISTS idx_history_user ON history(user_id,watched_at);
    CREATE INDEX IF NOT EXISTS idx_users_blocked ON users(is_blocked);
    """)
    await conn.commit()
    await conn.close()

async def fetchone(query, params=()):
    conn = await db()
    cur = await conn.execute(query, params)
    row = await cur.fetchone()
    await cur.close()
    await conn.close()
    return row

async def fetchall(query, params=()):
    conn = await db()
    cur = await conn.execute(query, params)
    rows = await cur.fetchall()
    await cur.close()
    await conn.close()
    return rows

async def execute(query, params=()):
    conn = await db()
    cur = await conn.execute(query, params)
    await conn.commit()
    result = cur.lastrowid
    await cur.close()
    await conn.close()
    return result

def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def esc(value):
    return html.escape(str(value or ""), quote=False)


def escape_like(value: str) -> str:
    """Escape SQL LIKE wildcard characters before using user text in a query."""
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def valid_year(value: str) -> bool:
    if value == "-":
        return True
    return value.isdigit() and 1880 <= int(value) <= datetime.now().year + 5

async def register_user(user):
    await execute(
        """INSERT INTO users(user_id,full_name,username,joined_at)
        VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
        full_name=excluded.full_name, username=excluded.username""",
        (user.id, user.full_name, user.username, now())
    )

def admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

# ───────────────────── KEYBOARDS ─────────────────────

def main_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🎬 Kinolar"), KeyboardButton(text="📺 Seriallar")],
            [KeyboardButton(text="🔥 Top kinolar"), KeyboardButton(text="🆕 Yangi kinolar")],
            [KeyboardButton(text="🔎 Qidirish"), KeyboardButton(text="🎲 Tasodifiy kino")],
            [KeyboardButton(text="⭐ Sevimlilar"), KeyboardButton(text="🕘 Tarix")],
            [KeyboardButton(text="👤 Profil"), KeyboardButton(text="📩 Admin")],
        ],
        resize_keyboard=True,
        input_field_placeholder="KINO ZONE — bo'limni tanlang"
    )

def admin_menu():
    b = InlineKeyboardBuilder()
    b.button(text="➕ Kino qo'shish", callback_data="adm:addmovie")
    b.button(text="➕ Serial qo'shish", callback_data="adm:addseries")
    b.button(text="➕ Qism qo'shish", callback_data="adm:addepisode")
    b.button(text="✏️ Kino tahrirlash", callback_data="adm:editmovie")
    b.button(text="🗑 Kino o'chirish", callback_data="adm:delmovie")
    b.button(text="📊 Statistika", callback_data="adm:stats")
    b.button(text="📣 Xabar tarqatish", callback_data="adm:broadcast")
    b.button(text="📚 Kontent ro'yxati", callback_data="adm:content")
    b.adjust(2, 1, 2, 2, 1)
    return b.as_markup()

def sub_keyboard():
    b = InlineKeyboardBuilder()
    channel = REQUIRED_CHANNEL.lstrip("@")
    b.button(text="📢 Kanalga obuna bo'lish", url=f"https://t.me/{channel}")
    b.button(text="✅ Tekshirish", callback_data="sub:check")
    b.adjust(1)
    return b.as_markup()

def movie_list_keyboard(rows, page, total, section):
    b = InlineKeyboardBuilder()
    for row in rows:
        b.button(text=f"🎬 {row['title']}", callback_data=f"movie:{row['id']}:{page}:{section}")
    if page > 0:
        b.button(text="⬅️ Oldingi", callback_data=f"list:{section}:{page-1}")
    if (page + 1) * PAGE_SIZE < total:
        b.button(text="Keyingi ➡️", callback_data=f"list:{section}:{page+1}")
    b.adjust(1)
    return b.as_markup()

def movie_actions(movie_id, section="all", page=0, favorite=False):
    b = InlineKeyboardBuilder()
    b.button(
        text="💔 Sevimlidan olib tashlash" if favorite else "⭐ Sevimliga qo'shish",
        callback_data=f"fav:{movie_id}:{section}:{page}"
    )
    b.button(text="▶️ Kinoni ko'rish", callback_data=f"watch:{movie_id}")
    b.button(text="🎲 O'xshash tasodifiy kino", callback_data=f"random:{movie_id}")
    b.button(text="⬅️ Ro'yxatga qaytish", callback_data=f"list:{section}:{page}")
    b.adjust(1)
    return b.as_markup()

# ───────────────────── SUBSCRIPTION ─────────────────────

async def subscribed(user_id: int) -> bool:
    if not REQUIRED_CHANNEL:
        return True
    try:
        member = await bot.get_chat_member(REQUIRED_CHANNEL, user_id)
        return member.status in ("creator", "administrator", "member")
    except Exception as e:
        log.warning("Subscription check failed: %s", e)
        return False

async def gate_message(message: Message) -> bool:
    if await subscribed(message.from_user.id):
        return True
    await message.answer(
        "🔐 <b>KINO ZONE</b> botidan foydalanish uchun kanalga obuna bo'ling.",
        reply_markup=sub_keyboard()
    )
    return False

async def gate_callback(callback: CallbackQuery) -> bool:
    if await subscribed(callback.from_user.id):
        return True
    await callback.answer("Avval kanalga obuna bo'ling.", show_alert=True)
    return False

# ───────────────────── MOVIES ─────────────────────

async def list_movies(target, section="all", page=0, query=None):
    offset = page * PAGE_SIZE
    where = ""
    params = []
    if section == "favorites":
        where = "JOIN favorites f ON f.movie_id=m.id WHERE f.user_id=?"
        params.append(target.from_user.id)
    elif section == "history":
        where = "JOIN (SELECT movie_id,MAX(watched_at) w FROM history WHERE user_id=? GROUP BY movie_id) h ON h.movie_id=m.id"
        params.append(target.from_user.id)
    elif query is not None:
        SEARCH_QUERIES[target.from_user.id] = query
        where = (
            "WHERE (m.title LIKE ? ESCAPE '!' OR m.genre LIKE ? ESCAPE '!' "
            "OR m.year LIKE ? ESCAPE '!' OR m.country LIKE ? ESCAPE '!')"
        )
        p = f"%{escape_like(query.strip())}%"
        params.extend([p, p, p, p])
        section = "search"
    order = "m.views DESC,m.id DESC" if section == "top" else "m.id DESC"
    if section == "history":
        order = "h.w DESC"
    count_sql = "SELECT COUNT(*) n FROM movies m " + where
    data_sql = "SELECT m.* FROM movies m " + where + f" ORDER BY {order} LIMIT ? OFFSET ?"
    total_row = await fetchone(count_sql, tuple(params))
    rows = await fetchall(data_sql, tuple(params + [PAGE_SIZE, offset]))
    total = total_row["n"] if total_row else 0

    if section == "search":
        heading = "🔎 <b>Qidiruv natijalari</b>"
    else:
        heading = {
            "all": "🎬 <b>Barcha kinolar</b>",
            "top": "🔥 <b>Eng ko'p ko'rilgan kinolar</b>",
            "new": "🆕 <b>Yangi qo'shilgan kinolar</b>",
            "favorites": "⭐ <b>Sevimli kinolaringiz</b>",
            "history": "🕘 <b>Ko'rish tarixi</b>",
        }.get(section, "🎬 <b>Kinolar</b>")

    if not rows:
        text = heading + "\n\nHozircha bu bo'lim bo'sh."
        if isinstance(target, CallbackQuery):
            try:
                await target.message.edit_text(text)
            except Exception:
                await target.message.answer(text)
        else:
            await target.answer(text)
        return

    text = f"{heading}\n\nSahifa: {page+1} / {max(1, (total+PAGE_SIZE-1)//PAGE_SIZE)}"
    markup = movie_list_keyboard(rows, page, total, section)
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=markup)
    else:
        await target.answer(text, reply_markup=markup)

async def show_movie(callback: CallbackQuery, movie_id: int, page: int, section: str):
    m = await fetchone("SELECT * FROM movies WHERE id=?", (movie_id,))
    if not m:
        await callback.answer("Kino topilmadi.", show_alert=True)
        return
    fav = await fetchone(
        "SELECT 1 FROM favorites WHERE user_id=? AND movie_id=?",
        (callback.from_user.id, movie_id)
    )
    text = f"🎬 <b>{esc(m['title'])}</b>\n\n"
    if m["description"]:
        text += f"{esc(m['description'])}\n\n"
    fields = [
        ("📅 Yil", m["year"]), ("🎭 Janr", m["genre"]),
        ("🌍 Davlat", m["country"]), ("🗣 Til", m["language"]),
        ("🎞 Sifat", m["quality"]), ("👁 Ko'rishlar", m["views"])
    ]
    for label, value in fields:
        if value not in (None, ""):
            text += f"{label}: {esc(value)}\n"
    text += f"\n🆔 ID: <code>{movie_id}</code>"
    markup = movie_actions(movie_id, section, page, bool(fav))
    try:
        if m["poster_id"]:
            await callback.message.delete()
            await bot.send_photo(
                callback.from_user.id, m["poster_id"],
                caption=text, reply_markup=markup
            )
        else:
            await callback.message.edit_text(text, reply_markup=markup)
    except Exception:
        await callback.message.answer(text, reply_markup=markup)
    await callback.answer()

async def deliver_movie(callback: CallbackQuery, movie_id: int):
    m = await fetchone("SELECT * FROM movies WHERE id=?", (movie_id,))
    if not m:
        await callback.answer("Kino topilmadi.", show_alert=True)
        return
    await execute("UPDATE movies SET views=views+1 WHERE id=?", (movie_id,))
    await execute(
        "INSERT INTO history(user_id,movie_id,watched_at) VALUES(?,?,?)",
        (callback.from_user.id, movie_id, now())
    )
    caption = f"🎬 <b>{esc(m['title'])}</b>"
    if m["year"]:
        caption += f"\n📅 {esc(m['year'])}"
    if m["quality"]:
        caption += f"\n🎞 {esc(m['quality'])}"
    try:
        await bot.send_video(callback.from_user.id, m["video_id"], caption=caption)
        await callback.answer("Kino shaxsiy xabaringizga yuborildi.")
    except Exception as e:
        log.exception("Movie delivery error: %s", e)
        await callback.answer("Videoni yuborib bo'lmadi. Botga /start yuboring.", show_alert=True)

# ───────────────────── START & USER MENU ─────────────────────

@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await register_user(message.from_user)
    if not await gate_message(message):
        return
    await message.answer(
        f"Assalomu alaykum, <b>{esc(message.from_user.full_name)}</b>!\n\n"
        "🍿 <b>KINO ZONE</b> — kino va seriallar olamiga xush kelibsiz!\n"
        "Quyidagi menyudan kerakli bo'limni tanlang.",
        reply_markup=main_menu()
    )

@dp.message(Command("help"))
async def help_command(message: Message):
    await message.answer(
        "<b>KINO ZONE — yo'riqnoma</b>\n\n"
        "🎬 Kinolar — barcha kinolar ro'yxati\n"
        "🔎 Qidirish — nom, janr, yil yoki davlat bo‘yicha izlash\n"
        "⭐ Sevimlilar — saqlangan kinolar\n"
        "🕘 Tarix — ko'rilgan kinolar\n"
        "🎲 Tasodifiy kino — tasodifiy tanlov\n"
        "❌ /cancel — joriy amalni bekor qilish",
        reply_markup=main_menu()
    )

@dp.callback_query(F.data == "sub:check")
async def sub_check(callback: CallbackQuery):
    if await subscribed(callback.from_user.id):
        await callback.message.edit_text("✅ Obuna tasdiqlandi. /start ni bosing.")
    else:
        await callback.answer("Obuna aniqlanmadi. Kanalga qo'shiling.", show_alert=True)

@dp.message(F.text == "🎬 Kinolar")
async def movies(message: Message):
    if await gate_message(message):
        await list_movies(message, "all")

@dp.message(F.text == "🔥 Top kinolar")
async def top_movies(message: Message):
    if await gate_message(message):
        await list_movies(message, "top")

@dp.message(F.text == "🆕 Yangi kinolar")
async def new_movies(message: Message):
    if await gate_message(message):
        await list_movies(message, "new")

@dp.message(F.text == "⭐ Sevimlilar")
async def favorites(message: Message):
    if await gate_message(message):
        await list_movies(message, "favorites")

@dp.message(F.text == "🕘 Tarix")
async def history(message: Message):
    if await gate_message(message):
        await list_movies(message, "history")

@dp.message(F.text == "🔎 Qidirish")
async def search_start(message: Message, state: FSMContext):
    if await gate_message(message):
        await state.set_state(SearchFlow.query)
        await message.answer("🔎 Kino nomi, yili, janri yoki davlatini yozing:")

@dp.message(SearchFlow.query, F.text)
async def search_result(message: Message, state: FSMContext):
    q = message.text.strip()
    await state.clear()
    if len(q) < 2:
        await message.answer("Kamida 2 ta belgi kiriting.")
        return
    await list_movies(message, query=q)

@dp.message(F.text == "🎲 Tasodifiy kino")
async def random_movie(message: Message):
    if not await gate_message(message):
        return
    row = await fetchone("SELECT id FROM movies ORDER BY RANDOM() LIMIT 1")
    if not row:
        await message.answer("Hozircha kinolar yo'q.")
        return
    # Foydalanuvchiga callback ko'rinishidagi kino kartasini yuboramiz.
    m = await fetchone("SELECT * FROM movies WHERE id=?", (row["id"],))
    text = f"🎲 <b>Bugungi tasodifiy kino</b>\n\n🎬 <b>{esc(m['title'])}</b>\n"
    if m["year"]:
        text += f"📅 {esc(m['year'])}\n"
    if m["genre"]:
        text += f"🎭 {esc(m['genre'])}\n"
    b = InlineKeyboardBuilder()
    b.button(text="ℹ️ Batafsil", callback_data=f"movie:{m['id']}:0:all")
    await message.answer(text, reply_markup=b.as_markup())

@dp.message(F.text == "👤 Profil")
async def profile(message: Message):
    if not await gate_message(message):
        return
    u = await fetchone("SELECT * FROM users WHERE user_id=?", (message.from_user.id,))
    fav = await fetchone("SELECT COUNT(*) n FROM favorites WHERE user_id=?", (message.from_user.id,))
    hist = await fetchone("SELECT COUNT(*) n FROM history WHERE user_id=?", (message.from_user.id,))
    await message.answer(
        "👤 <b>Profil</b>\n\n"
        f"Ism: {esc(message.from_user.full_name)}\n"
        f"ID: <code>{message.from_user.id}</code>\n"
        f"⭐ Sevimlilar: {fav['n']}\n"
        f"▶️ Ko'rishlar tarixi: {hist['n']}\n"
        f"📅 A'zo bo'lgan: {esc(u['joined_at'] if u else '—')}"
    )

@dp.message(F.text == "📩 Admin")
async def contact(message: Message):
    if ADMIN_CONTACT:
        await message.answer(f"📩 Admin: {esc(ADMIN_CONTACT)}")
    else:
        await message.answer("📩 Admin bilan aloqa uchun bot egasiga murojaat qiling.")

@dp.callback_query(F.data.startswith("list:"))
async def list_page(callback: CallbackQuery):
    if not await gate_callback(callback):
        return
    _, section, page = callback.data.split(":")
    if section == "search":
        query = SEARCH_QUERIES.get(callback.from_user.id)
        if not query:
            await callback.answer("Qidiruvni qaytadan boshlang.", show_alert=True)
            return
        await list_movies(callback, section, int(page), query=query)
    else:
        await list_movies(callback, section, int(page))
    await callback.answer()

@dp.callback_query(F.data.startswith("movie:"))
async def movie_detail(callback: CallbackQuery):
    if not await gate_callback(callback):
        return
    _, movie_id, page, section = callback.data.split(":")
    await show_movie(callback, int(movie_id), int(page), section)

@dp.callback_query(F.data.startswith("watch:"))
async def watch_movie(callback: CallbackQuery):
    if await gate_callback(callback):
        await deliver_movie(callback, int(callback.data.split(":")[1]))

@dp.callback_query(F.data.startswith("fav:"))
async def toggle_favorite(callback: CallbackQuery):
    if not await gate_callback(callback):
        return
    _, movie_id, section, page = callback.data.split(":")
    movie_id, page = int(movie_id), int(page)
    found = await fetchone(
        "SELECT 1 FROM favorites WHERE user_id=? AND movie_id=?",
        (callback.from_user.id, movie_id)
    )
    if found:
        await execute("DELETE FROM favorites WHERE user_id=? AND movie_id=?", (callback.from_user.id, movie_id))
        await callback.answer("Sevimlilardan olib tashlandi.")
    else:
        await execute(
            "INSERT OR IGNORE INTO favorites(user_id,movie_id,created_at) VALUES(?,?,?)",
            (callback.from_user.id, movie_id, now())
        )
        await callback.answer("Sevimlilarga qo'shildi ⭐")
    await show_movie(callback, movie_id, page, section)

@dp.callback_query(F.data.startswith("random:"))
async def similar_random(callback: CallbackQuery):
    source_id = int(callback.data.split(":")[1])
    source = await fetchone("SELECT genre FROM movies WHERE id=?", (source_id,))
    if not source:
        await callback.answer("Kino topilmadi.", show_alert=True)
        return
    row = await fetchone(
        "SELECT id FROM movies WHERE id<>? AND genre LIKE ? ORDER BY RANDOM() LIMIT 1",
        (source_id, f"%{source['genre']}%")
    )
    if not row:
        row = await fetchone("SELECT id FROM movies WHERE id<>? ORDER BY RANDOM() LIMIT 1", (source_id,))
    if not row:
        await callback.answer("Boshqa kino topilmadi.", show_alert=True)
        return
    await show_movie(callback, row["id"], 0, "all")

# ───────────────────── SERIES ─────────────────────

@dp.message(F.text == "📺 Seriallar")
async def series_menu(message: Message):
    if not await gate_message(message):
        return
    rows = await fetchall("SELECT * FROM series ORDER BY id DESC")
    if not rows:
        await message.answer("📺 Hozircha seriallar qo'shilmagan.")
        return
    b = InlineKeyboardBuilder()
    for r in rows:
        b.button(text=f"📺 {r['title']}", callback_data=f"series:{r['id']}")
    b.adjust(1)
    await message.answer("📺 <b>Serialni tanlang:</b>", reply_markup=b.as_markup())

@dp.callback_query(F.data.startswith("series:"))
async def series_detail(callback: CallbackQuery):
    if not await gate_callback(callback):
        return
    sid = int(callback.data.split(":")[1])
    s = await fetchone("SELECT * FROM series WHERE id=?", (sid,))
    if not s:
        await callback.answer("Serial topilmadi.", show_alert=True)
        return
    eps = await fetchall(
        "SELECT * FROM episodes WHERE series_id=? ORDER BY season,number",
        (sid,)
    )
    b = InlineKeyboardBuilder()
    for ep in eps:
        label = ep["title"] or f"{ep['number']}-qism"
        b.button(
            text=f"{ep['season']}-fasl · {ep['number']}-qism — {label}",
            callback_data=f"episode:{ep['id']}"
        )
    b.adjust(1)
    text = f"📺 <b>{esc(s['title'])}</b>\n\n{esc(s['description'])}\n"
    if s["year"]:
        text += f"\n📅 {esc(s['year'])}"
    if s["genre"]:
        text += f"\n🎭 {esc(s['genre'])}"
    if not eps:
        text += "\n\nHozircha qismlar yo'q."
    await callback.message.edit_text(text, reply_markup=b.as_markup() if eps else None)
    await callback.answer()

@dp.callback_query(F.data.startswith("episode:"))
async def send_episode(callback: CallbackQuery):
    if not await gate_callback(callback):
        return
    eid = int(callback.data.split(":")[1])
    ep = await fetchone("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        await callback.answer("Qism topilmadi.", show_alert=True)
        return
    try:
        await bot.send_video(
            callback.from_user.id, ep["video_id"],
            caption=f"📺 <b>{esc(ep['title'] or 'Serial qismi')}</b>\n"
                    f"{ep['season']}-fasl · {ep['number']}-qism"
        )
        await callback.answer("Qism yuborildi.")
    except Exception:
        await callback.answer("Videoni yuborib bo'lmadi. /start yuboring.", show_alert=True)

# ───────────────────── ADMIN PANEL ─────────────────────

@dp.message(Command("admin"))
async def admin_command(message: Message):
    if not admin(message.from_user.id):
        return
    await message.answer("🛠 <b>KINO ZONE — boshqaruv paneli</b>", reply_markup=admin_menu())

@dp.callback_query(F.data.startswith("adm:"))
async def admin_actions(callback: CallbackQuery, state: FSMContext):
    if not admin(callback.from_user.id):
        await callback.answer("Sizda ruxsat yo'q.", show_alert=True)
        return
    action = callback.data.split(":")[1]
    await callback.answer()
    if action == "addmovie":
        await state.set_state(MovieFlow.title)
        await callback.message.answer("🎬 Kino nomini yuboring:")
    elif action == "addseries":
        await state.set_state(SeriesFlow.title)
        await callback.message.answer("📺 Serial nomini yuboring:")
    elif action == "addepisode":
        await begin_episode(callback.message, state)
    elif action == "delmovie":
        await state.set_state(DeleteFlow.movie_id)
        await callback.message.answer("O'chirish uchun kino ID raqamini yuboring:")
    elif action == "editmovie":
        await callback.message.answer("Tahrirlash uchun: /editmovie ID")
    elif action == "stats":
        await send_stats(callback.message)
    elif action == "broadcast":
        await state.set_state(BroadcastFlow.content)
        await callback.message.answer("Tarqatiladigan xabar yoki postni yuboring:")
    elif action == "content":
        rows = await fetchall("SELECT id,title,views FROM movies ORDER BY id DESC LIMIT 30")
        if not rows:
            await callback.message.answer("Hozircha kino yo'q.")
        else:
            text = "📚 <b>Oxirgi 30 ta kino</b>\n\n"
            text += "\n".join(f"🆔 {r['id']} — {esc(r['title'])} · 👁 {r['views']}" for r in rows)
            await callback.message.answer(text)

# Add movie wizard
@dp.message(Command("addmovie"))
async def addmovie_cmd(message: Message, state: FSMContext):
    if admin(message.from_user.id):
        await state.set_state(MovieFlow.title)
        await message.answer("Kino nomini yuboring:")

@dp.message(MovieFlow.title)
async def movie_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(MovieFlow.description)
    await message.answer("Qisqacha tavsif (bo'lmasa -):")

@dp.message(MovieFlow.description)
async def movie_description(message: Message, state: FSMContext):
    await state.update_data(description="" if message.text.strip()=="-" else message.text.strip())
    await state.set_state(MovieFlow.year)
    await message.answer("Chiqqan yil (bo'lmasa -):")

@dp.message(MovieFlow.year)
async def movie_year(message: Message, state: FSMContext):
    value = message.text.strip()
    if not valid_year(value):
        await message.answer("Yilni 1880 va hozirgi yil oralig'ida 4 xonali raqam sifatida kiriting yoki - yozing.")
        return
    await state.update_data(year="" if value == "-" else value)
    await state.set_state(MovieFlow.genre)
    await message.answer("Janr (masalan: Jangari, Drama) yoki -:")

@dp.message(MovieFlow.genre)
async def movie_genre(message: Message, state: FSMContext):
    await state.update_data(genre="" if message.text.strip()=="-" else message.text.strip())
    await state.set_state(MovieFlow.country)
    await message.answer("Davlat (bo'lmasa -):")

@dp.message(MovieFlow.country)
async def movie_country(message: Message, state: FSMContext):
    await state.update_data(country="" if message.text.strip()=="-" else message.text.strip())
    await state.set_state(MovieFlow.language)
    await message.answer("Til (bo'lmasa -):")

@dp.message(MovieFlow.language)
async def movie_language(message: Message, state: FSMContext):
    await state.update_data(language="" if message.text.strip()=="-" else message.text.strip())
    await state.set_state(MovieFlow.quality)
    await message.answer("Sifat (masalan 1080p) yoki -:")

@dp.message(MovieFlow.quality)
async def movie_quality(message: Message, state: FSMContext):
    await state.update_data(quality="" if message.text.strip()=="-" else message.text.strip())
    await state.set_state(MovieFlow.video)
    await message.answer("Endi videoni yuboring (video yoki video document):")

def get_video_id(message: Message) -> Optional[str]:
    if message.video:
        return message.video.file_id
    if message.document and (message.document.mime_type or "").startswith("video/"):
        return message.document.file_id
    return None

@dp.message(MovieFlow.video)
async def movie_video(message: Message, state: FSMContext):
    fid = get_video_id(message)
    if not fid:
        await message.answer("Video yoki video document yuboring.")
        return
    await state.update_data(video_id=fid)
    await state.set_state(MovieFlow.poster)
    await message.answer("Poster rasmini yuboring yoki postersiz saqlash uchun - yuboring:")

@dp.message(MovieFlow.poster)
async def movie_poster(message: Message, state: FSMContext):
    poster = message.photo[-1].file_id if message.photo else None
    if not poster and (not message.text or message.text.strip() != "-"):
        await message.answer("Rasm yuboring yoki postersiz saqlash uchun - yozing.")
        return
    data = await state.get_data()
    mid = await execute(
        """INSERT INTO movies(title,description,year,genre,country,language,quality,
        video_id,poster_id,added_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            data["title"], data["description"], data["year"], data["genre"],
            data["country"], data["language"], data["quality"],
            data["video_id"], poster, now()
        )
    )
    await state.clear()
    await message.answer(
        f"✅ <b>Kino bazaga qo'shildi!</b>\n🎬 {esc(data['title'])}\n🆔 ID: <code>{mid}</code>",
        reply_markup=admin_menu()
    )

# Add series
@dp.message(Command("addseries"))
async def addseries_cmd(message: Message, state: FSMContext):
    if admin(message.from_user.id):
        await state.set_state(SeriesFlow.title)
        await message.answer("Serial nomini yuboring:")

@dp.message(SeriesFlow.title)
async def series_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(SeriesFlow.description)
    await message.answer("Tavsif (bo'lmasa -):")

@dp.message(SeriesFlow.description)
async def series_description(message: Message, state: FSMContext):
    await state.update_data(description="" if message.text.strip()=="-" else message.text.strip())
    await state.set_state(SeriesFlow.year)
    await message.answer("Yil (bo'lmasa -):")

@dp.message(SeriesFlow.year)
async def series_year(message: Message, state: FSMContext):
    value = message.text.strip()
    if not valid_year(value):
        await message.answer("Yilni 1880 va hozirgi yil oralig'ida 4 xonali raqam sifatida kiriting yoki - yozing.")
        return
    await state.update_data(year="" if value == "-" else value)
    await state.set_state(SeriesFlow.genre)
    await message.answer("Janr (bo'lmasa -):")

@dp.message(SeriesFlow.genre)
async def series_genre(message: Message, state: FSMContext):
    data = await state.get_data()
    genre = "" if message.text.strip()=="-" else message.text.strip()
    sid = await execute(
        "INSERT INTO series(title,description,year,genre,added_at) VALUES(?,?,?,?,?)",
        (data["title"], data["description"], data["year"], genre, now())
    )
    await state.clear()
    await message.answer(f"✅ Serial qo'shildi: <b>{esc(data['title'])}</b> · ID {sid}", reply_markup=admin_menu())

# Add episode
async def begin_episode(message: Message, state: FSMContext):
    rows = await fetchall("SELECT id,title FROM series ORDER BY id DESC")
    if not rows:
        await message.answer("Avval /addseries orqali serial yarating.")
        return
    b = InlineKeyboardBuilder()
    for r in rows:
        b.button(text=r["title"], callback_data=f"choose_series:{r['id']}")
    b.adjust(1)
    await state.set_state(EpisodeFlow.series_id)
    await message.answer("Qaysi serialga qism qo'shamiz?", reply_markup=b.as_markup())

@dp.message(Command("addepisode"))
async def addepisode_cmd(message: Message, state: FSMContext):
    if admin(message.from_user.id):
        await begin_episode(message, state)

@dp.callback_query(F.data.startswith("choose_series:"))
async def choose_series(callback: CallbackQuery, state: FSMContext):
    if not admin(callback.from_user.id):
        await callback.answer("Ruxsat yo'q.", show_alert=True)
        return
    await state.update_data(series_id=int(callback.data.split(":")[1]))
    await state.set_state(EpisodeFlow.season)
    await callback.message.answer("Fasl raqamini yozing:")
    await callback.answer()

@dp.message(EpisodeFlow.season)
async def episode_season(message: Message, state: FSMContext):
    if not message.text.isdigit() or int(message.text)<1:
        await message.answer("Musbat raqam kiriting.")
        return
    await state.update_data(season=int(message.text))
    await state.set_state(EpisodeFlow.number)
    await message.answer("Qism raqamini yozing:")

@dp.message(EpisodeFlow.number)
async def episode_number(message: Message, state: FSMContext):
    if not message.text.isdigit() or int(message.text)<1:
        await message.answer("Musbat raqam kiriting.")
        return
    await state.update_data(number=int(message.text))
    await state.set_state(EpisodeFlow.title)
    await message.answer("Qism nomi (bo'lmasa -):")

@dp.message(EpisodeFlow.title)
async def episode_title(message: Message, state: FSMContext):
    await state.update_data(title="" if message.text.strip()=="-" else message.text.strip())
    await state.set_state(EpisodeFlow.video)
    await message.answer("Qism videosini yuboring:")

@dp.message(EpisodeFlow.video)
async def episode_video(message: Message, state: FSMContext):
    fid = get_video_id(message)
    if not fid:
        await message.answer("Video yoki video document yuboring.")
        return
    d = await state.get_data()
    existing = await fetchone(
        "SELECT id FROM episodes WHERE series_id=? AND season=? AND number=?",
        (d["series_id"], d["season"], d["number"])
    )
    if existing:
        await message.answer("Bu fasl va qism raqamida qism allaqachon mavjud. /cancel bosib bekor qiling.")
        return
    await execute(
        "INSERT INTO episodes(series_id,season,number,title,video_id,added_at) VALUES(?,?,?,?,?,?)",
        (d["series_id"], d["season"], d["number"], d["title"], fid, now())
    )
    await state.clear()
    await message.answer("✅ Serial qismi qo'shildi.", reply_markup=admin_menu())

# Delete movie
@dp.message(DeleteFlow.movie_id)
async def delete_movie(message: Message, state: FSMContext):
    if not admin(message.from_user.id):
        return
    if not message.text.isdigit():
        await message.answer("Kino ID raqamini yuboring.")
        return
    m = await fetchone("SELECT title FROM movies WHERE id=?", (int(message.text),))
    if not m:
        await message.answer("Bunday ID topilmadi.")
        return
    await execute("DELETE FROM movies WHERE id=?", (int(message.text),))
    await state.clear()
    await message.answer(f"🗑 <b>{esc(m['title'])}</b> o'chirildi.", reply_markup=admin_menu())

@dp.message(Command("delmovie"))
async def delmovie_cmd(message: Message, state: FSMContext):
    if admin(message.from_user.id):
        await state.set_state(DeleteFlow.movie_id)
        await message.answer("O'chiriladigan kino ID sini yuboring:")

# Edit movie title/description/year
@dp.message(Command("editmovie"))
async def editmovie_cmd(message: Message):
    if not admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Foydalanish: /editmovie 12")
        return
    mid = int(parts[1])
    m = await fetchone("SELECT * FROM movies WHERE id=?", (mid,))
    if not m:
        await message.answer("Kino topilmadi.")
        return
    b = InlineKeyboardBuilder()
    b.button(text="✏️ Nomi", callback_data=f"editfield:title:{mid}")
    b.button(text="📝 Tavsifi", callback_data=f"editfield:description:{mid}")
    b.button(text="📅 Yili", callback_data=f"editfield:year:{mid}")
    b.adjust(1)
    await message.answer(f"Qaysi ma'lumotni tahrirlaymiz?\n🎬 {esc(m['title'])}", reply_markup=b.as_markup())

@dp.callback_query(F.data.startswith("editfield:"))
async def edit_field_start(callback: CallbackQuery, state: FSMContext):
    if not admin(callback.from_user.id):
        await callback.answer("Ruxsat yo'q.", show_alert=True)
        return
    _, field, mid = callback.data.split(":")
    if field not in ("title", "description", "year"):
        await callback.answer("Noto'g'ri maydon.", show_alert=True)
        return
    await state.update_data(edit_movie_id=int(mid), edit_field=field)
    await state.set_state(EditFlow.waiting_value)
    await callback.message.answer("Yangi qiymatni yuboring:")
    await callback.answer()

@dp.message(EditFlow.waiting_value, F.text)
async def edit_field_save(message: Message, state: FSMContext):
    if not admin(message.from_user.id):
        return
    data = await state.get_data()
    field = data["edit_field"]
    await execute(f"UPDATE movies SET {field}=? WHERE id=?", (message.text.strip(), data["edit_movie_id"]))
    await state.clear()
    await message.answer("✅ Kino ma'lumoti yangilandi.")

# Stats
async def send_stats(message: Message):
    users = await fetchone("SELECT COUNT(*) n FROM users")
    movies = await fetchone("SELECT COUNT(*) n FROM movies")
    series = await fetchone("SELECT COUNT(*) n FROM series")
    eps = await fetchone("SELECT COUNT(*) n FROM episodes")
    views = await fetchone("SELECT COALESCE(SUM(views),0) n FROM movies")
    await message.answer(
        "📊 <b>KINO ZONE statistikasi</b>\n\n"
        f"👥 Foydalanuvchilar: {users['n']}\n"
        f"🎬 Kinolar: {movies['n']}\n"
        f"📺 Seriallar: {series['n']}\n"
        f"🎞 Qismlar: {eps['n']}\n"
        f"👁 Jami ko'rishlar: {views['n']}"
    )

@dp.message(Command("stats"))
async def stats_cmd(message: Message):
    if admin(message.from_user.id):
        await send_stats(message)

# Broadcast copy: supports text, photo, video and other Telegram message types
@dp.message(Command("broadcast"))
async def broadcast_cmd(message: Message, state: FSMContext):
    if admin(message.from_user.id):
        await state.set_state(BroadcastFlow.content)
        await message.answer("Barcha foydalanuvchilarga yuboriladigan post/xabarni yuboring:")

@dp.message(BroadcastFlow.content)
async def broadcast(message: Message, state: FSMContext):
    if not admin(message.from_user.id):
        return
    users = await fetchall("SELECT user_id FROM users WHERE is_blocked=0")
    sent = failed = 0
    status = await message.answer(f"📣 Tarqatish boshlandi. Foydalanuvchilar: {len(users)}")
    for u in users:
        try:
            await message.copy_to(chat_id=u["user_id"])
            sent += 1
            await asyncio.sleep(BROADCAST_DELAY)
        except Exception:
            failed += 1
            await execute("UPDATE users SET is_blocked=1 WHERE user_id=?", (u["user_id"],))
    await state.clear()
    await status.edit_text(f"✅ <b>Tarqatish yakunlandi</b>\nYuborildi: {sent}\nXatolik: {failed}")

@dp.message(Command("cancel"))
async def cancel(message: Message, state: FSMContext):
    if await state.get_state() is None:
        await message.answer("Bekor qilinadigan amal yo'q.")
        return
    await state.clear()
    await message.answer("❌ Amal bekor qilindi.", reply_markup=main_menu())

# ───────────────────── FALLBACK & ERROR ─────────────────────

@dp.message()
async def fallback(message: Message):
    if message.from_user:
        await register_user(message.from_user)
    await message.answer("Menyudagi tugmalardan foydalaning yoki /start ni bosing.", reply_markup=main_menu())

# ───────────────────── RENDER WEBHOOK SERVER ─────────────────────

WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "/telegram-webhook")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
PORT = int(os.getenv("PORT", "10000"))
HOST = "0.0.0.0"


async def health(request: web.Request):
    return web.json_response({"status": "ok", "service": "KINO ZONE"})


async def telegram_webhook(request: web.Request):
    # Telegram maxsus header orqali webhook secret yuboradi.
    if WEBHOOK_SECRET:
        received = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if received != WEBHOOK_SECRET:
            return web.Response(status=403, text="Forbidden")

    try:
        payload = await request.json()
        update = Update.model_validate(payload, context={"bot": bot})
        await dp.feed_update(bot, update)
        return web.Response(text="OK")
    except Exception:
        log.exception("Webhook update processing failed")
        return web.Response(status=500, text="Internal Server Error")


async def on_startup(app: web.Application):
    await init_db()
    if not PUBLIC_URL:
        raise RuntimeError(
            "RENDER_EXTERNAL_URL topilmadi. Render Web Service'da deploy qiling "
            "yoki PUBLIC_URL environment variable kiriting."
        )
    webhook_url = f"{PUBLIC_URL}{WEBHOOK_PATH}"
    await bot.set_webhook(
        url=webhook_url,
        secret_token=WEBHOOK_SECRET or None,
        drop_pending_updates=True
    )
    log.info("KINO ZONE webhook ishga tushdi: %s", webhook_url)


async def on_cleanup(app: web.Application):
    # Webhookni o'chirmaymiz: deploy/restart vaqtida Telegram qayta urinishi mumkin.
    await bot.session.close()


def create_app():
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_post(WEBHOOK_PATH, telegram_webhook)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


if __name__ == "__main__":
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN topilmadi. Render Environment'ga BOT_TOKEN kiriting.")
    application = create_app()
    web.run_app(application, host=HOST, port=PORT)
