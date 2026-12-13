import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import (
    Message,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
)

from .config import get_settings

log = logging.getLogger(__name__)
settings = get_settings()


class BotManager:
    """Private owner-only bot. It starts the Mini App; it never handles login secrets."""

    def __init__(self):
        self.bot = None
        self.dp = None
        self.task = None
        self.lock = asyncio.Lock()

    async def start(self, token: str):
        async with self.lock:
            await self._stop_locked()

            if not token:
                log.warning("Bot token is not configured; polling is disabled.")
                return

            self.bot = Bot(token=token)
            self.dp = Dispatcher()
            self.register_handlers(self.dp)

            self.task = asyncio.create_task(
                self.dp.start_polling(self.bot, handle_signals=False)
            )
            log.info("Private Telegram bot polling started.")

    async def stop(self):
        async with self.lock:
            await self._stop_locked()

    async def _stop_locked(self):
        if self.dp:
            try:
                await self.dp.stop_polling()
            except Exception:
                pass

        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception("Bot polling stopped with an error.")

        if self.bot:
            try:
                await self.bot.session.close()
            except Exception:
                log.exception("Could not close bot session.")

        self.bot = None
        self.dp = None
        self.task = None

    def register_handlers(self, dp: Dispatcher):
        @dp.message(CommandStart())
        async def start(message: Message):
            if not message.from_user or not self.allowed(message.from_user.id):
                return

            if not settings.web_app_url.startswith("https://"):
                await message.answer(
                    "آدرس امن Mini App هنوز در تنظیمات سرور ثبت نشده است."
                )
                return

            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="اتصال حساب تلگرام",
                            web_app=WebAppInfo(url=settings.web_app_url),
                        )
                    ]
                ]
            )

            await message.answer(
                "به درگاه خصوصی اتصال حساب‌های ALPHA خوش آمدی.\n\n"
                "برای افزودن حساب، Mini App را باز کن. کد ورود و رمز دومرحله‌ای "
                "فقط در همین محیط امن وارد می‌شوند و در گفتگوی ربات ارسال نمی‌شوند.",
                reply_markup=keyboard,
            )

        log.info("Private bot handlers registered.")

    @staticmethod
    def allowed(user_id: int) -> bool:
        return bool(settings.owner_ids) and user_id in settings.owner_ids
