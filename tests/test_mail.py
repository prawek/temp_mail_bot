import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

from temp_mail_bot.mail.dropmail import DropMail
from temp_mail_bot.mail.guerrilla import GuerrillaMail
from temp_mail_bot.mail.models import Mailbox, MailError
from temp_mail_bot.mail.rest import MailREST
from temp_mail_bot.mail.service import MailService


class MailTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.primary = MailREST("Mail.tm", "https://primary.test")
        self.reserve = MailREST("Mail.gw", "https://reserve.test")
        self.service = MailService([self.primary, self.reserve])
        self.calls = []

    def serve(self, respond):
        def handler(request):
            self.calls.append(request)
            return respond(request)

        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kwargs: client(
            transport=httpx.MockTransport(handler), **kwargs,
        )))

    @staticmethod
    def rest_response(request):
        path = request.url.path
        if path == "/domains":
            return httpx.Response(200, json={"hydra:member": [
                {"domain": "disabled.test", "isActive": False}, {"domain": request.url.host},
            ]})
        if path == "/accounts":
            return httpx.Response(201, json={"address": json.loads(request.content)["address"]})
        if path == "/token":
            return httpx.Response(200, json={"token": "mailbox-token"})
        if path == "/messages":
            return httpx.Response(200, json={"member": [{"id": "a-b", "subject": "Подтверждение"}]})
        if path == "/messages/a-b":
            return httpx.Response(200, json={"id": "a-b", "html": [
                '<a href="https://example.test/confirm">Confirm</a>',
            ]})
        raise AssertionError(path)

    async def test_domains_retry_after_empty_body(self):
        self.serve(lambda request: self.rest_response(request) if len(self.calls) > 1 else httpx.Response(200, content=b""))
        created = await self.service.create()
        self.assertTrue(created.mailbox.address.endswith("@primary.test"))
        self.assertEqual([item.url.path for item in self.calls[:2]], ["/domains", "/domains"])

    async def test_fallback_on_empty_domains_and_mailbox_routing(self):
        def respond(request):
            if request.url.host == "primary.test":
                self.assertEqual(request.url.path, "/domains")
                return httpx.Response(200, json={"member": []})
            return self.rest_response(request)

        self.serve(respond)
        created = await self.service.create()
        mailbox = created.mailbox
        self.assertEqual(mailbox.provider, "Mail.gw")
        self.assertTrue(mailbox.address.endswith("@reserve.test"))
        messages = await self.service.messages(mailbox)
        item = await self.service.message(mailbox, messages[0].id)
        self.assertIn("https://example.test/confirm", item.text)
        self.assertEqual(self.calls[-1].headers["Authorization"], "Bearer mailbox-token")
        self.assertEqual([req.url.host for req in self.calls[1:]], ["reserve.test"] * 5)

    async def test_other_address_starts_at_next_provider(self):
        self.serve(self.rest_response)
        previous = Mailbox("Mail.tm", "old@primary.test", "old-token")
        created = await self.service.create(previous)
        self.assertEqual(created.mailbox.provider, "Mail.gw")
        self.assertEqual(self.calls[0].url.host, "reserve.test")

    async def test_other_address_skips_current_domain_across_providers(self):
        def respond(request):
            if request.url.path == "/domains":
                return httpx.Response(200, json={"member": [{"domain": "shared.test"}]})
            raise AssertionError("Should not register on the previous domain")

        self.serve(respond)
        with self.assertRaisesRegex(MailError, "другом домене"):
            await self.service.create(Mailbox("Mail.tm", "old@shared.test", "old-token"))

    async def test_timed_out_registration_is_not_repeated(self):
        def respond(request):
            if request.url.host == "primary.test" and request.url.path == "/accounts":
                raise httpx.ReadTimeout("timeout")
            return self.rest_response(request)

        self.serve(respond)
        self.assertEqual((await self.service.create()).mailbox.provider, "Mail.gw")
        primary_calls = [request.url.path for request in self.calls if request.url.host == "primary.test"]
        self.assertEqual(primary_calls, ["/domains", "/accounts"])

    async def test_token_failure_checks_reserve_and_keeps_confirmed_credentials(self):
        def respond(request):
            if request.url.path == "/token":
                return httpx.Response(500)
            if request.url.host == "reserve.test":
                return httpx.Response(429)
            return self.rest_response(request)

        self.serve(respond)
        created = await self.service.create()
        self.assertEqual(created.mailbox.provider, "Mail.tm")
        self.assertIsNone(created.mailbox.token)
        account = next(request for request in self.calls if request.url.path == "/accounts")
        self.assertEqual(created.credential, json.loads(account.content)["password"])
        self.assertEqual(self.calls[-1].url.host, "reserve.test")

    async def test_inbox_errors_are_not_empty_inboxes(self):
        response = None
        self.serve(lambda request: response)
        box = Mailbox("Mail.tm", "a@primary.test", "token")
        for response in (httpx.Response(401), httpx.Response(429), httpx.Response(503),
                         httpx.Response(200, json={}), httpx.Response(200, json={"member": [None]})):
            with self.subTest(status=response.status_code), self.assertRaises(MailError):
                await self.service.messages(box)
        response = httpx.Response(200, json={"member": []})
        self.assertEqual(await self.service.messages(box), [])
        self.assertEqual({request.url.host for request in self.calls}, {"primary.test"})

    async def test_login_uses_only_selected_provider(self):
        self.serve(self.rest_response)
        mailbox = await self.service.login("Mail.gw", "user@reserve.test", "password")
        self.assertEqual(mailbox.provider, "Mail.gw")
        self.assertEqual([request.url.host for request in self.calls], ["reserve.test"])

    async def test_dropmail_contract_and_mailbox_binding(self):
        address = "box@free.test"

        def respond(request):
            self.assertEqual(request.url.path, "/api/graphql/-")
            self.assertEqual(request.headers["Authorization"], "Bearer af_mock")
            body = json.loads(request.content)
            query = body["query"]
            addresses = [{"address": address, "restoreKey": "restore-key"}]
            session = {"id": "session-1", "addresses": addresses}
            item = {"id": "x" * 100, "fromAddr": "sender@test", "headerSubject": "Code", "toAddr": address}
            if "domains" in query:
                data = {"domains": [{"id": "domain-1", "name": "free.test", "availableVia": ["API"], "health": "OK"}]}
            elif "introduceSession" in query:
                self.assertEqual(body["variables"], {"domain": "domain-1"})
                data = {"introduceSession": session}
            elif "sessions" in query:
                data = {"sessions": [session]}
            elif "node(" in query:
                self.assertEqual(body["variables"]["session"], "session-1")
                recipient = address if body["variables"]["message"] == item["id"] else "other@free.test"
                data = {"session": session, "node": {**item, "id": body["variables"]["message"],
                                                     "text": "Code 42", "toAddr": recipient}}
            else:
                self.assertEqual(body["variables"], {"id": "session-1"})
                data = {"session": {"mails": [item]}}
            return httpx.Response(200, json={"data": data})

        self.serve(respond)
        dropmail = DropMail("af_mock")
        created = await dropmail.create(None)
        self.assertEqual(created.mailbox.address, address)
        self.assertIsNone(await dropmail.login(address, "bad-key"))
        self.assertEqual(await dropmail.login(address, created.credential), created.mailbox)
        listed, = await dropmail.messages(created.mailbox)
        self.assertEqual((await dropmail.message(created.mailbox, listed.id)).text, "Code 42")
        with self.assertRaisesRegex(MailError, "Письмо не найдено"):
            await dropmail.message(created.mailbox, "another-id")

    async def test_guerrilla_alias_session_and_message(self):
        def respond(request):
            self.assertEqual(request.url.path, "/ajax.php")
            self.assertFalse(request.url.query)
            form = parse_qs(request.content.decode())
            address = {"email_addr": "raw@guerrilla.test", "alias": "masked+abc", "sid_token": "session-key"}
            item = {"mail_id": 42, "mail_subject": "A &amp; B", "mail_from": "sender@test", "content_type": "text/html",
                    "mail_body": '<p>Code <b>123</b> <a href="https://example.test">link</a></p>'}
            if form["f"] == ["get_email_address"]:
                return httpx.Response(200, json=address)
            self.assertEqual(form["sid_token"], ["session-key"])
            if form["f"] == ["get_email_list"]:
                return httpx.Response(200, json={**address, "email": address["email_addr"], "list": [item]})
            self.assertEqual(form["email_id"], ["42"])
            return httpx.Response(200, json={**item, "sid_token": "session-key"})

        self.serve(respond)
        provider = GuerrillaMail()
        created = await provider.create(None)
        self.assertEqual(created.mailbox.address, "masked+abc@guerrilla.test")
        self.assertEqual(await provider.login(created.mailbox.address, created.credential), created.mailbox)
        with self.assertRaisesRegex(MailError, "Нет доступных"):
            await provider.create("guerrilla.test")
        listed, = await provider.messages(created.mailbox)
        item = await provider.message(created.mailbox, listed.id)
        self.assertEqual(item.subject, "A & B")
        self.assertIn("Code 123", item.text)
        self.assertIn("https://example.test", item.text)
