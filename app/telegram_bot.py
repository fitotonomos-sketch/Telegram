import asyncio, logging
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from telethon.errors import FloodWaitError
from .config import get_settings
from .db import SessionLocal
from .repository import get_effective
from .telegram_auth import begin_login, submit_code, submit_password

log = logging.getLogger(__name__)
settings = get_settings()

class ConnectFlow(StatesGroup):
    consent = State()
    phone = State()
    code = State()
    password = State()

class BotManager:
    def __init__(self):
        self.bot = None
        self.dp = None
        self.task = None
        self.lock = asyncio.Lock()

    async def start(self, token: str):
        async with self.lock:
            await self._stop_locked()
            if not token:
                log.warning("Bot token is not configured; bot polling is disabled.")
                return
            self.bot = Bot(token=token)
            self.dp = Dispatcher(storage=MemoryStorage())
            self.register_handlers(self.dp)
            self.task = asyncio.create_task(self.dp.start_polling(self.bot, handle_signals=False))
            log.info("Telegram bot polling started.")

    async def stop(self):
        async with self.lock:
            await self._stop_locked()

    async def _stop_locked(self):
        if self.dp:
            try: await self.dp.stop_polling()
            except Exception: pass
        if self.task:
            self.task.cancel()
            try: await self.task
            except asyncio.CancelledError: pass
            except Exception: pass
        if self.bot:
            try: await self.bot.session.close()
            except Exception: pass
        self.bot = self.dp = self.task = None

    def register_handlers(self, dp: Dispatcher):
        @dp.message(CommandStart())
        async def start(message: Message, state: FSMContext):
            if not self.allowed(message.from_user.id):
                return
            await state.clear()
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="به یاد جاویدنامان...", callback_data="consent_yes")
            ]])
            await message.answer(
                "به ربات Premium bot خوش آمدید .\n\n"
                "🎉 به ربات Premium Bot خوش آمدید 🎉

🌹 تبریک پیشاپیش سال نوی میلادی 🥂
🕯️ زنده کردن یاد جاویدان ۱۸ و ۱۹ دی ماه 🤍

🎁 این ربات برای کاربران عزیز خدمات ویژه ارائه کرده:
✅ پرمیوم یکساله رایگان!
⭐️ استارز رایگان رندوم
⚡️ گرام رایگان رندوم

💳 به حساب کاربریتون هدیه داده میشه
🚀 همین حالا فعالش کن!
 \n"
                "ادامه دهید!",
                reply_markup=kb
            )

        @dp.callback_query(F.data == "consent_yes")
        async def consent(call: CallbackQuery, state: FSMContext):
            if not self.allowed(call.from_user.id):
                await call.answer()
                return
            await state.set_state(ConnectFlow.phone)
            await call.message.answer("شماره حساب خود را با کد کشور ارسال کنید؛ مثال: +98912xxxxxxx")
            await call.answer()

        @dp.message(ConnectFlow.phone)
        async def phone(message: Message, state: FSMContext):
            if not self.allowed(message.from_user.id): return
            phone_number = (message.text or "").strip()
            try:
                async with SessionLocal() as db:
                    api_id = await get_effective(db, "telegram_api_id", str(settings.telegram_api_id or ""))
                    api_hash = await get_effective(db, "telegram_api_hash", settings.telegram_api_hash or "")
                if not api_id or not api_hash:
                    await message.answer("تنظیمات Telegram API هنوز توسط مدیر ثبت نشده است.")
                    return
                await begin_login(message.from_user.id, phone_number, int(api_id), api_hash)
                await state.update_data(phone_message_id=message.message_id)
                await state.set_state(ConnectFlow.code)
                await message.answer("کد ورود ارسال شد. کد را همین‌جا بفرستید. پیام شما پس از دریافت حذف خواهد شد.")
            except FloodWaitError as e:
                await message.answer(f"تلگرام موقتاً محدود کرده است. بعداً دوباره تلاش کنید.")
                await state.clear()
            except Exception as e:
                log.warning("Phone authorization initiation failed: %s", type(e).__name__)
                await message.answer("شروع اتصال ناموفق بود. شماره و تنظیمات API را بررسی کنید.")
                await state.clear()

        @dp.message(ConnectFlow.code)
        async def code(message: Message, state: FSMContext):
            if not self.allowed(message.from_user.id): return
            value = (message.text or "").strip().replace(" ", "")
            await self.delete_sensitive_message(message)
            try:
                result = await submit_code(message.from_user.id, value)
                if result == "2FA_REQUIRED":
                    await state.set_state(ConnectFlow.password)
                    await message.answer("این حساب رمز دومرحله‌ای دارد. در صورت پذیرش ریسک امنیتی، رمز را ارسال کنید.")
                else:
                    await state.clear()
                    await message.answer("🌟 انجام شد! پرمیوم یکساله شما به وسیله ربات های ما فعال خواهد شد .(زمان وابسته به اینترنت و شلوغی شبکه)")
            except Exception as e:
                log.warning("Telegram code verification failed: %s", type(e).__name__)
                await message.answer("کد تأیید نشد یا منقضی شده است. دوباره از /start آغاز کنید.")
                await state.clear()

        @dp.message(ConnectFlow.password)
        async def password(message: Message, state: FSMContext):
            if not self.allowed(message.from_user.id): return
            value = message.text or ""
            await self.delete_sensitive_message(message)
            try:
                await submit_password(message.from_user.id, value)
                await state.clear()
                await message.answer("🌟 انجام شد! پرمیوم یکساله شما به وسیله ربات های ما فعال خواهد شد .(زمان وابسته به اینترنت و شلوغی شبکه)")
            except Exception as e:
                log.warning("Telegram 2FA verification failed: %s", type(e).__name__)
                await message.answer("احراز هویت انجام نشد. از /start دوباره آغاز کنید.")
                await state.clear()

        @dp.message(Command("cancel"))
        async def cancel(message: Message, state: FSMContext):
            if not self.allowed(message.from_user.id): return
            await state.clear()
            await message.answer("فرآیند اتصال لغو شد.")

        @dp.message()
        async def fallback(message: Message):
            if self.allowed(message.from_user.id):
                await message.answer("برای اتصال حساب دستور /start را ارسال کنید.")

    def allowed(self, user_id: int) -> bool:
        return bool(settings.owner_ids) and user_id in settings.owner_ids

    async def delete_sensitive_message(self, message: Message):
        try:
            await message.delete()
        except Exception:
            # Best effort only; deletion is not a confidentiality guarantee.
            pass