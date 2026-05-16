import asyncio
import html
import logging
import re

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove,
)

from config import TELEGRAM_TOKEN, get_imap_host
from crypto import encrypt, decrypt
from database import upsert_user, deactivate_user, delete_user, get_user
from worker import start_worker, stop_worker, get_active_workers
from imap_utils import (
    connect_imap,
    fetch_recent, fetch_unread, fetch_by_uid, search_emails,
    count_unread, format_summary_html, format_full_html,
)

logger = logging.getLogger(__name__)

bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

PAGE_SIZE = 5
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

inbox_cache: dict[int, list] = {}

MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📬 Входящие"), KeyboardButton(text="📩 Непрочитанные")],
        [KeyboardButton(text="ℹ️ Статус"),   KeyboardButton(text="❓ Помощь")],
    ],
    resize_keyboard=True,
)


class MailSetup(StatesGroup):
    email = State()
    imap_host = State()
    password = State()


class PageCb(CallbackData, prefix="pg"):
    page: int
    mode: str


class OpenEmailCb(CallbackData, prefix="em"):
    uid: str
    page: int
    mode: str


class BackCb(CallbackData, prefix="bk"):
    page: int
    mode: str


class RefreshCb(CallbackData, prefix="rf"):
    mode: str


async def safe_answer(callback: CallbackQuery, text: str = "", **kwargs):
    try:
        await callback.answer(text, **kwargs)
    except TelegramBadRequest:
        pass


def get_creds(telegram_id: int):
    user = get_user(telegram_id)
    if not user or not user.active:
        return None
    return user.email, decrypt(user.encrypted_password), user.imap_host


def build_keyboard(emails: list, page: int, mode: str) -> InlineKeyboardMarkup:
    start = page * PAGE_SIZE
    rows = []

    for em in emails[start: start + PAGE_SIZE]:
        icon = "📩" if not em.seen else "📨"
        rows.append([InlineKeyboardButton(
            text=f"{icon} {em.subject[:40]}",
            callback_data=OpenEmailCb(uid=em.uid, page=page, mode=mode).pack(),
        )])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text="◀ Назад",
            callback_data=PageCb(page=page - 1, mode=mode).pack(),
        ))
    nav.append(InlineKeyboardButton(
        text="🔄 Обновить",
        callback_data=RefreshCb(mode=mode).pack(),
    ))
    if start + PAGE_SIZE < len(emails):
        nav.append(InlineKeyboardButton(
            text="Вперёд ▶",
            callback_data=PageCb(page=page + 1, mode=mode).pack(),
        ))
    rows.append(nav)

    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_list_text(emails: list, page: int, mode: str) -> str:
    start = page * PAGE_SIZE
    total = len(emails)
    unread = sum(1 for e in emails if not e.seen)

    if mode == "inbox":
        title = "📬 <b>Входящие</b>"
        if unread:
            title += f" · <b>{unread} непрочит.</b>"
    elif mode == "unread":
        title = "📩 <b>Непрочитанные</b>"
    else:
        title = f"🔍 <b>Поиск</b>"

    title += f"\n<i>Показано {start + 1}–{min(start + PAGE_SIZE, total)} из {total}</i>"

    lines = [title]
    for i, em in enumerate(emails[start: start + PAGE_SIZE], start=start + 1):
        lines.append(f"\n{format_summary_html(em, i)}")

    return "\n".join(lines)


