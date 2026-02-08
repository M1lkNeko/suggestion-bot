import os
import csv
import json
import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List, Tuple

import aiosqlite
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton,
    FSInputFile, ReplyKeyboardRemove
)
from aiogram.enums import ParseMode, ChatMemberStatus
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError


# =========================
# CONFIG
# =========================

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

SUPER_ADMIN_ID = int(os.getenv("SUPER_ADMIN_ID", "............"))

def _parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part:
            ids.add(int(part))
    return ids

ADMIN_IDS = _parse_admin_ids(os.getenv("ADMIN_IDS", ""))
ADMIN_IDS.add(SUPER_ADMIN_ID)

CHANNEL_ID_RAW = os.getenv("CHANNEL_ID", "").strip()              # -100...
CHANNEL_URL = os.getenv("CHANNEL_URL", "").strip()                # https://t.me/.........
CHANNEL_USERNAME = os.getenv("CHANNEL_USERNAME", "").strip().lstrip("@")  #.........

SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "@.........").strip()

# ✅ default
ALLOW_ADMIN_SUBMISSIONS = True

if not BOT_TOKEN:
    raise RuntimeError("Заполни .env: BOT_TOKEN")
if not CHANNEL_ID_RAW or not CHANNEL_URL:
    raise RuntimeError("Заполни .env: CHANNEL_ID и CHANNEL_URL")
if not CHANNEL_USERNAME:
    raise RuntimeError("Заполни .env: CHANNEL_USERNAME (например .......)")

try:
    CHANNEL_ID: int | str = int(CHANNEL_ID_RAW)
except ValueError:
    CHANNEL_ID = CHANNEL_ID_RAW

DB_PATH = "suggestions.db"
EXPORT_DIR = "exports"
os.makedirs(EXPORT_DIR, exist_ok=True)

BOT_USERNAME = "@Suggestion........."  # для текста (не влияет на код)


# =========================
# LOGGING
# =========================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
log = logging.getLogger("suggestion-bot")


# =========================
# PERMISSIONS
# =========================

def is_super_admin(user_id: int) -> bool:
    return user_id == SUPER_ADMIN_ID

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


# =========================
# BOT
# =========================

bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()


# =========================
# UI / KEYBOARDS
# =========================

MENU_TEXTS = {
    # user menu
    "Verification", "Help",
    # super admin menu
    "Users", "Bans",
    "Export Users", "Export Bans",
    "Export Suggestions", "Export Publications",
    "User Card",
}

def gate_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ Продолжить", callback_data="check_sub")]
    ])

def request_contact_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Поделиться номером", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True
    )

def user_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Verification")],
            [KeyboardButton(text="Help")]
        ],
        resize_keyboard=True
    )

def super_admin_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Users"), KeyboardButton(text="Bans")],
            [KeyboardButton(text="Export Users"), KeyboardButton(text="Export Bans")],
            [KeyboardButton(text="Export Suggestions"), KeyboardButton(text="Export Publications")],
            [KeyboardButton(text="User Card")]
        ],
        resize_keyboard=True
    )

def moderation_kb(suggestion_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Одобрить", callback_data=f"approve:{suggestion_id}"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"reject:{suggestion_id}")
        ],
        [
            InlineKeyboardButton(text="🚫 Бан автора", callback_data=f"ban:{suggestion_id}"),
            InlineKeyboardButton(text="👤 Карточка", callback_data=f"usercard_sug:{suggestion_id}")
        ]
    ])

def discussion_kb(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Перейти в обсуждение", url=url)]
    ])


# =========================
# DISCUSSION LINK
# =========================

def make_discussion_url(message_id: int) -> str:
    # Публичный канал: стабильнее всего
    return f"https://t.me/{CHANNEL_USERNAME}/{message_id}?comment=1"


# =========================
# DB SCHEMA
# =========================

CREATE_SUGGESTIONS_SQL = """
CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author_id INTEGER NOT NULL,
    author_username TEXT,
    author_name TEXT,
    status TEXT NOT NULL DEFAULT 'new',       -- new/approved/rejected
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    moderated_at TEXT,
    admin_id INTEGER
);
"""

CREATE_SUGGESTION_MESSAGES_SQL = """
CREATE TABLE IF NOT EXISTS suggestion_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suggestion_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    media_group_id TEXT,
    FOREIGN KEY (suggestion_id) REFERENCES suggestions(id)
);
"""

