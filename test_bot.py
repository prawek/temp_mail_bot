import asyncio
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from aiogram import Bot
from aiogram.methods import SendMessage
from aiohttp.test_utils import TestClient, TestServer

import mail_api
import main
import tg_bot


class MailTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.request = self.enterContext(patch.object(httpx.AsyncClient, "request", new_callable=AsyncMock))
        self.enterContext(patch.object(asyncio, "sleep", new_callable=AsyncMock))
        self.enterContext(patch.dict(tg_bot.users_db, clear=True))

    async def test_domains_retry_after_empty_body(self):
        self.request.side_effect = [
            httpx.Response(200, content=b""),
            httpx.Response(200, json={"hydra:member": [
                {"domain": "disabled.test", "isActive": False}, {"domain": "mail.test"}
            ]}),
        ]
        self.assertEqual(await mail_api.get_domain(), "mail.test")

    async def test_mailbox_and_inbox(self):
        self.request.side_effect = [
            httpx.Response(200, json={"hydra:member": [{"domain": "mail.test"}]}),
            httpx.Response(201, json={"address": "aaaaaaaa@mail.test"}),
            httpx.Response(200, json={"token": "test-token"}),
            httpx.Response(200, json={"hydra:member": [{"id": "123"}]}),
            httpx.Response(200, json={"id": "123", "text": "hello"}),
        ]
        with patch("mail_api.secrets.choice", return_value="a"):
            address, _, token = await mail_api.register_mailbox()
        self.assertEqual(address, "aaaaaaaa@mail.test")
        self.assertEqual(token, "test-token")
        messages = await mail_api.get_messages(token)
        message = await mail_api.get_message(token, messages[0]["id"])
        self.assertEqual(message["text"], "hello")

    async def test_failed_registration_is_never_repeated(self):
        self.request.side_effect = httpx.ReadTimeout("timeout")
        with self.assertRaises(mail_api.MailError):
            await mail_api.create_account("test@example.com", "password")
        self.request.assert_awaited_once()

    async def test_inbox_errors_are_not_empty_inboxes(self):
        for response in (httpx.Response(401), httpx.Response(429), httpx.Response(503),
                         httpx.Response(200, json={}), httpx.Response(200, json={"member": [None]})):
            self.request.return_value = response
            with self.assertRaises(mail_api.MailError):
                await mail_api.get_messages("test")
        self.request.return_value = httpx.Response(200, json={"hydra:member": []})
        self.assertEqual(await mail_api.get_messages("test"), [])

    async def test_html_instead_of_json_restores_menu(self):
        self.request.return_value = httpx.Response(200, text="<html>Error</html>")
        callback = AsyncMock()
        await tg_bot.process_create_mail(callback)
        call = callback.message.edit_text.await_args
        self.assertIn("временно недоступен", call.args[0])
        self.assertEqual(call.kwargs["reply_markup"], tg_bot.main_menu())
        self.assertFalse(tg_bot.users_db)

    async def test_token_failure_after_registration_keeps_credentials(self):
        async def respond(method, path, *, json):
            if path == "/domains":
                return httpx.Response(200, json={"member": [{"domain": "mail.test"}]})
            if path == "/accounts":
                return httpx.Response(201, json={"address": json["address"]})
            return httpx.Response(200, json={})

        self.request.side_effect = respond
        callback = AsyncMock()
        await tg_bot.process_create_mail(callback)
        credentials = self.request.await_args_list[1].kwargs["json"]
        reply = callback.message.edit_text.await_args.args[0]
        self.assertIn(credentials["address"], reply)
        self.assertIn(credentials["password"], reply)
        self.assertFalse(tg_bot.users_db)

    async def test_login_timeout_clears_state(self):
        self.request.side_effect = httpx.ReadTimeout("timeout")
        message = AsyncMock()
        message.text = "password"
        state = AsyncMock()
        state.get_data.return_value = {"address": "test@example.com"}
        await tg_bot.process_login_password(message, state)
        state.clear.assert_awaited_once()
        self.assertIn("временно недоступен", message.answer.return_value.edit_text.await_args.args[0])


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    async def test_webhook_authentication_and_start(self):
        bot = Bot("123456:test")
        sent = asyncio.Queue()

        async def send(bot, method, **kwargs):
            await sent.put(method)
            return True

        with patch.dict(os.environ, VK_TOKEN=""), patch.object(bot, "set_webhook", AsyncMock()) as register:
            bot.session.make_request = send
            app = main.create_app(bot, "https://example.com/")
            async with TestClient(TestServer(app)) as client:
                self.assertEqual(await (await client.get("/")).text(), "OK")
                register.assert_awaited_once()
                self.assertEqual(register.await_args.args[0], "https://example.com/telegram")
                self.assertEqual((await client.post("/telegram", json={})).status, 401)
                update = {"update_id": 1, "message": {
                    "message_id": 1, "date": 1234567890, "text": "/start",
                    "chat": {"id": 123, "type": "private"},
                    "from": {"id": 123, "is_bot": False, "first_name": "Test"},
                }}
                headers = {"X-Telegram-Bot-Api-Secret-Token": register.await_args.kwargs["secret_token"]}
                response = await client.post("/telegram", headers=headers, json=update)
                self.assertEqual(response.status, 200)
                result = await asyncio.wait_for(sent.get(), timeout=3)
                self.assertIsInstance(result, SendMessage)
                self.assertEqual(result.reply_markup, tg_bot.main_menu())

    async def test_vk_exception_does_not_stop_telegram(self):
        vk = MagicMock()
        vk.vk_bot.run_polling = AsyncMock(side_effect=RuntimeError())
        with patch.dict("sys.modules", vk_bot=vk), patch.object(asyncio, "sleep", side_effect=asyncio.CancelledError):
            with self.assertLogs(level="ERROR"), self.assertRaises(asyncio.CancelledError):
                await main.run_vk()
            vk.vk_bot.run_polling.assert_awaited_once()
