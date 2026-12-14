from html import unescape

import httpx

from .html_text import html_to_text
from .http import objects, optional_text, request_json, required_text
from .models import (
    MESSAGE_MISSING, NO_DOMAINS, SESSION_EXPIRED, UNAVAILABLE,
    Mailbox, MailError, Message, Registration, domain_of, valid_address,
)


class GuerrillaMail:
    name = "Guerrilla Mail"
    credential_label = "Ключ сессии"

    async def _call(self, function: str, *, token: str | None = None, **fields) -> dict:
        form = {"f": function, **fields}
        if token:
            form["sid_token"] = token
        async with httpx.AsyncClient(base_url="https://api.guerrillamail.com", timeout=4) as client:
            return await request_json(client, "POST", "/ajax.php", form=form, retry=False)

    async def create(self, excluded_domain: str | None) -> Registration:
        data = await self._call("get_email_address")
        address = alias_address(data, "email_addr")
        if domain_of(address) == excluded_domain:
            raise MailError(NO_DOMAINS)
        token = required_text(data.get("sid_token"))
        return Registration(Mailbox(self.name, address, token), token)

    async def login(self, address: str, credential: str) -> Mailbox | None:
        data = await self._call("get_email_address", token=credential)
        if data.get("sid_token") != credential or alias_address(data, "email_addr") != address:
            return None
        return Mailbox(self.name, address, credential)

    async def messages(self, mailbox: Mailbox) -> list[Message]:
        data = await self._call("get_email_list", token=mailbox.token, offset="0")
        if data.get("sid_token") != mailbox.token or alias_address(data, "email") != mailbox.address:
            raise MailError(SESSION_EXPIRED)
        return [parse_message(item) for item in objects(data.get("list"))]

    async def message(self, mailbox: Mailbox, message_id: str) -> Message:
        data = await self._call("fetch_email", token=mailbox.token, email_id=message_id)
        if data.get("sid_token") != mailbox.token:
            raise MailError(SESSION_EXPIRED)
        if str(data.get("mail_id")) != message_id:
            raise MailError(MESSAGE_MISSING)
        return parse_message(data)


def alias_address(data: dict, address_field: str) -> str:
    original = required_text(data.get(address_field))
    alias = required_text(data.get("alias"))
    address = alias if "@" in alias else f"{alias}@{domain_of(original)}"
    if not valid_address(address) or address.lower() == original.lower():
        raise MailError(UNAVAILABLE)
    return address


def parse_message(item: dict) -> Message:
    message_id = item.get("mail_id")
    if type(message_id) is not int and not isinstance(message_id, str):
        raise MailError(UNAVAILABLE)
    body = optional_text(item.get("mail_body"))
    if "text/html" in optional_text(item.get("content_type")).lower():
        body = html_to_text(body)
    return Message(str(message_id), optional_text(item.get("mail_from")),
                   unescape(optional_text(item.get("mail_subject"))), body)