CREATE_PUBLICATIONS_SQL = """
CREATE TABLE IF NOT EXISTS publications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suggestion_id INTEGER NOT NULL,
    channel_chat_id TEXT NOT NULL,
    channel_message_id INTEGER,
    published_at TEXT NOT NULL DEFAULT (datetime('now')),
    publisher_admin_id INTEGER,
    FOREIGN KEY (suggestion_id) REFERENCES suggestions(id)
);
"""

CREATE_BANS_SQL = """
CREATE TABLE IF NOT EXISTS banned_users (
    user_id INTEGER PRIMARY KEY,
    banned_at TEXT NOT NULL DEFAULT (datetime('now')),
    admin_id INTEGER,
    reason TEXT
);
"""

CREATE_USERS_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    full_name TEXT,
    phone TEXT,
    verified INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen TEXT NOT NULL DEFAULT (datetime('now')),
    msg_count INTEGER NOT NULL DEFAULT 0,
    last_message_at TEXT
);
"""

# хранение “служебных” сообщений в админских чатах для авто-очистки
CREATE_ADMIN_INBOX_SQL = """
CREATE TABLE IF NOT EXISTS admin_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suggestion_id INTEGER NOT NULL,
    admin_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    kind TEXT NOT NULL, -- header/copy
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

async def ensure_column(db: aiosqlite.Connection, table: str, column_def: str):
    col_name = column_def.split()[0]
    cur = await db.execute(f"PRAGMA table_info({table})")
    cols = await cur.fetchall()
    existing = {c[1] for c in cols}
    if col_name not in existing:
        await db.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(CREATE_SUGGESTIONS_SQL)
        await db.execute(CREATE_SUGGESTION_MESSAGES_SQL)
        await db.execute(CREATE_PUBLICATIONS_SQL)
        await db.execute(CREATE_BANS_SQL)
        await db.execute(CREATE_USERS_SQL)
        await db.execute(CREATE_ADMIN_INBOX_SQL)

        # миграции
        await ensure_column(db, "users", "phone TEXT")
        await ensure_column(db, "users", "verified INTEGER NOT NULL DEFAULT 0")
        await ensure_column(db, "users", "msg_count INTEGER NOT NULL DEFAULT 0")
        await ensure_column(db, "users", "last_message_at TEXT")
        await ensure_column(db, "publications", "channel_message_id INTEGER")

        await db.commit()


# =========================
# DB HELPERS
# =========================

async def upsert_user(user_id: int, username: Optional[str], full_name: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users(user_id, username, full_name)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                full_name=excluded.full_name,
                last_seen=datetime('now')
            """,
            (user_id, username, full_name)
        )
        await db.commit()

async def bump_user_message_stats(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE users
            SET msg_count = COALESCE(msg_count, 0) + 1,
                last_message_at = datetime('now'),
                last_seen = datetime('now')
            WHERE user_id = ?
            """,
            (user_id,)
        )
        await db.commit()

async def update_user_phone_and_verify(user_id: int, phone: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET phone=?, verified=1, last_seen=datetime('now') WHERE user_id=?",
            (phone, user_id)
        )
        await db.commit()

