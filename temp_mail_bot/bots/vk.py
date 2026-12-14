import os

from vkbottle import BaseStateGroup, Keyboard, KeyboardButtonColor, Text
from vkbottle.bot import Bot, Message

from ..mail.models import MailError, valid_address
from ..mail.service import mail
from .common import ATTRIBUTION, LOGIN_FAILED, NO_MAILBOX, OTHER_ADDRESS, STALE_MESSAGE, UserMail, message_body

vk_bot = Bot(token=os.getenv("VK_TOKEN") or "dummy_token")
users: dict[int, UserMail] = {}

CREATE = "🆕 Создать ящик"
LOGIN = "🔑 Войти в ящик"
INBOX = "📥 Проверить входящие"
CANCEL = "❌ Отмена"
BACK = "🔙 Назад к меню"
BACK_TO_INBOX = "🔙 К списку писем"


class LoginState(BaseStateGroup):
    PROVIDER = 1
    ADDRESS = 2
    CREDENTIAL = 3


def main_menu(*, show_alternative=False):
    keyboard = Keyboard(inline=True)
    keyboard.add(Text(OTHER_ADDRESS if show_alternative else CREATE), color=KeyboardButtonColor.POSITIVE).row()
    keyboard.add(Text(LOGIN), color=KeyboardButtonColor.PRIMARY).row()
    keyboard.add(Text(INBOX), color=KeyboardButtonColor.SECONDARY)
    return keyboard.get_json()


def cancel_menu():
    return Keyboard(inline=True).add(Text(CANCEL), color=KeyboardButtonColor.NEGATIVE).get_json()


@vk_bot.on.private_message(text=["/start", "Начать", "Привет"])
async def cmd_start(message: Message):
    await vk_bot.state_dispenser.delete(message.peer_id)
    user = users.get(message.from_id)
    await message.answer(f"👋 Привет! Я бот для временной почты.\n\n{ATTRIBUTION}",
                         keyboard=main_menu(show_alternative=bool(user and user.last_issued)))


@vk_bot.on.private_message(text=[CANCEL, BACK])
async def process_back(message: Message):
    await vk_bot.state_dispenser.delete(message.peer_id)
    user = users.get(message.from_id)
    await message.answer("Главное меню", keyboard=main_menu(show_alternative=bool(user and user.last_issued)))


@vk_bot.on.private_message(text=[CREATE, OTHER_ADDRESS])
async def process_create(message: Message):
    await vk_bot.state_dispenser.delete(message.peer_id)
    await message.answer("⏳ Создаю почтовый ящик…")
    user = users.setdefault(message.from_id, UserMail())
    try:
        async with user.lock:
            previous = user.last_issued if message.text == OTHER_ADDRESS else None
            created = await mail.create(previous)
            mailbox = created.mailbox
            user.last_issued = mailbox
            if mailbox.token:
                user.activate(mailbox)
    except MailError as exc:
        await message.answer(f"❌ {exc}", keyboard=main_menu(show_alternative=bool(previous)))
        return

    label = mail.provider(mailbox.provider).credential_label
    status = "✅ Ящик готов" if mailbox.token else "⚠️ Ящик создан. Попробуйте войти позже."
    await message.answer(
        f"{status}\n\n📧 {mailbox.address}\nПочтовый сервис: {mailbox.provider}\n"
        f"{label}: {created.credential}\n\nСохраните эти данные для повторного входа.",
        keyboard=main_menu(show_alternative=True),
    )


@vk_bot.on.private_message(text=LOGIN)
async def process_login_start(message: Message):
    await vk_bot.state_dispenser.set(message.peer_id, LoginState.PROVIDER)
    keyboard = Keyboard(inline=True)
    for name in mail.providers:
        keyboard.add(Text(name, payload={"cmd": "provider", "name": name})).row()
    keyboard.add(Text(CANCEL), color=KeyboardButtonColor.NEGATIVE)
    await message.answer("Выберите почтовый сервис вашего ящика.", keyboard=keyboard.get_json())


@vk_bot.on.private_message(state=LoginState.PROVIDER, payload_contains={"cmd": "provider"})
async def process_login_provider(message: Message):
    name = message.get_payload_json().get("name")
    if not isinstance(name, str) or name not in mail.providers:
        await message.answer("Этот почтовый сервис сейчас недоступен.", keyboard=main_menu())
        return
    await vk_bot.state_dispenser.set(message.peer_id, LoginState.ADDRESS, provider=name)
    await message.answer("Введите адрес временной почты.", keyboard=cancel_menu())


