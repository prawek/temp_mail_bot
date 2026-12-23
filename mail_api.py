import asyncio
import logging
import secrets
import string

import httpx

API_URL = "https://api.mail.tm"
UNAVAILABLE = "Почтовый сервис Mail.tm временно недоступен. Попробуйте ещё раз через минуту."


class MailError(Exception):
    """Безопасное для показа пользователю сообщение."""


async def _request(path, *, credentials=None, token=None):
    headers = {"Accept": "application/ld+json, application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    method = "POST" if credentials is not None else "GET"
    # Не повторяем регистрацию, если сервер успел создать ящик, но не прислал ответ.
    attempts = 1 if path == "/accounts" else 2
    async with httpx.AsyncClient(base_url=API_URL, timeout=6, headers=headers) as client:
        for attempt in range(attempts):
            if attempt:
                await asyncio.sleep(0.5)
            try:
                response = await client.request(method, path, json=credentials)
            except httpx.RequestError as exc:
                logging.warning("Mail.tm %s %s: %s", method, path, type(exc).__name__)
                continue

            status = response.status_code
            if status == 401 and path == "/token":
                return None
            if not response.is_success:
                logging.warning("Mail.tm %s %s: HTTP %s", method, path, status)
                if status == 429:
                    raise MailError("Слишком много запросов к Mail.tm. Попробуйте через минуту.")
                if status == 401:
                    raise MailError("Сессия истекла. Войдите в ящик заново.")
                if status == 404 and path.startswith("/messages/"):
                    raise MailError("Письмо не найдено. Обновите список входящих.")
                if status == 422 and path == "/accounts":
                    raise MailError("Mail.tm отклонил адрес. Попробуйте создать ящик ещё раз.")
                if status < 500:
                    break
                continue

            try:
                data = response.json()
            except ValueError:
                logging.warning("Mail.tm %s %s: invalid JSON (HTTP %s, %s, %d bytes)",
                                method, path, status, response.headers.get("content-type"), len(response.content))
                continue
            if isinstance(data, dict):
                return data
            logging.warning("Mail.tm %s: unexpected response type", path)
    raise MailError(UNAVAILABLE)


def _members(data):
    items = data.get("hydra:member", data.get("member"))
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise MailError(UNAVAILABLE)
    return items


async def get_domain():
    for item in _members(await _request("/domains")):
        domain = item.get("domain")
        if isinstance(domain, str) and domain and item.get("isActive", True) and not item.get("isPrivate"):
            return domain
    raise MailError("У Mail.tm сейчас нет доступных доменов. Попробуйте позже.")


async def create_account(address, password):
    data = await _request("/accounts", credentials={"address": address, "password": password})
    if data.get("address") != address:
        raise MailError(UNAVAILABLE)


async def register_mailbox():
    domain = await get_domain()
    alphabet = string.ascii_lowercase + string.digits
    username = "".join(secrets.choice(alphabet) for _ in range(8))
    password = "".join(secrets.choice(alphabet) for _ in range(12))
    address = f"{username}@{domain}"
    await create_account(address, password)
    try:
        token = await get_token(address, password)
    except MailError:
        # Ящик уже существует. Пользователю всё равно нужны данные для входа.
        token = None
    return address, password, token


async def get_token(address, password):
    data = await _request("/token", credentials={"address": address, "password": password})
    if data is None:
        return None
    token = data.get("token")
    if not isinstance(token, str) or not token.strip():
        raise MailError(UNAVAILABLE)
    return token


def _validate_message(message):
    sender = message.get("from") or {}
    msg_id = message.get("id")
    if not isinstance(msg_id, str) or not msg_id or len(f"read_{msg_id}".encode()) > 64:
        raise MailError(UNAVAILABLE)
    if not isinstance(sender, dict) or not isinstance(sender.get("address") or "", str):
        raise MailError(UNAVAILABLE)
    if not all(isinstance(message.get(key) or "", str) for key in ("subject", "text")):
        raise MailError(UNAVAILABLE)


async def get_messages(token):
    messages = _members(await _request("/messages", token=token))
    for message in messages:
        _validate_message(message)
    return messages


async def get_message(token, msg_id):
    message = await _request(f"/messages/{msg_id}", token=token)
    _validate_message(message)
    if message.get("id") != msg_id:
        raise MailError(UNAVAILABLE)
    return message
