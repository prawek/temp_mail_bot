from html import escape

from aiogram import Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..mail.models import MailError, valid_address
from ..mail.service import mail
from .common import ATTRIBUTION, LOGIN_FAILED, NO_MAILBOX, OTHER_ADDRESS, STALE_MESSAGE, UserMail, message_body

dp = Dispatcher()
dp.message.filter(F.chat.type == "private")
dp.callback_query.filter(F.message.chat.type == "private")
users: dict[int, UserMail] = {}


class LoginState(StatesGroup):
    provider = State()
    address = State()
    credential = State()


def menu(*buttons):
    builder = InlineKeyboardBuilder()
    for text, data in buttons:
        builder.button(text=text, callback_data=data)
    builder.adjust(1)
    return builder.as_markup()


def main_menu(*, show_alternative=False):
    create = (OTHER_ADDRESS, "other_address") if show_alternative else ("🆕 Создать ящик", "create_mail")
    return menu(create, ("🔑 Войти в ящик", "login_mail"), ("📥 Проверить входящие", "check_mail"))


CANCEL = ("❌ Отмена", "cancel_action")


async def acknowledge(callback, text=None):
    try:
        await callback.answer(text, show_alert=bool(text))
    except TelegramBadRequest:
        if text:
            await callback.message.answer(text, reply_markup=main_menu())


@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    user = users.get(message.from_user.id)
    await message.answer(f"👋 Привет! Я бот для временной почты.\n\n{ATTRIBUTION}",
                         reply_markup=main_menu(show_alternative=bool(user and user.last_issued)),
                         disable_web_page_preview=True)


@dp.callback_query(F.data.in_({"cancel_action", "back_to_main"}))
async def process_back(callback: types.CallbackQuery, state: FSMContext):
    await acknowledge(callback)
    await state.clear()
    user = users.get(callback.from_user.id)
    await callback.message.edit_text("Главное меню", reply_markup=main_menu(show_alternative=bool(user and user.last_issued)))


@dp.callback_query(F.data.in_({"create_mail", "other_address"}))
async def process_create(callback: types.CallbackQuery, state: FSMContext):
    await acknowledge(callback)
    await state.clear()
    await callback.message.edit_text("⏳ Создаю почтовый ящик…")
    user = users.setdefault(callback.from_user.id, UserMail())
    try:
        async with user.lock:
            previous = user.last_issued if callback.data == "other_address" else None
            created = await mail.create(previous)
            mailbox = created.mailbox
            user.last_issued = mailbox
            if mailbox.token:
                user.activate(mailbox)
    except MailError as exc:
        await callback.message.edit_text(f"❌ {exc}", reply_markup=main_menu(show_alternative=bool(previous)))
        return

    label = mail.provider(mailbox.provider).credential_label
    status = "✅ Ящик готов" if mailbox.token else "⚠️ Ящик создан. Попробуйте войти позже."
    await callback.message.edit_text(
        f"<b>{status}</b>\n\n📧 <code>{escape(mailbox.address)}</code>\n"
        f"Почтовый сервис: {mailbox.provider}\n{label}: <code>{escape(created.credential)}</code>\n\n"
        "Сохраните эти данные для повторного входа.",
        parse_mode="HTML", reply_markup=main_menu(show_alternative=True),
    )


@dp.callback_query(F.data == "login_mail")
async def process_login_start(callback: types.CallbackQuery, state: FSMContext):
    await acknowledge(callback)
    await state.set_state(LoginState.provider)
    choices = [(name, f"provider:{name}") for name in mail.providers]
    await callback.message.edit_text("Выберите почтовый сервис вашего ящика.", reply_markup=menu(*choices, CANCEL))


@dp.callback_query(LoginState.provider, F.data.startswith("provider:"))
async def process_login_provider(callback: types.CallbackQuery, state: FSMContext):
    name = callback.data.partition(":")[2]
    if name not in mail.providers:
        await acknowledge(callback, "Этот почтовый сервис сейчас недоступен.")
        return
    await acknowledge(callback)
    await state.update_data(provider=name)
    await state.set_state(LoginState.address)
    await callback.message.edit_text("Введите адрес временной почты.", reply_markup=menu(CANCEL))


