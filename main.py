import asyncio
import hmac
import logging
import os

from aiogram import Bot
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from tg_bot import dp

WEBHOOK_PATH = "/telegram"


async def health_check(request):
    return web.Response(text="OK")


async def run_vk():
    while True:
        try:
            from vk_bot import vk_bot

            await vk_bot.run_polling()
        except Exception as exc:
            logging.error("VK polling failed (%s), restarting in 30s", type(exc).__name__)
        await asyncio.sleep(30)


async def vk_lifecycle(app):
    task = asyncio.create_task(run_vk())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def create_app(bot, public_url):
    app = web.Application()
    app.router.add_get("/", health_check)
    if os.getenv("VK_TOKEN"):
        app.cleanup_ctx.append(vk_lifecycle)

    if public_url:
        # Один секрет для всех экземпляров при перезапуске и смене версии.
        secret = hmac.digest(bot.token.encode(), b"telegram-webhook", "sha256").hex()
        url = public_url.rstrip("/") + WEBHOOK_PATH

        async def register_webhook(app):
            await bot.set_webhook(url, secret_token=secret, allowed_updates=dp.resolve_used_update_types())
            logging.info("Telegram webhook registered at %s", url)

        app.on_startup.append(register_webhook)
        SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=secret).register(app, path=WEBHOOK_PATH)
        setup_application(app, dp, bot=bot)
    return app


async def run_polling(app, bot, port):
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
        if (await bot.get_webhook_info()).url:
            raise RuntimeError("У бота уже настроен webhook. Для локального запуска используйте отдельный BOT_TOKEN.")
        await dp.start_polling(bot, close_bot_session=False)
    finally:
        await runner.cleanup()
        await bot.session.close()


def main():
    logging.basicConfig(level=logging.INFO)
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Переменная окружения BOT_TOKEN не задана!")

    bot = Bot(token=token)
    public_url = os.getenv("RENDER_EXTERNAL_URL")
    port = int(os.getenv("PORT", 8080))
    app = create_app(bot, public_url)
    if public_url:
        web.run_app(app, host="0.0.0.0", port=port)
    else:
        asyncio.run(run_polling(app, bot, port))


if __name__ == "__main__":
    main()