async def is_user_verified(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT verified FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return bool(row and row[0] == 1)

async def get_user_row(user_id: int) -> Optional[tuple]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            SELECT user_id, username, full_name, phone, verified,
                   first_seen, last_seen, msg_count, last_message_at
            FROM users WHERE user_id=?
            """,
            (user_id,)
        )
        return await cur.fetchone()

async def create_suggestion(author_id: int, username: Optional[str], name: str) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO suggestions(author_id, author_username, author_name) VALUES (?, ?, ?)",
            (author_id, username, name)
        )
        await db.commit()
        return cur.lastrowid

async def add_suggestion_message(suggestion_id: int, chat_id: int, message_id: int, media_group_id: Optional[str]):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO suggestion_messages(suggestion_id, chat_id, message_id, media_group_id) VALUES (?, ?, ?, ?)",
            (suggestion_id, chat_id, message_id, media_group_id)
        )
        await db.commit()

async def get_suggestion_messages(suggestion_id: int) -> List[Tuple[int, int]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT chat_id, message_id FROM suggestion_messages WHERE suggestion_id=? ORDER BY id ASC",
            (suggestion_id,)
        )
        rows = await cur.fetchall()
        return [(r[0], r[1]) for r in rows]

async def get_suggestion_author(suggestion_id: int) -> Optional[Tuple[int, Optional[str], str]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT author_id, author_username, author_name FROM suggestions WHERE id=?",
            (suggestion_id,)
        )
        row = await cur.fetchone()
        return (row[0], row[1], row[2]) if row else None

async def get_suggestion_status(suggestion_id: int) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT status FROM suggestions WHERE id=?", (suggestion_id,))
        row = await cur.fetchone()
        return row[0] if row else None

async def mark_moderated(suggestion_id: int, status: str, admin_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE suggestions SET status=?, moderated_at=datetime('now'), admin_id=? WHERE id=?",
            (status, admin_id, suggestion_id)
        )
        await db.commit()

async def add_publication_record(suggestion_id: int, channel_chat_id: str, channel_message_id: int, publisher_admin_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO publications(suggestion_id, channel_chat_id, channel_message_id, publisher_admin_id) VALUES (?, ?, ?, ?)",
            (suggestion_id, channel_chat_id, channel_message_id, publisher_admin_id)
        )
        await db.commit()

async def is_banned(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT 1 FROM banned_users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return row is not None

async def get_ban_row(user_id: int) -> Optional[tuple]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id, banned_at, admin_id, reason FROM banned_users WHERE user_id=?",
            (user_id,)
        )
        return await cur.fetchone()

async def ban_user(user_id: int, admin_id: int, reason: str = ""):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO banned_users(user_id, admin_id, reason) VALUES (?, ?, ?)",
            (user_id, admin_id, reason)
        )
        await db.commit()

async def unban_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM banned_users WHERE user_id=?", (user_id,))
        await db.commit()


# admin inbox записи для авто-очистки
async def inbox_add(suggestion_id: int, admin_id: int, chat_id: int, message_id: int, kind: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO admin_inbox(suggestion_id, admin_id, chat_id, message_id, kind) VALUES (?, ?, ?, ?, ?)",
            (suggestion_id, admin_id, chat_id, message_id, kind)
        )
        await db.commit()

async def inbox_get_all_by_suggestion(suggestion_id: int) -> List[Tuple[int, int, int, str]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT admin_id, chat_id, message_id, kind FROM admin_inbox WHERE suggestion_id=?",
            (suggestion_id,)
        )
        rows = await cur.fetchall()
        return [(r[0], r[1], r[2], r[3]) for r in rows]

async def inbox_clear_by_suggestion(suggestion_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM admin_inbox WHERE suggestion_id=?", (suggestion_id,))
        await db.commit()


# =========================
# SUBSCRIPTION CHECK
# =========================

async def check_user_subscribed(user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
        log.info("SUB CHECK: user=%s channel=%s status=%s", user_id, CHANNEL_ID, member.status)
        return member.status in {
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.CREATOR,
        }
    except Exception as e:
        log.error("SUB CHECK FAILED: user=%s channel=%s error=%s", user_id, CHANNEL_ID, e)
        return False


# =========================
# USER CARD
# =========================

async def render_user_card(user_id: int) -> str:
    row = await get_user_row(user_id)
    if not row:
        return f"Пользователь <code>{user_id}</code> не найден."

    (uid, username, full_name, phone, verified, first_seen, last_seen, msg_count, last_message_at) = row
    uname = f"@{username}" if username else "—"
    phone = phone or "—"
    verified_txt = "✅ <b>VP (Verified Person)</b>" if verified == 1 else "—"

    ban = await get_ban_row(uid)
    ban_line = "🚫 Бан: <b>нет</b>"
    if ban:
        _, banned_at, admin_id, reason = ban
        ban_line = f"🚫 Бан: <b>да</b> (с {banned_at}, админ <code>{admin_id}</code>, причина: {reason or '—'})"

    sub_ok = await check_user_subscribed(uid)
    sub_line = f"📌 Подписка на канал: <b>{'да' if sub_ok else 'нет'}</b>"

    profile_link = f'<a href="tg://user?id={uid}">Открыть профиль</a>'

    return (
        f"👤 <b>Карточка пользователя</b>\n"
        f"ID: <code>{uid}</code> | {profile_link}\n"
        f"Username: {uname}\n"
        f"Имя: {full_name}\n"
        f"Телефон: {phone}\n"
        f"Статус: {verified_txt}\n"
        f"First seen: {first_seen}\n"
        f"Last seen: {last_seen}\n"
        f"Сообщений в бота: <code>{msg_count}</code>\n"
        f"Last message at: {last_message_at or '—'}\n"
        f"{sub_line}\n"
        f"{ban_line}"
    )


# =========================
# EXPORTS
# =========================

def _csv_path(prefix: str) -> str:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return os.path.join(EXPORT_DIR, f"{prefix}_{ts}.csv")

async def export_to_csv(headers: List[str], rows: List[Tuple], filepath: str):
    with open(filepath, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(headers)
        w.writerows(rows)


# =========================
# START / HELP
# =========================

@dp.message(Command("start"))
async def cmd_start(message: Message):
    await upsert_user(message.from_user.id, message.from_user.username, message.from_user.full_name)

    if is_super_admin(message.from_user.id):
        await message.answer("🛡 <b>Супер-админ меню активировано.</b>", reply_markup=super_admin_menu_kb())

    username = message.from_user.username
    mention = f"@{username}" if username else message.from_user.full_name

    await message.answer(
        f"Здравствуйте, <b>{mention}</b>!\n\n"
        f"Для начала подпишитесь на наш канал:\n"
        f"👉 <b>LoveKotelnich</b>\n\n"
        f"После подписки нажмите <b>«Продолжить»</b> ✅",
        reply_markup=gate_kb()
    )

@dp.message(F.text == "Help")
@dp.message(Command("help"))
async def cmd_help(message: Message):
    await upsert_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    await message.answer(
        "ℹ️ <b>Как отправить пост в предложку</b>\n\n"
        "• Отправьте текст и/или фото\n"
        "• Без оскорблений и спама\n\n"
        f"Поддержка: {SUPPORT_USERNAME}",
        reply_markup=user_menu_kb()
    )


# =========================
# CONTINUE BUTTON
# =========================

@dp.callback_query(F.data == "check_sub")
async def cb_check_sub(call: CallbackQuery):
    await upsert_user(call.from_user.id, call.from_user.username, call.from_user.full_name)

    ok = await check_user_subscribed(call.from_user.id)
    if not ok:
        await call.answer("Сначала подпишитесь на канал.", show_alert=True)
        await call.message.answer(
            "❗ Я не вижу подписку на канал.\n\n"
            "Подпишитесь и снова нажмите <b>«Продолжить»</b> ✅",
            reply_markup=gate_kb()
        )
        return

    # ❗ ЭТОТ БЛОК НЕ МЕНЯТЬ
    await call.answer("Доступ открыт ✅", show_alert=False)
    await call.message.answer(
        "Привет, это бот предложка.\n\n"
        "Чтобы написать пост нужно:\n"
        "«отправить фото с сообщением кого ты ищешь» (фото не обязательно).\n\n"
        "Писать без оскорблений чтобы вас не заблокировали в боте.\n\n"
        "Удачи.\n\n"
        f"Поддержка: {SUPPORT_USERNAME}."
    )

    await call.message.answer("✅ Меню доступно.", reply_markup=user_menu_kb())

    await call.message.answer(
        "По желанию можешь поделиться номером телефона (Если хочешь получить бонус от Бота).",
        reply_markup=request_contact_kb()
    )


# =========================
# VERIFICATION (USER MENU)
# =========================

@dp.message(F.text == "Verification")
@dp.message(Command("verification"))
async def verification(message: Message):
    await upsert_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    await message.answer(
        "По желанию можешь поделиться номером телефона (Если хочешь получить бонус от Бота).",
        reply_markup=request_contact_kb()
    )


# =========================
# CONTACT -> VP
# =========================

@dp.message(F.contact)
async def on_contact(message: Message):
    await upsert_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    await bump_user_message_stats(message.from_user.id)

    if message.contact and message.contact.user_id == message.from_user.id:
        phone = message.contact.phone_number
        await update_user_phone_and_verify(message.from_user.id, phone)
        await message.answer("✅ вам выдали статус <b>Verified Person</b>.", reply_markup=user_menu_kb())
    else:
        await message.answer("❗ Нужно поделиться <b>своим</b> номером через кнопку.", reply_markup=user_menu_kb())


# =========================
# SUPER ADMIN MENU BUTTONS
# =========================

@dp.message(F.text == "Users")
async def btn_users(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await cmd_users(message)

@dp.message(F.text == "Bans")
async def btn_bans(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await cmd_bans(message)

@dp.message(F.text == "Export Users")
async def btn_export_users(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await cmd_export_users(message)

@dp.message(F.text == "Export Bans")
async def btn_export_bans(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await cmd_export_bans(message)

@dp.message(F.text == "Export Suggestions")
async def btn_export_suggestions(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await cmd_export_suggestions(message)

@dp.message(F.text == "Export Publications")
async def btn_export_publications(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await cmd_export_publications(message)

@dp.message(F.text == "User Card")
async def btn_user_card(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await message.answer("Напиши: <code>/user 123456789</code>", reply_markup=super_admin_menu_kb())


# =========================
# SUPER ADMIN COMMANDS
# =========================

@dp.message(Command("user"))
async def cmd_user(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Использование: <code>/user 123456789</code>", reply_markup=super_admin_menu_kb())
        return
    await message.answer(await render_user_card(int(parts[1])), reply_markup=super_admin_menu_kb())

@dp.message(Command("users"))
async def cmd_users(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id, username, full_name, phone, verified, msg_count, last_seen "
            "FROM users ORDER BY last_seen DESC"
        )
        rows = await cur.fetchall()

    if not rows:
        await message.answer("Пользователей нет.", reply_markup=super_admin_menu_kb())
        return

    lines = ["👤 <b>Пользователи</b> (последние 25):"]
    for uid, username, full_name, phone, verified, msg_count, last_seen in rows[:25]:
        uname = f"@{username}" if username else "—"
        vp = "✅VP" if verified == 1 else "—"
        lines.append(f"• <code>{uid}</code> | {uname} | {full_name} | {phone or '—'} | {vp} | msg:{msg_count} | {last_seen}")

    if len(rows) > 25:
        lines.append(f"\nПоказано 25 из {len(rows)}. Нужен файл → <code>/export_users</code>")

    await message.answer("\n".join(lines), reply_markup=super_admin_menu_kb())

@dp.message(Command("bans"))
async def cmd_bans(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT user_id, banned_at, admin_id, reason FROM banned_users ORDER BY banned_at DESC")
        rows = await cur.fetchall()

    if not rows:
        await message.answer("Список банов пуст.", reply_markup=super_admin_menu_kb())
        return

    lines = ["🚫 <b>Забаненные</b> (последние 40):"]
    for uid, banned_at, admin_id, reason in rows[:40]:
        lines.append(f"• <code>{uid}</code> | {banned_at} | <code>{admin_id}</code> | {reason or '—'}")

    if len(rows) > 40:
        lines.append(f"\nПоказано 40 из {len(rows)}. Нужен файл → <code>/export_bans</code>")

    await message.answer("\n".join(lines), reply_markup=super_admin_menu_kb())

@dp.message(Command("export_users"))
async def cmd_export_users(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id, username, full_name, phone, verified, first_seen, last_seen, msg_count, last_message_at "
            "FROM users ORDER BY last_seen DESC"
        )
        rows = await cur.fetchall()

    path = _csv_path("users")
    await export_to_csv(
        ["user_id", "username", "full_name", "phone", "verified", "first_seen", "last_seen", "msg_count", "last_message_at"],
        rows,
        path
    )
    await message.answer_document(FSInputFile(path), caption="📄 Экспорт пользователей (CSV).", reply_markup=super_admin_menu_kb())

@dp.message(Command("export_bans"))
async def cmd_export_bans(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT user_id, banned_at, admin_id, reason FROM banned_users ORDER BY banned_at DESC")
        rows = await cur.fetchall()

    path = _csv_path("bans")
    await export_to_csv(["user_id", "banned_at", "admin_id", "reason"], rows, path)
    await message.answer_document(FSInputFile(path), caption="📄 Экспорт банов (CSV).", reply_markup=super_admin_menu_kb())

@dp.message(Command("export_suggestions"))
async def cmd_export_suggestions(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, author_id, author_username, author_name, status, created_at, moderated_at, admin_id "
            "FROM suggestions ORDER BY id DESC"
        )
        rows = await cur.fetchall()

    path = _csv_path("suggestions")
    await export_to_csv(
        ["suggestion_id", "author_id", "author_username", "author_name", "status", "created_at", "moderated_at", "admin_id"],
        rows,
        path
    )
    await message.answer_document(FSInputFile(path), caption="📄 Экспорт предложений (CSV).", reply_markup=super_admin_menu_kb())

@dp.message(Command("export_publications"))
async def cmd_export_publications(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, suggestion_id, channel_chat_id, channel_message_id, published_at, publisher_admin_id "
            "FROM publications ORDER BY id DESC"
        )
        rows = await cur.fetchall()

    path = _csv_path("publications")
    await export_to_csv(
        ["publication_id", "suggestion_id", "channel_chat_id", "channel_message_id", "published_at", "publisher_admin_id"],
        rows,
        path
    )
    await message.answer_document(FSInputFile(path), caption="📄 Экспорт публикаций (CSV).", reply_markup=super_admin_menu_kb())


# =========================
# ADMIN BAN / UNBAN
# =========================

@dp.message(Command("ban"))
async def cmd_ban(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) < 2:
        await message.answer("Использование: <code>/ban 123456789 причина</code>")
        return
    user_id = int(parts[1])
    reason = parts[2] if len(parts) >= 3 else ""
    await ban_user(user_id, message.from_user.id, reason=reason)
    await message.answer(f"🚫 Пользователь <code>{user_id}</code> забанен.", reply_markup=super_admin_menu_kb() if is_super_admin(message.from_user.id) else None)

@dp.message(Command("unban"))
async def cmd_unban(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Использование: <code>/unban 123456789</code>")
        return
    user_id = int(parts[1])
    await unban_user(user_id)
    await message.answer(f"✅ Пользователь <code>{user_id}</code> разбанен.", reply_markup=super_admin_menu_kb() if is_super_admin(message.from_user.id) else None)


# =========================
# MODERATION HELPERS
# =========================

def admin_author_line(author_id: int, username: Optional[str], name: str, is_vp: bool) -> str:
    profile_link = f'<a href="tg://user?id={author_id}">профиль</a>'
    vp_badge = " <b>[VP]</b>" if is_vp else ""
    if username:
        return f"👤 Автор: @{username} | ID: <code>{author_id}</code>{vp_badge} | {profile_link}"
    return f"👤 Автор: {name} | ID: <code>{author_id}</code>{vp_badge} | {profile_link}"

async def admin_cleanup_suggestion(suggestion_id: int):
    """Удаляет все служебные сообщения по предложке у всех админов."""
    rows = await inbox_get_all_by_suggestion(suggestion_id)
    for admin_id, chat_id, message_id, kind in rows:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramBadRequest:
            pass
        except TelegramForbiddenError:
            pass
    await inbox_clear_by_suggestion(suggestion_id)

async def admin_ack_clean(call: CallbackQuery, text: str):
    """1) убираем кнопки с текущего сообщения (на всякий) 2) делаем короткий alert/answer"""
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await call.answer(text, show_alert=False)


# =========================
# MODERATION CALLBACKS
# =========================

@dp.callback_query(F.data.startswith("usercard_sug:"))
async def cb_usercard_from_suggestion(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет прав.", show_alert=True)
        return

    suggestion_id = int(call.data.split(":")[1])
    author = await get_suggestion_author(suggestion_id)
    if not author:
        await call.answer("Автор не найден.", show_alert=True)
        return

    author_id, _, _ = author
    await bot.send_message(call.from_user.id, await render_user_card(author_id))
    await call.answer("Карточка отправлена ✅", show_alert=False)

@dp.callback_query(F.data.startswith("approve:"))
async def cb_approve(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет прав.", show_alert=True)
        return

    suggestion_id = int(call.data.split(":")[1])
    status = await get_suggestion_status(suggestion_id)
    if status != "new":
        await call.answer("Уже обработано.", show_alert=True)
        return

    msgs = await get_suggestion_messages(suggestion_id)
    if not msgs:
        await call.answer("Нет сообщений для публикации.", show_alert=True)
        return

    published: List[Message] = []
    for chat_id, message_id in msgs:
        try:
            m = await bot.copy_message(chat_id=CHANNEL_ID, from_chat_id=chat_id, message_id=message_id)
            published.append(m)
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.error("Publish failed: %s", e)

    if not published:
        await call.answer("Не удалось опубликовать. Проверь права бота в канале.", show_alert=True)
        return

    last_msg = published[-1]
    post_id = last_msg.message_id
    discussion_url = make_discussion_url(post_id)

    # попытка прикрепить кнопку прямо под постом
    attached = False
    try:
        await bot.edit_message_reply_markup(
            chat_id=CHANNEL_ID,
            message_id=post_id,
            reply_markup=discussion_kb(discussion_url)
        )
        attached = True
    except TelegramBadRequest as e:
        # Часто: "message to edit not found" или "message can't be edited"
        log.warning("Cannot attach discussion button to post %s: %s", post_id, e)

    # Фолбэк: отдельное сообщение с кнопкой (чтобы 100% было)
    if not attached:
        try:
            await bot.send_message(
                chat_id=CHANNEL_ID,
                text="💬 <b>Обсуждение поста</b>",
                reply_markup=discussion_kb(discussion_url),
                disable_web_page_preview=True
            )
        except Exception as e:
            log.warning("Fallback discussion message failed: %s", e)

    await mark_moderated(suggestion_id, "approved", call.from_user.id)
    await add_publication_record(suggestion_id, str(CHANNEL_ID), post_id, call.from_user.id)

    await admin_ack_clean(call, "Опубликовано ✅")
    await admin_cleanup_suggestion(suggestion_id)

@dp.callback_query(F.data.startswith("reject:"))
async def cb_reject(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет прав.", show_alert=True)
        return

    suggestion_id = int(call.data.split(":")[1])
    status = await get_suggestion_status(suggestion_id)
    if status != "new":
        await call.answer("Уже обработано.", show_alert=True)
        return

    author = await get_suggestion_author(suggestion_id)
    if not author:
        await call.answer("Автор не найден.", show_alert=True)
        return

    author_id, _, _ = author
    try:
        await bot.send_message(author_id, "к сожалению ваш пост не подходит")
    except TelegramForbiddenError:
        pass

    await mark_moderated(suggestion_id, "rejected", call.from_user.id)

    await admin_ack_clean(call, "Отклонено ❌")
    await admin_cleanup_suggestion(suggestion_id)

@dp.callback_query(F.data.startswith("ban:"))
async def cb_ban(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет прав.", show_alert=True)
        return

    suggestion_id = int(call.data.split(":")[1])
    author = await get_suggestion_author(suggestion_id)
    if not author:
        await call.answer("Автор не найден.", show_alert=True)
        return

    author_id, _, _ = author
    await ban_user(author_id, call.from_user.id, reason=f"ban from suggestion {suggestion_id}")

    try:
        await bot.send_message(author_id, "🚫 Вы заблокированы в боте за нарушение правил.")
    except TelegramForbiddenError:
        pass

    await admin_ack_clean(call, "Автор забанен 🚫")
    await admin_cleanup_suggestion(suggestion_id)


# =========================
# SEND TO ADMINS
# =========================

async def send_to_admins_for_moderation(suggestion_id: int):
    author = await get_suggestion_author(suggestion_id)
    if not author:
        return

    author_id, username, name = author
    vp = await is_user_verified(author_id)

    header = (
        f"🆕 <b>Новое предложение</b> <code>SUG-{suggestion_id:06d}</code>\n"
        f"{admin_author_line(author_id, username, name, vp)}\n\n"
        f"Выберите действие ниже 👇"
    )

    msgs = await get_suggestion_messages(suggestion_id)

    for admin_id in sorted(list(ADMIN_IDS)):
        try:
            h = await bot.send_message(chat_id=admin_id, text=header, reply_markup=moderation_kb(suggestion_id))
            await inbox_add(suggestion_id, admin_id, admin_id, h.message_id, "header")

            # копии контента
            for chat_id, message_id in msgs:
                try:
                    c = await bot.copy_message(chat_id=admin_id, from_chat_id=chat_id, message_id=message_id)
                    await inbox_add(suggestion_id, admin_id, admin_id, c.message_id, "copy")
                except TelegramBadRequest as e:
                    log.warning("copy_message to admin=%s failed: %s", admin_id, e)

        except TelegramForbiddenError:
            log.error("Cannot message admin=%s (возможно, админ не нажимал /start).", admin_id)
        except TelegramBadRequest as e:
            log.warning("Send to admin=%s failed: %s", admin_id, e)


# =========================
# ALBUM BUFFER
# =========================

@dataclass
class PendingGroup:
    suggestion_id: int

PENDING_GROUPS: dict[str, PendingGroup] = {}
PENDING_TASKS: dict[str, asyncio.Task] = {}
GROUP_COLLECT_DELAY_SEC = 1.2

async def process_media_group_after_delay(media_group_id: str):
    try:
        await asyncio.sleep(GROUP_COLLECT_DELAY_SEC)
        pending = PENDING_GROUPS.get(media_group_id)
        if not pending:
            return
        await send_to_admins_for_moderation(pending.suggestion_id)
    except asyncio.CancelledError:
        return
    finally:
        PENDING_GROUPS.pop(media_group_id, None)
        PENDING_TASKS.pop(media_group_id, None)


# =========================
# INTAKE (NO CATCH-ALL)
# =========================

async def intake_common_checks(message: Message) -> bool:
    author = message.from_user
    author_id = author.id

    await upsert_user(author_id, author.username, author.full_name)
    await bump_user_message_stats(author_id)

    # меню/команды не считаем предложкой
    if message.text and (message.text in MENU_TEXTS or message.text.startswith("/")):
        return False

    # админы тоже могут слать предложки (флаг)
    if author_id in ADMIN_IDS and not ALLOW_ADMIN_SUBMISSIONS:
        return False

    if await is_banned(author_id):
        await message.answer("🚫 Вам запрещено отправлять сообщения в этого бота.")
        return False

    # проверка подписки на каждый ввод (если отписался — блокируем)
    if not await check_user_subscribed(author_id):
        await message.answer(
            "❗ Чтобы отправлять предложения, нужно быть подписанным на наш канал.\n\n"
            "Подпишитесь и нажмите «Продолжить» ✅",
            reply_markup=gate_kb()
        )
        return False

    return True

@dp.message(F.text & ~F.text.in_(MENU_TEXTS) & ~F.text.startswith("/"))
async def intake_text_suggestion(message: Message):
    if not await intake_common_checks(message):
        return

    author = message.from_user
    suggestion_id = await create_suggestion(author.id, author.username, author.full_name)
    await add_suggestion_message(suggestion_id, message.chat.id, message.message_id, None)

    await message.answer("✅ Принято! Отправлено на модерацию.", reply_markup=user_menu_kb())
    await send_to_admins_for_moderation(suggestion_id)

@dp.message(F.media_group_id | F.photo | F.video | F.document | F.animation | F.audio | F.voice | F.caption)
async def intake_media_suggestion(message: Message):
    if not await intake_common_checks(message):
        return

    author = message.from_user
    author_id = author.id
    username = author.username
    name = author.full_name

    if message.media_group_id:
        mgid = message.media_group_id

        if mgid not in PENDING_GROUPS:
            suggestion_id = await create_suggestion(author_id, username, name)
            PENDING_GROUPS[mgid] = PendingGroup(suggestion_id=suggestion_id)
        else:
            suggestion_id = PENDING_GROUPS[mgid].suggestion_id

        await add_suggestion_message(suggestion_id, message.chat.id, message.message_id, mgid)

        if mgid in PENDING_TASKS:
            PENDING_TASKS[mgid].cancel()
        PENDING_TASKS[mgid] = asyncio.create_task(process_media_group_after_delay(mgid))
        return

    suggestion_id = await create_suggestion(author_id, username, name)
    await add_suggestion_message(suggestion_id, message.chat.id, message.message_id, None)

    await message.answer("✅ Принято! Отправлено на модерацию.", reply_markup=user_menu_kb())
    await send_to_admins_for_moderation(suggestion_id)


# =========================
# MAIN
# =========================

async def main():
    await init_db()
    log.info(
        "Bot started. Bot=%s SuperAdmin=%s Admins=%s Channel=%s Username=%s",
        BOT_USERNAME, SUPER_ADMIN_ID, sorted(list(ADMIN_IDS)), CHANNEL_ID, CHANNEL_USERNAME
    )
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