@dp.message(LoginState.address)
async def process_login_address(message: types.Message, state: FSMContext):
    address = (message.text or "").strip()
    if not valid_address(address):
        await message.answer("Введите адрес в формате name@example.com.", reply_markup=menu(CANCEL))
        return
    data = await state.update_data(address=address)
    label = mail.provider(data["provider"]).credential_label.lower()
    await state.set_state(LoginState.credential)
    await message.answer(f"Введите {label}.", reply_markup=menu(CANCEL))


@dp.message(LoginState.credential)
async def process_login_credential(message: types.Message, state: FSMContext):
    credential = (message.text or "").strip()
    if not credential:
        await message.answer("Пришлите данные для входа текстом.", reply_markup=menu(CANCEL))
        return
    data = await state.get_data()
    await state.clear()
    try:
        await message.delete()
    except TelegramBadRequest:
        pass
    reply = await message.answer("⏳ Вхожу в ящик…")
    user = users.setdefault(message.from_user.id, UserMail())
    try:
        async with user.lock:
            mailbox = await mail.login(data["provider"], data["address"], credential)
            if mailbox:
                user.activate(mailbox)
    except MailError as exc:
        await reply.edit_text(f"❌ {exc}", reply_markup=main_menu())
        return
    if not mailbox:
        await reply.edit_text(f"❌ {LOGIN_FAILED}", reply_markup=main_menu())
        return
    await reply.edit_text(f"✅ Ящик открыт\n<code>{escape(mailbox.address)}</code>", parse_mode="HTML",
                          reply_markup=main_menu(show_alternative=True))


@dp.callback_query(F.data == "check_mail")
async def process_inbox(callback: types.CallbackQuery):
    user = users.get(callback.from_user.id)
    if not user or not user.mailbox:
        await acknowledge(callback, NO_MAILBOX)
        return
    await acknowledge(callback)
    await callback.message.edit_text("⏳ Проверяю входящие…")
    try:
        async with user.lock:
            mailbox = user.mailbox
            messages = (await mail.messages(mailbox))[:5]
            keys = user.message_buttons(messages)
    except MailError as exc:
        await callback.message.edit_text(f"❌ {exc}", reply_markup=main_menu(show_alternative=True))
        return
    title = "📬 Входящие письма" if messages else "📬 Входящих писем пока нет"
    lines = [f"<b>{title}</b>\n<code>{escape(mailbox.address)}</code>"]
    buttons = []
    for index, (message, key) in enumerate(zip(messages, keys, strict=True), 1):
        sender = escape(message.sender[:254] or "Неизвестен")
        subject = escape(message.subject[:400] or "Без темы")
        lines.append(f"{index}. <b>От:</b> {sender}\n<b>Тема:</b> {subject}")
        buttons.append((f"Читать письмо {index}", f"read_{key}"))
    buttons.append(("🔙 Назад", "back_to_main"))
    markup = menu(*buttons) if messages else main_menu(show_alternative=True)
    await callback.message.edit_text("\n\n".join(lines), parse_mode="HTML", reply_markup=markup)


@dp.callback_query(F.data.startswith("read_"))
async def process_read(callback: types.CallbackQuery):
    user = users.get(callback.from_user.id)
    key = callback.data.partition("_")[2]
    if not user or key not in user.buttons:
        await acknowledge(callback, STALE_MESSAGE)
        return
    mailbox, message_id = user.mailbox, user.buttons[key]
    await acknowledge(callback)
    await callback.message.edit_text("⏳ Загружаю письмо…")
    try:
        message = await mail.message(mailbox, message_id)
    except MailError as exc:
        await callback.message.edit_text(f"❌ {exc}", reply_markup=main_menu(show_alternative=True))
        return
    sender = escape(message.sender[:254] or "Неизвестен")
    subject = escape(message.subject[:400] or "Без темы")
    await callback.message.edit_text(
        f"📨 <b>От:</b> {sender}\n<b>Тема:</b> {subject}\n\n{escape(message_body(message))}",
        parse_mode="HTML", reply_markup=menu(("🔙 К списку писем", "check_mail")), disable_web_page_preview=True,
    )
