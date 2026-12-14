import secrets
import string
from urllib.parse import quote

import httpx

from .html_text import html_to_text
from .http import HTTPError, as_dict, objects, optional_text, request_json, required_text
from .models import (
    MESSAGE_MISSING, NO_DOMAINS, SESSION_EXPIRED, UNAVAILABLE,
    Mailbox, MailError, Message, Registration,
)


class MailREST:
    credential_label = "Пароль"

    def __init__(self, name: str, base_url: str):
        self.name = name
        self.base_url = base_url

    def _client(self, token: str | None = None) -> httpx.AsyncClient:
        headers = {"Accept": "application/ld+json, application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=4)

    async def create(self, excluded_domain: str | None) -> Registration:
        async with self._client() as client:
            domains = members(await request_json(client, "GET", "/domains"))
            for item in domains:
                domain = item.get("domain")
                if not isinstance(domain, str) or not domain or domain.lower() == excluded_domain:
                    continue
                if not item.get("isActive", True) or item.get("isPrivate"):
                    continue
                alphabet = string.ascii_lowercase + string.digits
                address = "".join(secrets.choice(alphabet) for _ in range(12)) + f"@{domain}"
                password = secrets.token_urlsafe(18)
                credentials = {"address": address, "password": password}
                try:
                    account = await request_json(client, "POST", "/accounts", payload=credentials, retry=False)
                except HTTPError as exc:
                    if exc.status in (409, 422):
                        continue
                    raise
                if account.get("address") != address:
                    raise MailError(UNAVAILABLE)
                try:
                    token = await self._login_token(client, credentials)
                except MailError:
                    token = None
                return Registration(Mailbox(self.name, address, token), password)
        raise MailError(NO_DOMAINS)

    async def _login_token(self, client: httpx.AsyncClient, credentials: dict) -> str | None:
        try:
            data = await request_json(client, "POST", "/token", payload=credentials)
        except HTTPError as exc:
            if exc.status == 401:
                return None
            raise
        return required_text(data.get("token"))

    async def login(self, address: str, credential: str) -> Mailbox | None:
        async with self._client() as client:
            token = await self._login_token(client, {"address": address, "password": credential})
        return Mailbox(self.name, address, token) if token else None

    async def _read(self, mailbox: Mailbox, path: str) -> dict:
        async with self._client(mailbox.token) as client:
            try:
                return await request_json(client, "GET", path)
            except HTTPError as exc:
                if exc.status == 401:
                    raise MailError(SESSION_EXPIRED) from exc
                if exc.status == 404 and path != "/messages":
                    raise MailError(MESSAGE_MISSING) from exc
                raise

    async def messages(self, mailbox: Mailbox) -> list[Message]:
        return [parse_message(item) for item in members(await self._read(mailbox, "/messages"))]

    async def message(self, mailbox: Mailbox, message_id: str) -> Message:
        if not message_id or message_id in (".", ".."):
            raise MailError(MESSAGE_MISSING)
        item = await self._read(mailbox, f"/messages/{quote(message_id, safe='')}")
        message = parse_message(item)
        if message.id != message_id:
            raise MailError(UNAVAILABLE)
        return message


def members(data: dict) -> list[dict]:
    return objects(data.get("hydra:member", data.get("member")))


def parse_message(item: dict) -> Message:
    sender = as_dict(item.get("from") or {})
    body = optional_text(item.get("text"))
    html = item.get("html")
    if not body.strip() and isinstance(html, list):
        body = html_to_text("\n".join(part for part in html if isinstance(part, str)))
    return Message(required_text(item.get("id")), optional_text(sender.get("address")),
                   optional_text(item.get("subject")), body)


