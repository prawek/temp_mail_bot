import asyncio
import secrets
from dataclasses import dataclass, field

from ..mail.models import Mailbox, Message

OTHER_ADDRESS = "🔄 Другой адрес"
NO_MAILBOX = "У вас нет активного ящика. Создайте ящик или войдите."
STALE_MESSAGE = "Кнопка устарела. Откройте список входящих заново."
LOGIN_FAILED = "Проверьте адрес, почтовый сервис и данные для входа."
ATTRIBUTION = "Почтовые сервисы: https://mail.tm, https://guerrillamail.com и https://mail.gw."


@dataclass
class UserMail:
    mailbox: Mailbox | None = None
    last_issued: Mailbox | None = None
    buttons: dict[str, str] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def activate(self, mailbox: Mailbox):
        self.mailbox = mailbox
        self.last_issued = mailbox
        self.buttons.clear()

    def message_buttons(self, messages: list[Message]):
        keys = [secrets.token_urlsafe(9) for _ in messages]
        self.buttons = {key: message.id for key, message in zip(keys, messages, strict=True)}
        return keys


def message_body(message: Message) -> str:
    if len(message.text) > 2900:
        return message.text[:2900] + "\n\n[Текст обрезан]"
    return message.text or "Текст письма отсутствует."
