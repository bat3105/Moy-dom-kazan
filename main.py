import asyncio
import logging
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove, InputMediaPhoto
)
from dotenv import load_dotenv

from db import init_db, add_listing, get_listing, list_listings, update_status, add_lead, get_stats, due_scheduled, mark_schedule_sent, add_schedule

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")
MAX_PHOTOS = 10

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("moy-dom-kazan")

class ListingForm(StatesGroup):
    title = State()
    price = State()
    address = State()
    details = State()
    photos = State()
    schedule = State()

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

def main_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="➕ Новое объявление"), KeyboardButton(text="🏠 Объекты")],
            [KeyboardButton(text="📊 Статистика"), KeyboardButton(text="👥 Заявка клиента")],
            [KeyboardButton(text="ℹ️ Помощь")]
        ],
        resize_keyboard=True
    )

def photo_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Готово с фотографиями", callback_data="photos_done")],
        [InlineKeyboardButton(text="Отменить", callback_data="cancel")]
    ])

def confirm_menu(listing_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Опубликовать сейчас", callback_data=f"publish:{listing_id}")],
        [InlineKeyboardButton(text="🕒 Запланировать", callback_data=f"schedule:{listing_id}")],
        [InlineKeyboardButton(text="💾 Сохранить черновик", callback_data=f"draft:{listing_id}")],
        [InlineKeyboardButton(text="❌ Отменить", callback_data="cancel")]
    ])

def listing_caption(row):
    return (
        f"🏡 <b>{row['title']}</b>\n\n"
        f"📍 {row['address']}\n"
        f"💰 <b>{row['price']}</b>\n\n"
        f"{row['details']}\n\n"
        f"🔑 <b>МОЙ ДОМ КАЗАНЬ</b>\n"
        f"Сними • Сдай • Найди\n"
        f"📩 По вопросам аренды — напишите администратору."
    )

async def send_listing(bot: Bot, row):
    if not CHANNEL_ID:
        raise RuntimeError("Не задан CHANNEL_ID в .env")
    photos = row["photos"].split("|") if row["photos"] else []
    caption = listing_caption(row)
    if len(photos) > 1:
        media = [InputMediaPhoto(media=photos[0], caption=caption, parse_mode=ParseMode.HTML)]
        media += [InputMediaPhoto(media=p) for p in photos[1:]]
        await bot.send_media_group(CHANNEL_ID, media)
    elif len(photos) == 1:
        await bot.send_photo(CHANNEL_ID, photos[0], caption=caption, parse_mode=ParseMode.HTML)
    else:
        await bot.send_message(CHANNEL_ID, caption, parse_mode=ParseMode.HTML)

async def scheduler(bot: Bot):
    while True:
        try:
            now = datetime.now(ZoneInfo(TIMEZONE)).isoformat(timespec="minutes")
            rows = due_scheduled(now)
            for row in rows:
                try:
                    await send_listing(bot, row)
                    mark_schedule_sent(row["id"])
                    update_status(row["id"], "published")
                    log.info("Scheduled listing %s published", row["id"])
                except Exception:
                    log.exception("Could not publish scheduled listing %s", row["id"])
        except Exception:
            log.exception("Scheduler error")
        await asyncio.sleep(30)

