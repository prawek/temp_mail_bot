import asyncio
import logging

import httpx

from .models import MailError, RATE_LIMIT, UNAVAILABLE

logger = logging.getLogger(__name__)


class HTTPError(MailError):
    def __init__(self, status: int):
        super().__init__(RATE_LIMIT if status == 429 else UNAVAILABLE)
        self.status = status


async def request_json(client: httpx.AsyncClient, method: str, path: str, *,
                       payload: dict | None = None, form: dict | None = None, retry: bool = True) -> dict:
    for attempt in range(2 if retry else 1):
        if attempt:
            await asyncio.sleep(0.25)
        try:
            async with asyncio.timeout(5):
                response = await client.request(method, path, json=payload, data=form)
        except (httpx.RequestError, TimeoutError) as exc:
            logger.warning("%s %s: %s", client.base_url.host, method, type(exc).__name__)
            continue

        status = response.status_code
        if not response.is_success:
            logger.warning("%s %s: HTTP %s", client.base_url.host, method, status)
            if status < 500 or not retry or attempt:
                raise HTTPError(status)
            continue

        try:
            return as_dict(response.json())
        except (ValueError, MailError):
            logger.warning("%s %s: invalid JSON response", client.base_url.host, method)

    raise MailError(UNAVAILABLE)


def as_dict(value) -> dict:
    if not isinstance(value, dict):
        raise MailError(UNAVAILABLE)
    return value


def objects(value) -> list[dict]:
    if not isinstance(value, list):
        raise MailError(UNAVAILABLE)
    return [as_dict(item) for item in value]


def required_text(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MailError(UNAVAILABLE)
    return value


def optional_text(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise MailError(UNAVAILABLE)
    return value