async def show_list(target, telegram_id: int, mode: str, edit=False, emails=None):
    if emails is None:
        creds = get_creds(telegram_id)
        if not creds:
            msg = "Сначала подключи почту через /start."
            await (target.edit_text(msg) if edit else target.answer(msg))
            return

        email_addr, password, imap_host = creds
        if mode == "inbox":
            emails = await asyncio.to_thread(fetch_recent, imap_host, email_addr, password, 20)
        elif mode == "unread":
            emails = await asyncio.to_thread(fetch_unread, imap_host, email_addr, password)

    inbox_cache[telegram_id] = emails

    if not emails:
        msg = "Входящих писем нет." if mode == "inbox" else "Ничего не найдено."
        await (target.edit_text(msg) if edit else target.answer(msg))
        return

    text = build_list_text(emails, 0, mode)
    kb = build_keyboard(emails, 0, mode)
    if edit:
        await target.edit_text(text, reply_markup=kb, parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    user = get_user(message.from_user.id)
    if user and user.active:
        await message.answer(
            f"Ты уже подключён как <b>{user.email}</b>.\n"
            "Используй /stop чтобы отключиться и подключить другой аккаунт.",
            parse_mode="HTML",
            reply_markup=MAIN_KB,
        )
        return

    await state.set_state(MailSetup.email)
    await message.answer(
        "👋 Привет! Я пересылаю письма с почты в Telegram.\n\n"
        "Поддерживаю Яндекс, Gmail, Mail.ru, Outlook и другие IMAP-почты.\n\n"
        "Введи свой email:",
        reply_markup=ReplyKeyboardRemove(),
    )


@dp.message(MailSetup.email)
async def got_email(message: Message, state: FSMContext):
    email_addr = message.text.strip().lower()

    if not EMAIL_RE.match(email_addr):
        await message.answer("Не похоже на email. Попробуй ещё раз:")
        return

    host = get_imap_host(email_addr)
    await state.update_data(email=email_addr, imap_host=host)

    if host:
        await state.set_state(MailSetup.password)
        await message.answer(
            f"📡 IMAP-сервер: <code>{host}</code>\n\n"
            "Введи App Password (пароль приложения).\n"
            "⚠️ Не основной пароль, а именно пароль приложения.",
            parse_mode="HTML",
        )
    else:
        await state.set_state(MailSetup.imap_host)
        domain = email_addr.split("@")[-1]
        await message.answer(
            f"Домен <code>{domain}</code> мне незнаком.\n\n"
            "Введи IMAP-сервер вручную (например: <code>imap.example.com</code>):",
            parse_mode="HTML",
        )


@dp.message(MailSetup.imap_host)
async def got_imap(message: Message, state: FSMContext):
    host = message.text.strip().lower()
    await state.update_data(imap_host=host)
    await state.set_state(MailSetup.password)
    await message.answer(
        f"Буду использовать <code>{host}</code>.\n\nВведи App Password:",
        parse_mode="HTML",
    )


@dp.message(MailSetup.password)
async def got_password(message: Message, state: FSMContext):
    password = message.text.strip()
    telegram_id = message.from_user.id
    data = await state.get_data()
    email_addr = data["email"]
    imap_host = data["imap_host"]

    try:
        await message.delete()
    except Exception:
        pass

    wait = await message.answer("⏳ Проверяю подключение...")

    try:
        await asyncio.to_thread(connect_imap, imap_host, email_addr, password)
    except Exception as e:
        await wait.edit_text(
            f"❌ Не удалось подключиться:\n<code>{e}</code>\n\n"
            "Проверь email и пароль приложения, потом /start снова.",
            parse_mode="HTML",
        )
        await state.clear()
        return

    encrypted = encrypt(password)
    upsert_user(telegram_id, email_addr, encrypted, imap_host)
    await state.clear()

    await start_worker(
        telegram_id=telegram_id,
        email_addr=email_addr,
        encrypted_password=encrypted,
        imap_host=imap_host,
        send_message=bot.send_message,
    )

    await wait.edit_text(
        f"✅ Готово! Буду пересылать новые письма с <b>{email_addr}</b>.",
        parse_mode="HTML",
        reply_markup=MAIN_KB,
    )


@dp.message(Command("inbox"))
@dp.message(F.text == "📬 Входящие")
async def cmd_inbox(message: Message):
    wait = await message.answer("⏳ Загружаю письма...")
    await show_list(wait, message.from_user.id, "inbox", edit=True)


@dp.message(Command("unread"))
@dp.message(F.text == "📩 Непрочитанные")
async def cmd_unread(message: Message):
    wait = await message.answer("⏳ Загружаю непрочитанные...")
    await show_list(wait, message.from_user.id, "unread", edit=True)


@dp.message(Command("search"))
async def cmd_search(message: Message):
    query = message.text.removeprefix("/search").strip()
    if not query:
        await message.answer("Использование: /search <текст>\n\nПример: /search расписание")
        return

    creds = get_creds(message.from_user.id)
    if not creds:
        await message.answer("Сначала подключи почту через /start.")
        return

    wait = await message.answer(f"🔍 Ищу «{html.escape(query)}»...")
    email_addr, password, imap_host = creds
    emails = await asyncio.to_thread(search_emails, imap_host, email_addr, password, query)

    await show_list(wait, message.from_user.id, "search", edit=True, emails=emails)


@dp.callback_query(PageCb.filter())
async def cb_page(callback: CallbackQuery, callback_data: PageCb):
    emails = inbox_cache.get(callback.from_user.id, [])
    await callback.message.edit_text(
        build_list_text(emails, callback_data.page, callback_data.mode),
        reply_markup=build_keyboard(emails, callback_data.page, callback_data.mode),
        parse_mode="HTML",
    )
    await safe_answer(callback)


@dp.callback_query(RefreshCb.filter())
async def cb_refresh(callback: CallbackQuery, callback_data: RefreshCb):
    await safe_answer(callback, "🔄 Обновляю...")
    await show_list(callback.message, callback.from_user.id, callback_data.mode, edit=True)


@dp.callback_query(OpenEmailCb.filter())
async def cb_open_email(callback: CallbackQuery, callback_data: OpenEmailCb):
    creds = get_creds(callback.from_user.id)
    if not creds:
        await safe_answer(callback, "Сессия истекла, используй /inbox снова.", show_alert=True)
        return

    await safe_answer(callback, "⏳ Загружаю...")
    email_addr, password, imap_host = creds
    mail = await asyncio.to_thread(fetch_by_uid, imap_host, email_addr, password, callback_data.uid)

    if not mail:
        await callback.message.edit_text("Не удалось загрузить письмо.")
        return

    for em in inbox_cache.get(callback.from_user.id, []):
        if em.uid == callback_data.uid:
            em.seen = True

    back_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="◀ К списку",
            callback_data=BackCb(page=callback_data.page, mode=callback_data.mode).pack(),
        )
    ]])

    text = format_full_html(mail)
    if len(text) > 4096:
        text = text[:4090] + "\n<i>...</i>"

    await callback.message.edit_text(text, reply_markup=back_kb, parse_mode="HTML")


