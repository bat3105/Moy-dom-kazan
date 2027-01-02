import asyncio, html, io, logging, os
from datetime import datetime
from zoneinfo import ZoneInfo
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton,
    ReplyKeyboardRemove, InputMediaPhoto,
)
from dotenv import load_dotenv

load_dotenv()

from db import (
    init_db, add_listing, get_listing,
    list_listings, update_status,
    add_lead,list_leads, delete_lead, get_stats, due_scheduled,
    mark_schedule_sent, add_schedule,
    add_watch_chat, remove_watch_chat,
    list_watch_chats,
)
from ai_helper import (
    FriendlyAIError,
    generate_listing_from_media,
    rewrite_external_ad,
    generate_channel_content,
    extract_leads_from_dump,
    understand_admin_command,
match_owner_with_clients,
)
from tg_monitor import start_tg_monitor

TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")
MAX_PHOTOS = 10

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("moy-dom-kazan")

MENU_BUTTONS = {
    "✨ ИИ-объявление", "➕ Вручную", "📰 Контент-пост",
    "🔁 Переписать чужое", "🔍 Лиды из чатов", "📌 Пост-меню канала",
    "🏠 Объекты", "📊 Статистика", "👥 Заявка клиента",
    "📋 Все заявки",
}

class ListingForm(StatesGroup):
    title, price, address, details, photos, schedule = (
        State(), State(), State(), State(), State(), State()
    )

class AiForm(StatesGroup):
    collect = State()

class RewriteForm(StatesGroup):
    waiting = State()

class DumpForm(StatesGroup):
    waiting = State()

class ChatAddForm(StatesGroup):
    waiting = State()

PENDING_POSTS: dict[int, str] = {}
FOUND_LEADS: dict[str, dict] = {}

def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS

def main_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✨ ИИ-объявление"), KeyboardButton(text="➕ Вручную")],
            [KeyboardButton(text="📰 Контент-пост"), KeyboardButton(text="🔁 Переписать чужое")],
            [KeyboardButton(text="🔍 Лиды из чатов"), KeyboardButton(text="📌 Пост-меню канала")],
            [KeyboardButton(text="👥 Заявка клиента"), KeyboardButton(text="📋 Все заявки")],
            
        ],
        resize_keyboard=True,
    )

def ai_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🪄 Сгенерировать объявление", callback_data="ai_run")],
        [InlineKeyboardButton(text="❌ Отменить", callback_data="cancel")],
    ])

def photo_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Готово с фотографиями", callback_data="photos_done")],
        [InlineKeyboardButton(text="Отменить", callback_data="cancel")],
    ])

def confirm_menu(lid: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Опубликовать сейчас", callback_data=f"pub:{lid}")],
        [InlineKeyboardButton(text="🕒 Запланировать", callback_data=f"sched:{lid}")],
        [InlineKeyboardButton(text="💾 В черновик", callback_data=f"draft:{lid}")],
        [InlineKeyboardButton(text="❌ Отменить", callback_data="cancel")],
    ])

def content_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⛅ Погода в Казани + Гороскоп", callback_data="gen:weather_horoscope")],
        [InlineKeyboardButton(text="💡 Полезный совет по жилью", callback_data="gen:realty_tip")],
        [InlineKeyboardButton(text="😄 Пристойный юмор об аренде", callback_data="gen:humor")],
        [InlineKeyboardButton(text="❌ Отменить", callback_data="cancel")],
    ])

def post_pub_menu(pin=False):
    kb = [[InlineKeyboardButton(text="✅ Опубликовать в канал", callback_data="pub_post")]]
    if pin:
        kb.append([InlineKeyboardButton(text="📌 Опубликовать и закрепить", callback_data="pin_post")])
    kb.append([InlineKeyboardButton(text="❌ Отменить", callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def chats_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📥 Разобрать чат (WA / MAX / TG)", callback_data="chat_dump")],
        [InlineKeyboardButton(text="➕ Добавить группу TG в слежку", callback_data="chat_add")],
        [InlineKeyboardButton(text="📋 Список групп в слежке", callback_data="chat_list")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="cancel")],
    ])

