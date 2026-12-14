import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram import Bot
from aiogram.methods import SendMessage
from aiohttp.test_utils import TestClient, TestServer

from temp_mail_bot import app
from temp_mail_bot.bots import telegram, vk
from temp_mail_bot.mail.models import Mailbox, MailError, Message, Registration


class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for bot in (telegram, vk):
            self.enterContext(patch.dict(bot.users, clear=True))

    async def test_telegram_creation_error_restores_menu(self):
        callback = AsyncMock(data="create_mail", from_user=SimpleNamespace(id=42))
        with patch.object(telegram.mail, "create", side_effect=MailError("Почта временно недоступна")):
            await telegram.process_create(callback, AsyncMock())
        call = callback.message.edit_text.await_args
        self.assertIn("временно недоступна", call.args[0])
        self.assertEqual(call.kwargs["reply_markup"], telegram.main_menu())
        self.assertIsNone(telegram.users[42].mailbox)

    async def test_telegram_login_clears_state_on_error(self):
        message = AsyncMock(text="password", from_user=SimpleNamespace(id=42))
        state = AsyncMock()
        state.get_data.return_value = {"address": "test@example.com", "provider": "Mail.tm"}
        with patch.object(telegram.mail, "login", side_effect=MailError("Почта временно недоступна")):
            await telegram.process_login_credential(message, state)
        state.clear.assert_awaited_once()
        self.assertIn("временно недоступна", message.answer.return_value.edit_text.await_args.args[0])

    async def test_telegram_reads_long_message_id_and_rejects_old_button_after_switch(self):
        first = Mailbox("Mail.tm", "box@primary.test", "token")
        second = Mailbox("Mail.gw", "box@reserve.test", "reserve-token")
        callback = AsyncMock(data="create_mail", from_user=SimpleNamespace(id=42))
        with patch.object(telegram.mail, "create", side_effect=[Registration(first, "pw"), Registration(second, "pw")]) as create:
            await telegram.process_create(callback, AsyncMock())
            message = Message("x" * 100, "sender@test", "Subject", "Body")
            with patch.object(telegram.mail, "messages", return_value=[message]):
                await telegram.process_inbox(callback)
            keyboard = callback.message.edit_text.await_args.kwargs["reply_markup"]
            callback.data = keyboard.inline_keyboard[0][0].callback_data
            self.assertLessEqual(len(callback.data.encode()), 64)
            with patch.object(telegram.mail, "message", return_value=message) as read:
                await telegram.process_read(callback)
                read.assert_awaited_once_with(first, message.id)
                old_button = callback.data
                callback.data = "other_address"
                await telegram.process_create(callback, AsyncMock())
                create.assert_awaited_with(first)
                callback.data = old_button
                await telegram.process_read(callback)
                read.assert_awaited_once()

    async def test_vk_switch_and_read_use_correct_mailbox(self):
        user = AsyncMock(text=vk.CREATE, from_id=42, peer_id=42)
        first = Mailbox("Mail.tm", "first@domain.test", "token-1")
        new_box = Mailbox("Mail.gw", "second@reserve.test", "token-2")
        item = Message("email-123", "sender@test", "Subject", "Body")
        with patch.object(vk.mail, "create", side_effect=[Registration(first, "pw"), Registration(new_box, "pw")]) as create:
            await vk.process_create(user)
            user.text = vk.OTHER_ADDRESS
            await vk.process_create(user)
            create.assert_awaited_with(first)
        with patch.object(vk.mail, "messages", return_value=[item]) as inbox:
            await vk.process_inbox(user)
            inbox.assert_awaited_once_with(new_box)
        keyboard = json.loads(user.answer.await_args.kwargs["keyboard"])
        user.get_payload_json = MagicMock(return_value=keyboard["buttons"][0][0]["action"]["payload"])
        with patch.object(vk.mail, "message", return_value=item) as read:
            await vk.process_read(user)
            read.assert_awaited_once_with(new_box, item.id)
        self.assertIn("Body", user.answer.await_args.args[0])


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    async def test_webhook_authentication_and_start(self):
        bot = Bot("123456:test")
        sent = asyncio.Queue()

        async def send(bot, method, **kwargs):
            await sent.put(method)
            return True

        with patch.dict(os.environ, VK_TOKEN=""), patch.object(bot, "set_webhook", AsyncMock()) as register:
            bot.session.make_request = send
            web_app = app.create_app(bot, "https://example.com/")
            async with TestClient(TestServer(web_app)) as client:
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
                self.assertEqual(result.reply_markup, telegram.main_menu())

    async def test_vk_exception_does_not_stop_telegram(self):
        with patch.object(vk.vk_bot, "run_polling", AsyncMock(side_effect=RuntimeError())) as poll:
            with patch.object(asyncio, "sleep", side_effect=asyncio.CancelledError):
                with self.assertLogs(level="ERROR"), self.assertRaises(asyncio.CancelledError):
                    await app.run_vk()
            poll.assert_awaited_once()