async def main():
    if not TOKEN:
        raise RuntimeError("Добавьте BOT_TOKEN в файл .env")
    if not ADMIN_IDS:
        raise RuntimeError("Добавьте свой Telegram ID в ADMIN_IDS в файл .env")
    init_db()
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def start(message: Message, state: FSMContext):
        if not is_admin(message.from_user.id):
            await message.answer("Этот бот предназначен только для администратора канала.")
            return
        await state.clear()
        await message.answer(
            "🏡 <b>МОЙ ДОМ КАЗАНЬ</b>\nАдминистративная панель готова.\n\nВыберите действие:",
            reply_markup=main_menu()
        )

    @dp.message(Command("id"))
    async def get_id(message: Message):
        await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>")

    @dp.message(Command("cancel"))
    @dp.callback_query(F.data == "cancel")
    async def cancel(event, state: FSMContext):
        await state.clear()
        if isinstance(event, Message):
            await event.answer("Действие отменено.", reply_markup=main_menu())
        else:
            await event.message.answer("Действие отменено.", reply_markup=main_menu())
            await event.answer()

    @dp.message(F.text == "➕ Новое объявление")
    @dp.message(Command("new"))
    async def new_listing(message: Message, state: FSMContext):
        if not is_admin(message.from_user.id): return
        await state.clear()
        await state.set_state(ListingForm.title)
        await message.answer("Введите заголовок объявления.\nНапример: «Светлая 1-комнатная квартира в ЖК Atlantis Deluxe»", reply_markup=ReplyKeyboardRemove())

    @dp.message(ListingForm.title)
    async def get_title(message: Message, state: FSMContext):
        await state.update_data(title=message.text.strip())
        await state.set_state(ListingForm.price)
        await message.answer("Укажите стоимость и коммунальные платежи.\nНапример: 80 000 ₽/мес. + коммунальные услуги")

    @dp.message(ListingForm.price)
    async def get_price(message: Message, state: FSMContext):
        await state.update_data(price=message.text.strip())
        await state.set_state(ListingForm.address)
        await message.answer("Укажите адрес и жилой комплекс.")

    @dp.message(ListingForm.address)
    async def get_address(message: Message, state: FSMContext):
        await state.update_data(address=message.text.strip())
        await state.set_state(ListingForm.details)
        await message.answer("Опишите квартиру, преимущества и условия аренды. Не добавляйте неподтверждённые характеристики.")

    @dp.message(ListingForm.details)
    async def get_details(message: Message, state: FSMContext):
        await state.update_data(details=message.text.strip(), photos=[])
        await state.set_state(ListingForm.photos)
        await message.answer(
            f"Отправьте фотографии квартиры (до {MAX_PHOTOS} штук). После отправки нажмите «Готово с фотографиями».\n"
            "Можно пропустить фотографии, нажав «Готово».",
            reply_markup=photo_menu()
        )

    @dp.message(ListingForm.photos, F.photo)
    async def get_photo(message: Message, state: FSMContext):
        data = await state.get_data()
        photos = data.get("photos", [])
        if len(photos) >= MAX_PHOTOS:
            await message.answer(f"Достигнут предел: {MAX_PHOTOS} фотографий. Нажмите «Готово с фотографиями».")
            return
        photos.append(message.photo[-1].file_id)
        await state.update_data(photos=photos)
        await message.answer(f"Фото добавлено: {len(photos)}/{MAX_PHOTOS}.", reply_markup=photo_menu())

    @dp.message(ListingForm.photos)
    async def wrong_photo(message: Message):
        await message.answer("Пожалуйста, отправьте фотографию или нажмите «Готово с фотографиями».")

    @dp.callback_query(F.data == "photos_done")
    async def photos_done(call: CallbackQuery, state: FSMContext):
        if not is_admin(call.from_user.id):
            await call.answer("Нет доступа", show_alert=True); return
        if await state.get_state() != ListingForm.photos.state:
            await call.answer("Нет активного объявления"); return
        data = await state.get_data()
        listing_id = add_listing(
            data["title"], data["price"], data["address"], data["details"],
            "|".join(data.get("photos", [])), call.from_user.id, "pending"
        )
        row = get_listing(listing_id)
        await state.clear()
        await call.message.answer(
            "👀 <b>Предварительный просмотр</b>\n\n" + listing_caption(row) +
            f"\n\nФотографий: {len(data.get('photos', []))}\nID объявления: {listing_id}",
            reply_markup=confirm_menu(listing_id)
        )
        await call.answer()

    @dp.callback_query(F.data.startswith("publish:"))
    async def publish(call: CallbackQuery):
        if not is_admin(call.from_user.id): await call.answer("Нет доступа", show_alert=True); return
        listing_id = int(call.data.split(":")[1])
        row = get_listing(listing_id)
        if not row: await call.answer("Объявление не найдено", show_alert=True); return
        try:
            await send_listing(bot, row)
            update_status(listing_id, "published")
            await call.message.answer(f"✅ Объявление №{listing_id} опубликовано в канале.", reply_markup=main_menu())
            await call.answer("Опубликовано")
        except Exception as e:
            log.exception("Publish failed")
            await call.answer("Не удалось опубликовать. Проверьте права бота и CHANNEL_ID.", show_alert=True)

    @dp.callback_query(F.data.startswith("draft:"))
    async def draft(call: CallbackQuery):
        if not is_admin(call.from_user.id): await call.answer("Нет доступа", show_alert=True); return
        listing_id = int(call.data.split(":")[1])
        update_status(listing_id, "draft")
        await call.message.answer(f"💾 Объявление №{listing_id} сохранено в черновиках.", reply_markup=main_menu())
        await call.answer()

    @dp.callback_query(F.data.startswith("schedule:"))
    async def schedule_start(call: CallbackQuery, state: FSMContext):
        if not is_admin(call.from_user.id): await call.answer("Нет доступа", show_alert=True); return
        listing_id = int(call.data.split(":")[1])
        await state.set_state(ListingForm.schedule)
        await state.update_data(schedule_listing_id=listing_id)
        await call.message.answer("Введите дату и время публикации в формате ДД.ММ.ГГГГ ЧЧ:ММ по московскому времени.\nНапример: 30.12.2026 10:30")
        await call.answer()

    @dp.message(ListingForm.schedule)
    async def schedule_finish(message: Message, state: FSMContext):
        try:
            dt = datetime.strptime(message.text.strip(), "%d.%m.%Y %H:%M").replace(tzinfo=ZoneInfo(TIMEZONE))
            if dt <= datetime.now(ZoneInfo(TIMEZONE)):
                await message.answer("Укажите время в будущем.")
                return
            data = await state.get_data()
            listing_id = data["schedule_listing_id"]
            add_schedule(listing_id, dt.isoformat(timespec="minutes"))
            update_status(listing_id, "scheduled")
            await state.clear()
            await message.answer(f"🕒 Объявление №{listing_id} запланировано на {dt.strftime('%d.%m.%Y %H:%M')} ({TIMEZONE}).", reply_markup=main_menu())
        except ValueError:
            await message.answer("Неверный формат. Пример: 30.12.2026 10:30")

    @dp.message(F.text == "🏠 Объекты")
    @dp.message(Command("objects"))
    async def objects(message: Message):
        if not is_admin(message.from_user.id): return
        rows = list_listings(10)
        if not rows:
            await message.answer("Пока нет сохранённых объявлений.", reply_markup=main_menu()); return
        lines = ["<b>Последние объявления:</b>"]
        for r in rows:
            lines.append(f"№{r['id']} · {r['title']} · {r['status']}")
        await message.answer("\n".join(lines), reply_markup=main_menu())

    @dp.message(F.text == "📊 Статистика")
    @dp.message(Command("stats"))
    async def stats(message: Message):
        if not is_admin(message.from_user.id): return
        s = get_stats()
        await message.answer(
            "<b>Статистика бота</b>\n"
            f"Всего объявлений: {s['total']}\n"
            f"Черновики: {s['draft']}\n"
            f"Опубликовано: {s['published']}\n"
            f"Запланировано: {s['scheduled']}\n"
            f"Заявок клиентов: {s['leads']}",
            reply_markup=main_menu()
        )

    @dp.message(F.text == "👥 Заявка клиента")
    async def lead_help(message: Message):
        if not is_admin(message.from_user.id): return
        await message.answer("Чтобы сохранить заявку, используйте команду:\n<code>/lead Имя | Телефон | Запрос</code>")

    @dp.message(Command("lead"))
    async def lead(message: Message):
        if not is_admin(message.from_user.id): return
        payload = (message.text or "").partition(" ")[2]
        parts = [p.strip() for p in payload.split("|")]
        if len(parts) != 3 or not all(parts):
            await message.answer("Формат:\n<code>/lead Имя | Телефон | Запрос</code>")
            return
        add_lead(parts[0], parts[1], parts[2])
        await message.answer("✅ Заявка сохранена.", reply_markup=main_menu())

    @dp.message(F.text == "ℹ️ Помощь")
    @dp.message(Command("help"))
    async def help_cmd(message: Message):
        if not is_admin(message.from_user.id): return
        await message.answer(
            "<b>Команды</b>\n"
            "/new — создать объявление\n"
            "/objects — последние объявления\n"
            "/stats — статистика\n"
            "/lead Имя | Телефон | Запрос — сохранить заявку\n"
            "/id — узнать свой Telegram ID\n"
            "/cancel — отменить текущее действие",
            reply_markup=main_menu()
        )

    asyncio.create_task(scheduler(bot))
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