def lead_action_menu(key: str, role: str):
    kb = [[InlineKeyboardButton(text="👥 Сохранить в заявки", callback_data=f"fsave:{key}")]]
    if role == "owner":
        kb.append([InlineKeyboardButton(text="🔁 Переписать в пост канала", callback_data=f"fpost:{key}")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def listing_caption(row):
    text = (
        f"🏡 <b>{row['title']}</b>\n\n"
        f"📍 {row['address']}\n"
        f"💰 <b>{row['price']}</b>\n\n"
        f"{row['details']}\n\n"
        f"🔑 <b>МОЙ ДОМ КАЗАНЬ</b>\n"
        f"📩 По вопросам аренды и просмотра — пишите администратору."
    )
    return text[:1017] + "..." if len(text) > 1020 else text

async def dl_file(bot: Bot, fid: str) -> bytes:
    buf = io.BytesIO()
    info = await bot.get_file(fid)
    await bot.download_file(info.file_path, destination=buf)
    return buf.getvalue()

async def send_listing(bot: Bot, row):
    photos = row["photos"].split("|") if row["photos"] else []
    cap = listing_caption(row)
    if len(photos) > 1:
        media = [InputMediaPhoto(media=photos[0], caption=cap, parse_mode=ParseMode.HTML)]
        media += [InputMediaPhoto(media=p) for p in photos[1:]]
        await bot.send_media_group(CHANNEL_ID, media)
    elif len(photos) == 1:
        await bot.send_photo(CHANNEL_ID, photos[0], caption=cap, parse_mode=ParseMode.HTML)
    else:
        await bot.send_message(CHANNEL_ID, cap, parse_mode=ParseMode.HTML)

async def scheduler(bot: Bot):
    while True:
        try:
            now = datetime.now(ZoneInfo(TIMEZONE)).isoformat(timespec="minutes")
            for row in due_scheduled(now):
                try:
                    await send_listing(bot, row)
                    mark_schedule_sent(row["id"])
                    update_status(row["id"], "published")
                except Exception:
                    log.exception("Schedule send error %s", row["id"])
        except Exception:
            log.exception("Scheduler loop error")
        await asyncio.sleep(30)

async def main():
    init_db()
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def start(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return await m.answer("Бот доступен только администратору.")
        await state.clear()
        await m.answer(
            "🏡 <b>МОЙ ДОМ КАЗАНЬ — ИИ-Панель</b>\n"
            "Выберите действие в меню или просто напишите / наговорите мне задачу голосом:",
            reply_markup=main_menu(),
        )

    @dp.message(Command("cancel"))
    @dp.callback_query(F.data == "cancel")
    async def cancel(ev, state: FSMContext):
        await state.clear()
        msg = ev if isinstance(ev, Message) else ev.message
        await msg.answer("Действие отменено.", reply_markup=main_menu())
        if isinstance(ev, CallbackQuery):
            await ev.answer()

    @dp.message(F.text == "✨ ИИ-объявление")
    async def ai_start(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        await state.set_state(AiForm.collect)
        await state.update_data(photos=[], notes=[], voice_id=None)
        await m.answer(
            "📸 <b>Режим ИИ-объявления</b>\n"
            "1. Отправьте фото квартиры (до 10 шт.).\n"
            "2. Наговорите <b>голосовое</b> или напишите адрес/ЖК, цену и условия.\n"
            "3. Нажмите кнопку ниже:",
            reply_markup=ai_menu(),
        )

    @dp.message(AiForm.collect, F.photo)
    async def ai_photo(m: Message, state: FSMContext):
        data = await state.get_data()
        photos, notes = data.get("photos", []), data.get("notes", [])
        if len(photos) < MAX_PHOTOS:
            photos.append(m.photo[-1].file_id)
        if m.caption:
            notes.append(m.caption.strip())
        await state.update_data(photos=photos, notes=notes)
        if len(photos) == 1 or m.caption:
            await m.answer(
                f"✅ Фото получены ({len(photos)} шт.). Добавьте ещё или нажмите кнопку:",
                reply_markup=ai_menu()
            )

    @dp.message(AiForm.collect, F.voice)
    async def ai_voice(m: Message, state: FSMContext):
        await state.update_data(voice_id=m.voice.file_id)
        await m.answer("🎙 Голосовое принято! Нажмите кнопку для генерации:", reply_markup=ai_menu())

    @dp.message(AiForm.collect, F.text, ~F.text.in_(MENU_BUTTONS))
    async def ai_text(m: Message, state: FSMContext):
        data = await state.get_data()
        notes = data.get("notes", [])
        notes.append(m.text.strip())
        await state.update_data(notes=notes)
        await m.answer("📝 Заметка добавлена! Нажмите кнопку для генерации:", reply_markup=ai_menu())

    @dp.callback_query(F.data == "ai_run")
    async def ai_run(c: CallbackQuery, state: FSMContext):
        if not is_admin(c.from_user.id):
            return
        data = await state.get_data()
        photos, notes, vid = data.get("photos", []), "\n".join(data.get("notes", [])), data.get("voice_id")
        if not photos and not notes and not vid:
            return await c.answer("Сначала отправьте фото, текст или голос!", show_alert=True)
        await c.answer("Запускаю ИИ...")
        wait = await c.message.answer("⏳ <b>Изучаю фото, голос и инфраструктуру района Казани...</b>")
        try:
            p_bytes = [await dl_file(bot, fid) for fid in photos[:6]]
            a_bytes = await dl_file(bot, vid) if vid else None
            res = await generate_listing_from_media(p_bytes, notes, a_bytes)
            lid = add_listing(
                res["title"], res["price"], res["address"], res["details"],
                "|".join(photos), c.from_user.id, "pending"
            )
            row = get_listing(lid)
            await state.clear()
            await wait.delete()
            cap = listing_caption(row)
            await c.message.answer(
                f"👀 <b>Предпросмотр ({len(cap)}/1024 симв.)</b>\n\n{cap}\n\n📷 Фото: {len(photos)} шт.",
                reply_markup=confirm_menu(lid)
            )
        except FriendlyAIError as e:
            await wait.edit_text(f"⚠️ {e}")
        except Exception:
            log.exception("AI error")
            await wait.edit_text("⚠️ Произошла внутренняя ошибка при генерации объявления.")

    @dp.message(F.text == "📰 Контент-пост")
    async def content_cmd(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        await m.answer("Выберите рубрику для канала:", reply_markup=content_menu())

    @dp.message(F.text == "📌 Пост-меню канала")
    async def pin_menu_cmd(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        wait = await m.answer("⏳ Готовлю закреплённую визитку канала...")
        try:
            txt = await generate_channel_content("pinned_menu")
            PENDING_POSTS[m.from_user.id] = txt
            await wait.delete()
            await m.answer(f"👀 <b>Предпросмотр:</b>\n\n{txt}", reply_markup=post_pub_menu(pin=True))
        except FriendlyAIError as e:
            await wait.edit_text(f"⚠️ {e}")
        except Exception:
            log.exception("Pin menu error")
            await wait.edit_text("⚠️ Не удалось подготовить визитку. Попробуйте позже.")

    @dp.callback_query(F.data.startswith("gen:"))
    async def gen_content(c: CallbackQuery):
        if not is_admin(c.from_user.id):
            return
        await c.answer("Пишу пост...")
        wait = await c.message.answer("⏳ Готовлю публикацию...")
        try:
            txt = await generate_channel_content(c.data.split(":")[1])
            PENDING_POSTS[c.from_user.id] = txt
            await wait.delete()
            await c.message.answer(f"👀 <b>Предпросмотр:</b>\n\n{txt}", reply_markup=post_pub_menu(pin=False))
        except FriendlyAIError as e:
            await wait.edit_text(f"⚠️ {e}")
        except Exception:
            log.exception("Gen content error")
            await wait.edit_text("⚠️ Не удалось создать публикацию. Попробуйте позже.")

    @dp.callback_query(F.data.in_({"pub_post", "pin_post"}))
    async def pub_post(c: CallbackQuery):
        txt = PENDING_POSTS.get(c.from_user.id)
        if not txt:
            return await c.answer("Текст устарел", show_alert=True)
        try:
            sent = await bot.send_message(CHANNEL_ID, txt, parse_mode=ParseMode.HTML)
            if c.data == "pin_post":
                await bot.pin_chat_message(CHANNEL_ID, sent.message_id, disable_notification=True)
            await c.message.answer("✅ Опубликовано в канале!", reply_markup=main_menu())
            await c.answer()
        except Exception:
            log.exception("Channel publish error")
            await c.answer("Ошибка публикации в канал. Проверьте права бота в канале.", show_alert=True)

    @dp.message(F.text == "🔁 Переписать чужое")
    async def rew_start(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        await state.set_state(RewriteForm.waiting)
        await m.answer(
            "📋 Пришлите текст чужого объявления — я оформлю его в ваш стиль:",
            reply_markup=ReplyKeyboardRemove()
        )

    @dp.message(RewriteForm.waiting, F.text)
    async def rew_run(m: Message, state: FSMContext):
        wait = await m.answer("⏳ Перерабатываю текст...")
        try:
            txt = await rewrite_external_ad(m.text)
            PENDING_POSTS[m.from_user.id] = txt
            await state.clear()
            await wait.delete()
            await m.answer(f"✨ <b>Готово ({len(txt)} симв.):</b>\n\n{txt}", reply_markup=post_pub_menu(pin=False))
        except FriendlyAIError as e:
            await state.clear()
            await wait.delete()
            await m.answer(f"⚠️ {e}", reply_markup=main_menu())
        except Exception:
            log.exception("Rewrite error")
            await state.clear()
            await wait.delete()
            await m.answer("⚠️ Не удалось переработать текст. Попробуйте позже.", reply_markup=main_menu())

    @dp.message(F.text == "➕ Вручную")
    async def man_start(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        await state.set_state(ListingForm.title)
        await m.answer("Введите заголовок объявления:", reply_markup=ReplyKeyboardRemove())

    @dp.message(ListingForm.title)
    async def man_title(m: Message, state: FSMContext):
        await state.update_data(title=html.escape(m.text.strip()))
        await state.set_state(ListingForm.price)
        await m.answer("Укажите цену и условия по ЖКУ:")

    @dp.message(ListingForm.price)
    async def man_price(m: Message, state: FSMContext):
        await state.update_data(price=html.escape(m.text.strip()))
        await state.set_state(ListingForm.address)
        await m.answer("Укажите адрес и ЖК:")

    @dp.message(ListingForm.address)
    async def man_addr(m: Message, state: FSMContext):
        await state.update_data(address=html.escape(m.text.strip()))
        await state.set_state(ListingForm.details)
        await m.answer("Опишите квартиру и условия:")

    @dp.message(ListingForm.details)
    async def man_det(m: Message, state: FSMContext):
        await state.update_data(details=html.escape(m.text.strip()), photos=[])
        await state.set_state(ListingForm.photos)
        await m.answer("Отправьте фото (до 10 шт.) и нажмите «Готово с фотографиями»:", reply_markup=photo_menu())

    @dp.message(ListingForm.photos, F.photo)
    async def man_photo(m: Message, state: FSMContext):
        data = await state.get_data()
        photos = data.get("photos", [])
        if len(photos) < MAX_PHOTOS:
            photos.append(m.photo[-1].file_id)
        await state.update_data(photos=photos)
        await m.answer(f"Фото: {len(photos)}/{MAX_PHOTOS}", reply_markup=photo_menu())

    @dp.callback_query(F.data == "photos_done")
    async def man_done(c: CallbackQuery, state: FSMContext):
        data = await state.get_data()
        lid = add_listing(
            data["title"], data["price"], data["address"], data["details"],
            "|".join(data.get("photos", [])), c.from_user.id, "pending"
        )
        row = get_listing(lid)
        await state.clear()
        await c.message.answer("👀 <b>Предпросмотр</b>\n\n" + listing_caption(row), reply_markup=confirm_menu(lid))
        await c.answer()

    @dp.callback_query(F.data.startswith("pub:"))
    async def pub_lid(c: CallbackQuery):
        lid = int(c.data.split(":")[1])
        row = get_listing(lid)
        if not row:
            return await c.answer("Не найдено", show_alert=True)
        try:
            await send_listing(bot, row)
            update_status(lid, "published")
            await c.message.answer(f"✅ Объявление №{lid} опубликовано!", reply_markup=main_menu())
            await c.answer()
        except Exception:
            log.exception("Listing publish error")
            await c.answer("Ошибка публикации", show_alert=True)

    @dp.callback_query(F.data.startswith("draft:"))
    async def draft_lid(c: CallbackQuery):
        lid = int(c.data.split(":")[1])
        update_status(lid, "draft")
        await c.message.answer(f"💾 Сохранено в черновики (№{lid}).", reply_markup=main_menu())
        await c.answer()

    @dp.callback_query(F.data.startswith("sched:"))
    async def sched_start(c: CallbackQuery, state: FSMContext):
        await state.set_state(ListingForm.schedule)
        await state.update_data(sid=int(c.data.split(":")[1]))
        await c.message.answer("Введите дату и время (ДД.ММ.ГГГГ ЧЧ:ММ):")
        await c.answer()

    @dp.message(ListingForm.schedule)
    async def sched_end(m: Message, state: FSMContext):
        try:
            dt = datetime.strptime(m.text.strip(), "%d.%m.%Y %H:%M").replace(tzinfo=ZoneInfo(TIMEZONE))
            data = await state.get_data()
            add_schedule(data["sid"], dt.isoformat(timespec="minutes"))
            update_status(data["sid"], "scheduled")
            await state.clear()
            await m.answer(f"🕒 Запланировано на {dt.strftime('%d.%m.%Y %H:%M')}.", reply_markup=main_menu())
        except ValueError:
            await m.answer("Формат: 31.12.2026 12:00")

    @dp.message(F.text == "🏠 Объекты")
    async def objs(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        rows = list_listings(10)
        txt = "\n".join([f"№{r['id']} · {html.escape(str(r['title']))} · {r['status']}" for r in rows]) or "Пока пусто."
        await m.answer(f"<b>Последние объекты:</b>\n{txt}", reply_markup=main_menu())

    @dp.message(F.text == "📊 Статистика")
    async def stats(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        s = get_stats()
        await m.answer(
            f"📊 Всего: {s['total']} | Опубл.: {s['published']} | "
            f"Черновики: {s['draft']} | Заявки: {s['leads']} | Групп TG: {s.get('chats', 0)}",
            reply_markup=main_menu(),
        )

    @dp.message(F.text == "👥 Заявка клиента")
    async def lead_info(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        await m.answer(
            "Формат заявки:\n<code>/lead Имя | Телефон | Запрос</code>\n"
            "Или просто напишите/наговорите мне данные клиента голосом!"
        )

    @dp.message(Command("lead"))
    async def lead_add(m: Message):
        if not is_admin(m.from_user.id):
            return
        parts = [p.strip() for p in (m.text or "").partition(" ")[2].split("|")]
        if len(parts) == 3 and all(parts):
            add_lead(parts[0], parts[1], parts[2])
            await m.answer("✅ Заявка сохранена.", reply_markup=main_menu())
def _render_leads_view():
    leads = list_leads(limit=25)
    if not leads:
        return "📋 <b>Список заявок пуст.</b>\nДобавьте клиента через кнопку «👥 Заявка клиента».", None

    lines = ["📋 <b>Активные заявки клиентов:</b>\n"]
    kb_rows = []
    for item in leads:
        lid = item["id"]
        name = html.escape(str(item.get("name", "Без имени")))
        phone = html.escape(str(item.get("phone", "—")))
        req = html.escape(str(item.get("request", "—")))
        created = str(item.get("created_at", ""))[:10]

        lines.append(
            f"🔹 <b>#{lid} · {name}</b> ({phone})\n"
            f"    📝 {req}\n"
            f"    📅 <i>{created}</i>"
        )
        short_name = item.get("name", f"#{lid}")[:16]
        kb_rows.append([
            InlineKeyboardButton(
                text=f"🗑 Удалить #{lid} ({short_name})",
                callback_data=f"del_lead:{lid}",
            )
        ])

    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    async def _send_extracted_leads(target_msg: Message, raw_text: str):
        wait = await target_msg.answer("🔍 <b>ИИ сканирует переписку (ищу собственников и клиентов, отсеиваю риелторов)...</b>")
        try:
            items = await extract_leads_from_dump(raw_text)
            await wait.delete()
            if not items:
                return await target_msg.answer(
                    "🤷‍♂️ Реальных собственников или клиентов в этом тексте не найдено (только агенты/флуд).",
                    reply_markup=main_menu()
                )
            await target_msg.answer(f"✅ Найдено вариантов: <b>{len(items)}</b>", reply_markup=main_menu())
            active_clients = list_leads(limit=50)    
        

            for idx, it in enumerate(items[:15]):
                key = f"d{int(datetime.now().timestamp())}_{idx}"
                FOUND_LEADS[key] = it
                badge = "🏡 <b>СОБСТВЕННИК (СДАМ)</b>" if it.get("role") == "owner" else "👤 <b>КЛИЕНТ (СНИМУ)</b>"
                summary = html.escape(str(it.get("summary", "")))
                contact = html.escape(str(it.get("contact") or "не указан"))
                raw_snippet = html.escape(str(it.get("raw", ""))[:400])
                match_block = ""
                if it.get("role", "owner") == "owner" and active_clients:
                    offer_desc = f"{it.get('summary', '')}\n{it.get('raw', '')}"
                    matches = await match_owner_with_clients(offer_desc, active_clients)
                    if matches:
                        m_lines = ["\n\n🎯 <b>ПОДХОДИТ ВАШИМ КЛИЕНТАМ:</b>"]
                        for mc in matches:
                            m_name = html.escape(str(mc.get("name", "Клиент")))
                            m_phone = html.escape(str(mc.get("phone", "—")))
                            m_reason = html.escape(str(mc.get("reason", "")))
                            m_lines.append(f"• <b>{m_name}</b> ({m_phone}) — <i>{m_reason}</i>")
                        match_block = "\n".join(m_lines)
                card = (
                    f"{badge}\n"
                    f"📌 {summary}\n"
                    f"📞 Контакт: {contact}\n\n"
                    f"<i>{raw_snippet}</i>"
                    f"{match_block}"
                )
                await target_msg.answer(card, reply_markup=lead_action_menu(key, it.get("role", "tenant")))
        except FriendlyAIError as e:
            await wait.delete()
            await target_msg.answer(f"⚠️ {e}", reply_markup=main_menu())
        except Exception:
            log.exception("Dump parse error")
            await wait.delete()
            await target_msg.answer("⚠️ Не удалось разобрать переписку. Попробуйте позже.", reply_markup=main_menu())

    @dp.message(F.text == "🔍 Лиды из чатов")
    async def chats_cmd(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        await m.answer(
            "🔍 <b>Поиск собственников и клиентов (TG / WhatsApp / MAX)</b>\n"
            "• Группы Telegram сканируются автоматически 24/7.\n"
            "• Из групп WhatsApp и MAX просто скопируйте сообщения и нажмите «Разобрать чат»:",
            reply_markup=chats_menu(),
        )

    @dp.callback_query(F.data == "chat_dump")
    async def chat_dump_start(c: CallbackQuery, state: FSMContext):
        await state.set_state(DumpForm.waiting)
        await c.message.answer(
            "📥 Вставьте сюда скопированные сообщения из группы WhatsApp, MAX или Telegram:",
            reply_markup=ReplyKeyboardRemove()
        )
        await c.answer()

    @dp.message(DumpForm.waiting, F.text)
    async def chat_dump_run(m: Message, state: FSMContext):
        await state.clear()
        await _send_extracted_leads(m, m.text)

    @dp.callback_query(F.data == "chat_add")
    async def chat_add_start(c: CallbackQuery, state: FSMContext):
        await state.set_state(ChatAddForm.waiting)
        await c.message.answer(
            "➕ Отправьте <code>@username</code> или ссылку на открытую группу Telegram (например: <code>@kazan_arenda</code>):"
        )
        await c.answer()

    @dp.message(ChatAddForm.waiting, F.text)
    async def chat_add_run(m: Message, state: FSMContext):
        await state.clear()
        ok = add_watch_chat(m.text.strip())
        msg = f"✅ Группа <b>{html.escape(m.text.strip())}</b> добавлена в мониторинг!" if ok else "ℹ️ Эта группа уже есть в списке."
        await m.answer(msg, reply_markup=main_menu())

    @dp.callback_query(F.data == "chat_list")
    async def chat_list_run(c: CallbackQuery):
        chats = list_watch_chats()
        txt = "\n".join([f"• {html.escape(ch)}" for ch in chats]) if chats else "Список пуст. Добавьте группы через кнопку или ENV WATCH_CHATS."
        await c.message.answer(f"📋 <b>Отслеживаемые группы Telegram:</b>\n{txt}\n\n<i>Удалить: /delchat @username</i>")
        await c.answer()

    @dp.message(Command("delchat"))
    async def del_chat_cmd(m: Message):
        if not is_admin(m.from_user.id):
            return
        ref = (m.text or "").partition(" ")[2].strip()
        if remove_watch_chat(ref):
            await m.answer(f"🗑 Группа <b>{html.escape(ref)}</b> удалена из слежки.")
        else:
            await m.answer("Не найдена. Пример: <code>/delchat @kazan_arenda</code>")

    @dp.callback_query(F.data.startswith("fsave:"))
    async def found_save(c: CallbackQuery):
        it = FOUND_LEADS.get(c.data.split(":")[1])
        if not it:
            return await c.answer("Карточка устарела", show_alert=True)
        role_lbl = "Собственник" if it.get("role") == "owner" else "Арендатор"
        add_lead(
            f"{role_lbl}: {it.get('name', 'Из чата')}",
            it.get("contact") or "см. описание",
            it.get("summary", "")
        )
        await c.answer("✅ Сохранено в базу заявок!", show_alert=True)

    @dp.callback_query(F.data.startswith("fpost:"))
    async def found_to_post(c: CallbackQuery):
        it = FOUND_LEADS.get(c.data.split(":")[1])
        if not it:
            return await c.answer("Карточка устарела", show_alert=True)
        await c.answer("Переписываю под стиль канала...")
        wait = await c.message.answer("⏳ Оформляю объявление собственника для канала...")
        try:
            txt = await rewrite_external_ad(it.get("raw") or it.get("summary", ""))
            PENDING_POSTS[c.from_user.id] = txt
            await wait.delete()
            await c.message.answer(f"✨ <b>Готово для публикации:</b>\n\n{txt}", reply_markup=post_pub_menu(pin=False))
        except FriendlyAIError as e:
            await wait.edit_text(f"⚠️ {e}")
        except Exception:
            log.exception("Found to post error")
            await wait.edit_text("⚠️ Не удалось оформить объявление. Попробуйте позже.")

    @dp.message(F.voice | F.text)
    async def smart_assistant(m: Message):
        if not is_admin(m.from_user.id):
            return
        wait = await m.answer("🧠 <i>Думаю...</i>")
        try:
            a_bytes = await dl_file(bot, m.voice.file_id) if m.voice else None
            res = await understand_admin_command(text=m.text, audio_bytes=a_bytes)
            await wait.delete()
            act = res.get("action", "reply")
            if act == "add_lead":
                name = html.escape(str(res.get("name", "Клиент")))
                phone = html.escape(str(res.get("phone", "не указан")))
                req = html.escape(str(res.get("request", "")))
                add_lead(res.get("name", "Клиент"), res.get("phone", "не указан"), res.get("request", ""))
                await m.answer(
                    f"✅ Записал в заявки:\n👤 <b>{name}</b> | 📞 {phone}\n📝 {req}",
                    reply_markup=main_menu()
                )
            elif act == "make_post":
                ptxt = res.get("post_text", "")
                if res.get("publish_now"):
                    sent = await bot.send_message(CHANNEL_ID, ptxt, parse_mode=ParseMode.HTML)
                    if res.get("pin"):
                        await bot.pin_chat_message(CHANNEL_ID, sent.message_id, disable_notification=True)
                    await m.answer("✅ Готово, сразу опубликовал в канал!", reply_markup=main_menu())
                else:
                    PENDING_POSTS[m.from_user.id] = ptxt
                    await m.answer(
                        f"👀 <b>Подготовил пост:</b>\n\n{ptxt}",
                        reply_markup=post_pub_menu(pin=bool(res.get("pin")))
                    )
            elif act == "add_chat":
                ref = res.get("chat_ref", "").strip()
                add_watch_chat(ref)
                await m.answer(
                    f"✅ Добавил группу <b>{html.escape(ref)}</b> в мониторинг Telegram!",
                    reply_markup=main_menu()
                )
            elif act == "analyze_chat":
                await _send_extracted_leads(m, m.text or "")
            elif act == "get_stats":
                s = get_stats()
                await m.answer(
                    f"📊 Объектов: <b>{s['total']}</b> (опубл. {s['published']}, черновиков {s['draft']}) | "
                    f"Заявок: <b>{s['leads']}</b> | Групп в слежке: <b>{s['chats']}</b>",
                    reply_markup=main_menu()
                )
            else:
                await m.answer(res.get("reply_text", "Готов помочь!"), reply_markup=main_menu())
        except FriendlyAIError as e:
            await wait.delete()
            await m.answer(f"⚠️ {e}", reply_markup=main_menu())
        except Exception:
            log.exception("Assistant error")
            await wait.delete()
            await m.answer("⚠️ Не удалось обработать запрос. Попробуйте ещё раз.", reply_markup=main_menu())
    @dp.message(F.text == "📋 Все заявки")
    async def show_all_leads(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id):
            return
        await state.clear()
        text, kb = _render_leads_view()
        await m.answer(text, reply_markup=kb)

    @dp.callback_query(F.data.startswith("del_lead:"))
    async def cb_delete_lead(cb: CallbackQuery):
        if not is_admin(cb.from_user.id):
            await cb.answer("Нет доступа", show_alert=True)
            return
        try:
            lead_id = int(cb.data.split(":", 1)[1])
        except ValueError:
            await cb.answer("Некорректный ID")
            return

        if delete_lead(lead_id):
            await cb.answer(f"Заявка #{lead_id} удалена")
            text, kb = _render_leads_view()
            await cb.message.edit_text(text, reply_markup=kb)
        else:
            await cb.answer("Заявка уже была удалена", show_alert=True)
        asyncio.create_task(scheduler(bot))
        asyncio.create_task(start_tg_monitor(bot, ADMIN_IDS, FOUND_LEADS, lead_action_menu))
        await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