@dp.callback_query(BackCb.filter())
async def cb_back(callback: CallbackQuery, callback_data: BackCb):
    emails = inbox_cache.get(callback.from_user.id, [])
    await callback.message.edit_text(
        build_list_text(emails, callback_data.page, callback_data.mode),
        reply_markup=build_keyboard(emails, callback_data.page, callback_data.mode),
        parse_mode="HTML",
    )
    await safe_answer(callback)


@dp.message(Command("status"))
@dp.message(F.text == "ℹ️ Статус")
async def cmd_status(message: Message):
    user = get_user(message.from_user.id)
    if not user or not user.active:
        await message.answer("Почта не подключена. Используй /start.")
        return

    wait = await message.answer("⏳ Получаю статус...")
    try:
        unread = await asyncio.to_thread(
            count_unread, user.imap_host, user.email, decrypt(user.encrypted_password)
        )
        unread_str = f"📩 Непрочитанных: <b>{unread}</b>" if unread else "📭 Непрочитанных нет"
    except Exception:
        unread_str = "⚠️ Не удалось получить кол-во непрочитанных"

    monitoring = "🟢 активен" if message.from_user.id in get_active_workers() else "🔴 остановлен"

    await wait.edit_text(
        f"📊 <b>Статус</b>\n\n"
        f"📧 Email: <code>{user.email}</code>\n"
        f"📡 IMAP: <code>{user.imap_host}</code>\n"
        f"🔔 Мониторинг: {monitoring}\n"
        f"{unread_str}",
        parse_mode="HTML",
    )


@dp.message(Command("stop"))
async def cmd_stop(message: Message):
    user = get_user(message.from_user.id)
    if not user or not user.active:
        await message.answer("Почта не подключена.")
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⏹ Да, остановить", callback_data="stop_confirmed"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="stop_cancelled"),
    ]])
    await message.answer(
        f"Остановить мониторинг <b>{user.email}</b>?",
        parse_mode="HTML",
        reply_markup=kb,
    )


@dp.callback_query(F.data == "stop_confirmed")
async def do_stop(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    telegram_id = callback.from_user.id
    stop_worker(telegram_id)
    deactivate_user(telegram_id)
    inbox_cache.pop(telegram_id, None)
    await callback.message.edit_text(
        "⏹ Мониторинг остановлен. Используй /start чтобы подключиться снова.",
        reply_markup=None,
    )
    await callback.message.answer("Клавиатура скрыта.", reply_markup=ReplyKeyboardRemove())
    await safe_answer(callback)


@dp.callback_query(F.data == "stop_cancelled")
async def cancel_stop(callback: CallbackQuery):
    await callback.message.edit_text("Отменено.", reply_markup=None)
    await safe_answer(callback)


@dp.message(Command("delete"))
async def cmd_delete(message: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да, удалить", callback_data="delete_confirmed"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="delete_cancelled"),
    ]])
    await message.answer("Удалить все твои данные (email и пароль) из базы данных?", reply_markup=kb)


@dp.callback_query(F.data == "delete_confirmed")
async def do_delete(callback: CallbackQuery):
    telegram_id = callback.from_user.id
    stop_worker(telegram_id)
    delete_user(telegram_id)
    inbox_cache.pop(telegram_id, None)
    await callback.message.edit_text("🗑 Аккаунт удалён.", reply_markup=None)
    await safe_answer(callback)


@dp.callback_query(F.data == "delete_cancelled")
async def cancel_delete(callback: CallbackQuery):
    await callback.message.edit_text("Отменено.")
    await safe_answer(callback)


@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено.")


@dp.message(Command("help"))
@dp.message(F.text == "❓ Помощь")
async def cmd_help(message: Message):
    await message.answer(
        "📖 <b>Команды</b>\n\n"
        "/start — подключить почту\n"
        "/inbox — последние 20 писем\n"
        "/unread — непрочитанные письма\n"
        "/search &lt;текст&gt; — поиск по письмам\n"
        "/status — статус и кол-во непрочитанных\n"
        "/stop — остановить мониторинг\n"
        "/delete — удалить аккаунт из БД\n"
        "/help — эта справка\n\n"
        "💡 Поддерживаются Яндекс, Gmail, Mail.ru, Outlook и любой IMAP-сервер.",
        parse_mode="HTML",
        reply_markup=MAIN_KB,
    )


