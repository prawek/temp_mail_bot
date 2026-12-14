import logging
import secrets

import httpx

from .http import as_dict, objects, optional_text, request_json, required_text
from .models import (
    MESSAGE_MISSING, NO_DOMAINS, RATE_LIMIT, SESSION_EXPIRED, UNAVAILABLE,
    Mailbox, MailError, Message, Registration, domain_of, valid_address,
)

logger = logging.getLogger(__name__)


class DropMail:
    name = "DropMail"
    credential_label = "Ключ восстановления"

    def __init__(self, api_token: str):
        self.api_token = api_token

    async def _query(self, query: str, variables: dict | None = None, *, retry: bool = True) -> dict:
        async with httpx.AsyncClient(base_url="https://dropmail.me", timeout=4,
                                     headers={"Authorization": f"Bearer {self.api_token}"}) as client:
            response = await request_json(client, "POST", "/api/graphql/-",
                                          payload={"query": query, "variables": variables or {}}, retry=retry)
        errors = response.get("errors")
        if errors:
            codes = [as_dict(item.get("extensions", {})).get("code") for item in objects(errors)]
            if "RATE_LIMIT_EXCEEDED" in codes:
                raise MailError(RATE_LIMIT)
            if "SESSION_NOT_FOUND" in codes:
                raise MailError(SESSION_EXPIRED)
            if "DOMAIN_NOT_FOUND" in codes:
                raise MailError(NO_DOMAINS)
            logger.warning("DropMail: GraphQL request failed")
            raise MailError(UNAVAILABLE)
        return as_dict(response.get("data"))

    async def create(self, excluded_domain: str | None) -> Registration:
        data = await self._query("query { domains { id name availableVia health } }")
        domains = []
        for item in objects(data.get("domains")):
            interfaces = item.get("availableVia")
            if (isinstance(interfaces, list) and "API" in interfaces and item.get("health") == "OK"
                    and required_text(item.get("name")).lower() != excluded_domain):
                domains.append(item)
        if not domains:
            raise MailError(NO_DOMAINS)
        domain = secrets.choice(domains)
        data = await self._query(
            "mutation ($domain: ID!) { introduceSession(input: {domainId: $domain})"
            " { id addresses { address restoreKey } } }",
            {"domain": required_text(domain.get("id"))}, retry=False,
        )
        session = as_dict(data.get("introduceSession"))
        addresses = objects(session.get("addresses"))
        if len(addresses) != 1:
            raise MailError(UNAVAILABLE)
        address = required_text(addresses[0].get("address"))
        if not valid_address(address) or domain_of(address) != domain["name"].lower():
            raise MailError(UNAVAILABLE)
        return Registration(Mailbox(self.name, address, required_text(session.get("id"))),
                            required_text(addresses[0].get("restoreKey")))

    async def login(self, address: str, credential: str) -> Mailbox | None:
        data = await self._query("query { sessions { id addresses { address restoreKey } } }")
        for session in objects(data.get("sessions")):
            for item in objects(session.get("addresses") or []):
                if item.get("address") != address:
                    continue
                key = required_text(item.get("restoreKey"))
                if not secrets.compare_digest(key.encode(), credential.encode()):
                    return None
                return Mailbox(self.name, address, required_text(session.get("id")))

        data = await self._query("mutation { introduceSession(input: {withAddress: false}) { id } }", retry=False)
        session_id = required_text(as_dict(data.get("introduceSession")).get("id"))
        data = await self._query(
            "mutation ($input: RestoreAddressInput!) { restoreAddress(input: $input) { address } }",
            {"input": {"sessionId": session_id, "mailAddress": address, "restoreKey": credential}}, retry=False,
        )
        restored = data.get("restoreAddress")
        if restored is None:
            return None
        if as_dict(restored).get("address") != address:
            raise MailError(UNAVAILABLE)
        return Mailbox(self.name, address, session_id)

    async def messages(self, mailbox: Mailbox) -> list[Message]:
        data = await self._query(
            "query ($id: ID!) { session(id: $id) { mails { id fromAddr headerSubject toAddr } } }",
            {"id": mailbox.token},
        )
        if data.get("session") is None:
            raise MailError(SESSION_EXPIRED)
        items = objects(as_dict(data["session"]).get("mails"))
        return [parse_message(item) for item in items if item.get("toAddr") == mailbox.address]

    async def message(self, mailbox: Mailbox, message_id: str) -> Message:
        data = await self._query(
            "query ($session: ID!, $message: ID!) { session(id: $session) { id }"
            " node(id: $message) { ... on Mail { id fromAddr headerSubject toAddr text } } }",
            {"session": mailbox.token, "message": message_id},
        )
        if data.get("session") is None:
            raise MailError(SESSION_EXPIRED)
        item = as_dict(data.get("node") or {})
        if item.get("id") != message_id or item.get("toAddr") != mailbox.address:
            raise MailError(MESSAGE_MISSING)
        return parse_message(item)


def parse_message(item: dict) -> Message:
    return Message(required_text(item.get("id")), optional_text(item.get("fromAddr")),
                   optional_text(item.get("headerSubject")), optional_text(item.get("text")))