@vk_bot.on.private_message(text=[INBOX, BACK_TO_INBOX])
async def process_inbox(message: Message):
    user = users.get(message.from_id)
    if not user or not user.mailbox:
        await message.answer(NO_MAILBOX, keyboard=main_menu())
        return
    await message.answer("⏳ Проверяю входящие…")
    try:
        async with user.lock:
            mailbox = user.mailbox
            messages = (await mail.messages(mailbox))[:5]
            keys = user.message_buttons(messages)
    except MailError as exc:
        await message.answer(f"❌ {exc}", keyboard=main_menu(show_alternative=True))
        return
    title = "📬 Входящие письма" if messages else "📬 Входящих писем пока нет"
    lines = [f"{title}\n{mailbox.address}"]
    keyboard = Keyboard(inline=True)
    for index, (item, key) in enumerate(zip(messages, keys, strict=True), 1):
        sender = item.sender[:254] or "Неизвестен"
        subject = item.subject[:400] or "Без темы"
        lines.append(f"{index}. От: {sender}\nТема: {subject}")
        keyboard.add(Text(f"Читать письмо {index}", payload={"cmd": "read", "key": key})).row()
    keyboard.add(Text(BACK))
    markup = keyboard.get_json() if messages else main_menu(show_alternative=True)
    await message.answer("\n\n".join(lines), keyboard=markup)


@vk_bot.on.private_message(payload_contains={"cmd": "read"})
async def process_read(message: Message):
    user = users.get(message.from_id)
    key = message.get_payload_json().get("key")
    if not user or not isinstance(key, str) or key not in user.buttons:
        await message.answer(STALE_MESSAGE, keyboard=main_menu())
        return
    mailbox, message_id = user.mailbox, user.buttons[key]
    await message.answer("⏳ Загружаю письмо…")
    try:
        item = await mail.message(mailbox, message_id)
    except MailError as exc:
        await message.answer(f"❌ {exc}", keyboard=main_menu(show_alternative=True))
        return
    sender = item.sender[:254] or "Неизвестен"
    subject = item.subject[:400] or "Без темы"
    keyboard = Keyboard(inline=True).add(Text(BACK_TO_INBOX), color=KeyboardButtonColor.PRIMARY)
    await message.answer(f"📨 От: {sender}\nТема: {subject}\n\n{message_body(item)}", keyboard=keyboard.get_json())


@vk_bot.on.private_message(state=LoginState.ADDRESS)
async def process_login_address(message: Message):
    address = (message.text or "").strip()
    if not valid_address(address):
        await message.answer("Введите адрес в формате name@example.com.", keyboard=cancel_menu())
        return
    state = await vk_bot.state_dispenser.get(message.peer_id)
    provider = state.payload["provider"]
    label = mail.provider(provider).credential_label.lower()
    await vk_bot.state_dispenser.set(message.peer_id, LoginState.CREDENTIAL, provider=provider, address=address)
    await message.answer(f"Введите {label}.", keyboard=cancel_menu())


@vk_bot.on.private_message(state=LoginState.CREDENTIAL)
async def process_login_credential(message: Message):
    credential = (message.text or "").strip()
    if not credential:
        await message.answer("Пришлите данные для входа текстом.", keyboard=cancel_menu())
        return
    state = await vk_bot.state_dispenser.get(message.peer_id)
    if not state:
        return
    await vk_bot.state_dispenser.delete(message.peer_id)
    await message.answer("⏳ Вхожу в ящик…")
    user = users.setdefault(message.from_id, UserMail())
    try:
        async with user.lock:
            mailbox = await mail.login(state.payload["provider"], state.payload["address"], credential)
            if mailbox:
                user.activate(mailbox)
    except MailError as exc:
        await message.answer(f"❌ {exc}", keyboard=main_menu())
        return
    if not mailbox:
        await message.answer(f"❌ {LOGIN_FAILED}", keyboard=main_menu())
        return
    await message.answer(f"✅ Ящик открыт\n{mailbox.address}", keyboard=main_menu(show_alternative=True))
