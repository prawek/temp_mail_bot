import html

from aiogram import Dispatcher, F, types
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest

from mail_api import MailError, get_message, get_messages, get_token, register_mailbox

users_db = {}
dp = Dispatcher()


# --- FSM Состояния для входа ---
class LoginState(StatesGroup):
    waiting_for_address = State()
    waiting_for_password = State()


async def acknowledge(callback, text=None):
    try:
        await callback.answer(text, show_alert=bool(text))
    except TelegramBadRequest:
        # После холодного старта Telegram может уже не принимать ответ на кнопку.
        if text:
            await callback.message.answer(text, reply_markup=main_menu())


# --- Клавиатуры ---

def main_menu():
    builder = InlineKeyboardBuilder()
    builder.button(text="🆕 Создать ящик", callback_data="create_mail")
    builder.button(text="🔑 Войти в ящик", callback_data="login_mail")
    builder.button(text="📥 Проверить входящие", callback_data="check_mail")
    builder.adjust(1)
    return builder.as_markup()


def cancel_menu():
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data="cancel_action")
    return builder.as_markup()


# --- Обработчики команд и событий Telegram ---

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 Привет! Я бот для работы с временной почтой https://mail.tm.\n\n"
        "Выберите нужное действие:",
        reply_markup=main_menu(),
        disable_web_page_preview=True
    )


# Обработчик отмены любого действия (FSM)
@dp.callback_query(F.data == "cancel_action")
async def process_cancel(callback: types.CallbackQuery, state: FSMContext):
    await acknowledge(callback)
    await state.clear()
    await callback.message.edit_text(
        "🚫 Действие отменено.",
        reply_markup=main_menu()
    )


# === БЛОК СОЗДАНИЯ ЯЩИКА ===

@dp.callback_query(F.data == "create_mail")
async def process_create_mail(callback: types.CallbackQuery):
    await acknowledge(callback)
    await callback.message.edit_text("⏳ Генерирую адрес и регистрирую ящик...")
    try:
        address, password, token = await register_mailbox()
    except MailError as exc:
        await callback.message.edit_text(f"❌ {exc}", reply_markup=main_menu())
        return

    if token:
        users_db[callback.from_user.id] = {"address": address, "token": token}
        status = "✅ Ваш новый почтовый ящик готов!"
    else:
        status = "⚠️ Ящик создан, но войти не удалось. Войдите вручную позже."

    await callback.message.edit_text(
        f"<b>{status}</b>\n\n"
        f"📧 <b>Адрес:</b> <code>{html.escape(address)}</code>\n"
        f"🔑 <b>Пароль:</b> <code>{password}</code>\n\n"
        "<i>Сохраните адрес и пароль для повторного входа.</i>",
        parse_mode="HTML",
        reply_markup=main_menu()
    )


# === БЛОК АВТОРИЗАЦИИ (ВХОДА) ===

@dp.callback_query(F.data == "login_mail")
async def process_login_start(callback: types.CallbackQuery, state: FSMContext):
    await acknowledge(callback)
    await callback.message.edit_text(
        "Введите адрес вашей почты (например, <code>example@domain.com</code>):",
        parse_mode="HTML",
        reply_markup=cancel_menu()
    )
    await state.set_state(LoginState.waiting_for_address)


