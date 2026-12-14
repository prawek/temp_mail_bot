from dataclasses import dataclass, field
from typing import Protocol


class MailError(Exception):
    """Ошибка, текст которой можно показать в боте."""


NO_DOMAINS = "Нет доступных почтовых доменов."
UNAVAILABLE = "Почтовый сервис временно недоступен. Попробуйте через минуту."
RATE_LIMIT = "Почтовый сервис ограничил частоту запросов. Попробуйте через минуту."
SESSION_EXPIRED = "Сессия истекла. Войдите в ящик заново."
MESSAGE_MISSING = "Письмо не найдено. Обновите список входящих."


def domain_of(address: str) -> str:
    return address.rpartition("@")[2].lower()


def valid_address(address: str) -> bool:
    local, _, domain = address.partition("@")
    return bool(local and domain and "@" not in domain and len(address) <= 254
                and not any(char.isspace() for char in address))


@dataclass(frozen=True)
class Mailbox:
    provider: str
    address: str
    token: str | None = field(repr=False)


@dataclass(frozen=True)
class Registration:
    mailbox: Mailbox
    credential: str = field(repr=False)


@dataclass(frozen=True)
class Message:
    id: str
    sender: str
    subject: str
    text: str = ""


class Provider(Protocol):
    name: str
    credential_label: str

    async def create(self, excluded_domain: str | None) -> Registration: ...
    async def login(self, address: str, credential: str) -> Mailbox | None: ...
    async def messages(self, mailbox: Mailbox) -> list[Message]: ...
    async def message(self, mailbox: Mailbox, message_id: str) -> Message: ...
