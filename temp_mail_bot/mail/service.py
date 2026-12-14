import logging
import os

from .dropmail import DropMail
from .guerrilla import GuerrillaMail
from .models import (
    SESSION_EXPIRED, Mailbox, MailError, Message, Provider, Registration, domain_of, valid_address,
)
from .rest import MailREST

logger = logging.getLogger(__name__)


class MailService:
    def __init__(self, providers: list[Provider]):
        self.providers = {provider.name: provider for provider in providers}

    def provider(self, name: str) -> Provider:
        try:
            return self.providers[name]
        except KeyError:
            raise MailError("Этот почтовый сервис сейчас недоступен.") from None

    async def create(self, previous: Mailbox | None = None) -> Registration:
        providers = list(self.providers.values())
        excluded_domain = domain_of(previous.address) if previous else None
        if previous and previous.provider in self.providers:
            start = list(self.providers).index(previous.provider) + 1
            providers = providers[start:] + providers[:start]

        incomplete = None
        for provider in providers:
            try:
                result = await provider.create(excluded_domain)
            except MailError as exc:
                logger.warning("%s: %s", provider.name, exc)
                continue
            if result.mailbox.token:
                return result
            if incomplete is None:
                incomplete = result
        if incomplete:
            return incomplete
        if previous:
            raise MailError("Сейчас не удалось получить ящик на другом домене. Попробуйте позже.")
        raise MailError("Создание ящиков временно недоступно. Попробуйте через минуту.")

    async def login(self, provider: str, address: str, credential: str) -> Mailbox | None:
        if not valid_address(address) or not credential:
            return None
        return await self.provider(provider).login(address, credential)

    async def messages(self, mailbox: Mailbox) -> list[Message]:
        if not mailbox.token:
            raise MailError(SESSION_EXPIRED)
        return await self.provider(mailbox.provider).messages(mailbox)

    async def message(self, mailbox: Mailbox, message_id: str) -> Message:
        if not mailbox.token:
            raise MailError(SESSION_EXPIRED)
        return await self.provider(mailbox.provider).message(mailbox, message_id)


def configured_mail_service() -> MailService:
    providers: list[Provider] = [MailREST("Mail.tm", "https://api.mail.tm"), GuerrillaMail()]
    if token := os.getenv("DROPMAIL_API_TOKEN", "").strip():
        providers.append(DropMail(token))
    providers.append(MailREST("Mail.gw", "https://api.mail.gw"))
    return MailService(providers)


mail = configured_mail_service()