@dp.message(LoginState.waiting_for_address)
async def process_login_address(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Пришлите адрес текстом.", reply_markup=cancel_menu())
        return
    address = message.text.strip()
    await state.update_data(address=address)

    await message.answer(
        f"📧 Адрес: <b>{html.escape(address)}</b>\n\nТеперь введите пароль от ящика:",
        parse_mode="HTML",
        reply_markup=cancel_menu()
    )
    await state.set_state(LoginState.waiting_for_password)


@dp.message(LoginState.waiting_for_password)
async def process_login_password(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Пришлите пароль текстом.", reply_markup=cancel_menu())
        return
    password = message.text.strip()
    user_data = await state.get_data()
    address = user_data["address"]

    try:
        await message.delete()
    except Exception:
        pass

    msg = await message.answer("⏳ Авторизация...")

    await state.clear()
    try:
        token = await get_token(address, password)
    except MailError as exc:
        await msg.edit_text(f"❌ {exc}", reply_markup=main_menu())
        return

    if token:
        users_db[message.from_user.id] = {"address": address, "token": token}
        await msg.edit_text(
            f"✅ <b>Вы успешно вошли в почту!</b>\n\n"
            f"Текущий ящик: <code>{html.escape(address)}</code>",
            parse_mode="HTML",
            reply_markup=main_menu()
        )
    else:
        await msg.edit_text(
            "❌ <b>Неверный адрес или пароль.</b>\nПожалуйста, попробуйте снова.",
            parse_mode="HTML",
            reply_markup=main_menu()
        )


# === БЛОК ПРОВЕРКИ И ЧТЕНИЯ ПИСЕМ ===

@dp.callback_query(F.data == "check_mail")
async def process_check_mail(callback: types.CallbackQuery):
    user_data = users_db.get(callback.from_user.id)
    if not user_data:
        await acknowledge(callback, "У вас нет активного ящика. Создайте его или войдите!")
        return

    await acknowledge(callback)
    await callback.message.edit_text("⏳ Проверяю входящие...")
    token = user_data["token"]

    try:
        messages = await get_messages(token)
        if not messages:
            await callback.message.edit_text(
                f"📬 Входящих писем пока нет.\n\nТекущий ящик: <code>{html.escape(user_data['address'])}</code>",
                parse_mode="HTML",
                reply_markup=main_menu()
            )
            return

        builder = InlineKeyboardBuilder()
        text = f"📬 <b>Входящие письма</b> (последние 5):\n\n"

        for idx, msg in enumerate(messages[:5]):
            sender = html.escape((msg.get("from") or {}).get("address") or "Неизвестен")
            subject = html.escape((msg.get("subject") or "Без темы")[:400])
            text += f"{idx + 1}. <b>От:</b> <code>{sender}</code>\n<b>Тема:</b> {subject}\n\n"
            builder.button(text=f"Читать письмо {idx + 1}", callback_data=f"read_{msg['id']}")

        builder.button(text="🔙 Назад", callback_data="back_to_main")
        builder.adjust(1)

        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())
    except MailError as exc:
        await callback.message.edit_text(f"❌ {exc}", reply_markup=main_menu())


@dp.callback_query(F.data.startswith("read_"))
async def process_read_mail(callback: types.CallbackQuery):
    msg_id = callback.data.split("_", 1)[1]
    user_data = users_db.get(callback.from_user.id)

    if not user_data:
        await acknowledge(callback, "Сессия истекла. Войдите в ящик заново.")
        return

    await acknowledge(callback)
    await callback.message.edit_text("⏳ Загружаю письмо...")
    try:
        msg = await get_message(user_data["token"], msg_id)

        subject = html.escape((msg.get("subject") or "Без темы")[:400])
        from_email = html.escape((msg.get("from") or {}).get("address") or "Неизвестен")

        raw_body = msg.get("text") or ""
        body = html.escape(raw_body[:3000]) if raw_body else "<i>Текст письма отсутствует.</i>"
        if len(raw_body) > 3000:
            body += "\n\n...[ТЕКСТ ОБРЕЗАН]..."

        text = (
            f"📨 <b>От:</b> <code>{from_email}</code>\n"
            f"📝 <b>Тема:</b> {subject}\n"
            f"〰️〰️〰️〰️〰️〰️〰️〰️〰️\n"
            f"{body}"
        )

        builder = InlineKeyboardBuilder()
        builder.button(text="🔙 К списку писем", callback_data="check_mail")

        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())
    except MailError as exc:
        await callback.message.edit_text(f"❌ {exc}", reply_markup=main_menu())


@dp.callback_query(F.data == "back_to_main")
async def process_back(callback: types.CallbackQuery):
    await acknowledge(callback)
    await callback.message.edit_text(
        "👋 Вы вернулись в главное меню.\n\nВыберите действие ниже:",
        reply_markup=main_menu()
    )
