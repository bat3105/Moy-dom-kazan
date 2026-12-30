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
        await m.answer("🏡 <b>МОЙ ДОМ КАЗАНЬ — ИИ-Панель</b>\nВыберите действие в меню:", reply_markup=main_menu())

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
        if not is_admin(m.from_user.id): return
        await state.clear()
        await state.set_state(AiForm.collect)
        await state.update_data(photos=[], notes=[], voice_id=None)
        await m.answer(
            "📸 <b>Режим ИИ-объявления</b>\n"
            "1. Отправьте фото квартиры (до 10 шт.).\n"
            "2. Наговорите <b>голосовое</b> или напишите адрес/ЖК, цену и условия.\n"
            "3. Нажмите кнопку ниже:", reply_markup=ai_menu()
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
            await m.answer(f"✅ Фото получены ({len(photos)} шт.). Добавьте ещё или нажмите кнопку:", reply_markup=ai_menu())

    @dp.message(AiForm.collect, F.voice)
    async def ai_voice(m: Message, state: FSMContext):
        await state.update_data(voice_id=m.voice.file_id)
        await m.answer("🎙 Голосовое принято! Нажмите кнопку для генерации:", reply_markup=ai_menu())

    @dp.message(AiForm.collect, F.text)
    async def ai_text(m: Message, state: FSMContext):
        data = await state.get_data()
        notes = data.get("notes", [])
        notes.append(m.text.strip())
        await state.update_data(notes=notes)
        await m.answer("📝 Заметка добавлена! Нажмите кнопку для генерации:", reply_markup=ai_menu())
@dp.callback_query(F.data == "ai_run")
    async def ai_run(c: CallbackQuery, state: FSMContext):
        if not is_admin(c.from_user.id): return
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
            lid = add_listing(res["title"], res["price"], res["address"], res["details"], "|".join(photos), c.from_user.id, "pending")
            row = get_listing(lid)
            await state.clear()
            await wait.delete()
            cap = listing_caption(row)
            await c.message.answer(f"👀 <b>Предпросмотр ({len(cap)}/1024 симв.)</b>\n\n{cap}\n\n📷 Фото: {len(photos)} шт.", reply_markup=confirm_menu(lid))
        except Exception as e:
            log.exception("AI error")
            await wait.edit_text(f"❌ Ошибка Gemini: {e}")

    @dp.message(F.text == "📰 Контент-пост")
    async def content_cmd(m: Message):
        if is_admin(m.from_user.id):
            await m.answer("Выберите рубрику для канала:", reply_markup=content_menu())

    @dp.message(F.text == "📌 Пост-меню канала")
    async def pin_menu_cmd(m: Message):
        if not is_admin(m.from_user.id): return
        wait = await m.answer("⏳ Готовлю закреплённую визитку канала...")
        try:
            txt = await generate_channel_content("pinned_menu")
            PENDING_POSTS[m.from_user.id] = txt
            await wait.delete()
            await m.answer(f"👀 <b>Предпросмотр:</b>\n\n{txt}", reply_markup=post_pub_menu(pin=True))
        except Exception as e:
            await wait.edit_text(f"❌ Ошибка: {e}")

    @dp.callback_query(F.data.startswith("gen:"))
    async def gen_content(c: CallbackQuery):
        if not is_admin(c.from_user.id): return
        await c.answer("Пишу пост...")
        wait = await c.message.answer("⏳ Готовлю публикацию...")
        try:
            txt = await generate_channel_content(c.data.split(":")[1])
            PENDING_POSTS[c.from_user.id] = txt
            await wait.delete()
            await c.message.answer(f"👀 <b>Предпросмотр:</b>\n\n{txt}", reply_markup=post_pub_menu(pin=False))
        except Exception as e:
            await wait.edit_text(f"❌ Ошибка: {e}")
@dp.callback_query(F.data.in_({"pub_post", "pin_post"}))
    async def pub_post(c: CallbackQuery):
        txt = PENDING_POSTS.get(c.from_user.id)
        if not txt: return await c.answer("Текст устарел", show_alert=True)
        try:
            sent = await bot.send_message(CHANNEL_ID, txt, parse_mode=ParseMode.HTML)
            if c.data == "pin_post":
                await bot.pin_chat_message(CHANNEL_ID, sent.message_id, disable_notification=True)
            await c.message.answer("✅ Опубликовано в канале!", reply_markup=main_menu())
            await c.answer()
        except Exception:
            await c.answer("Ошибка публикации в канал", show_alert=True)

    @dp.message(F.text == "🔄 Переписать чужое")
    async def rew_start(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id): return
        await state.set_state(RewriteForm.waiting)
        await m.answer("📋 Пришлите текст чужого объявления — я оформлю его в ваш стиль:", reply_markup=ReplyKeyboardRemove())

    @dp.message(RewriteForm.waiting, F.text)
    async def rew_run(m: Message, state: FSMContext):
        wait = await m.answer("⏳ Перерабатываю текст...")
        try:
            txt = await rewrite_external_ad(m.text)
            PENDING_POSTS[m.from_user.id] = txt
            await state.clear()
            await wait.delete()
            await m.answer(f"✨ <b>Готово ({len(txt)} симв.):</b>\n\n{txt}", reply_markup=post_pub_menu(pin=False))
        except Exception as e:
            await state.clear()
            await wait.edit_text(f"❌ Ошибка: {e}", reply_markup=main_menu())

    @dp.message(F.text == "➕ Вручную")
    async def man_start(m: Message, state: FSMContext):
        if not is_admin(m.from_user.id): return
        await state.clear()
        await state.set_state(ListingForm.title)
        await m.answer("Введите заголовок объявления:", reply_markup=ReplyKeyboardRemove())

    @dp.message(ListingForm.title)
    async def man_title(m: Message, state: FSMContext):
        await state.update_data(title=m.text.strip())
        await state.set_state(ListingForm.price)
        await m.answer("Укажите цену и условия по ЖКУ:")

    @dp.message(ListingForm.price)
    async def man_price(m: Message, state: FSMContext):
        await state.update_data(price=m.text.strip())
        await state.set_state(ListingForm.address)
        await m.answer("Укажите адрес и ЖК:")

    @dp.message(ListingForm.address)
    async def man_addr(m: Message, state: FSMContext):
        await state.update_data(address=m.text.strip())
        await state.set_state(ListingForm.details)
        await m.answer("Опишите квартиру и условия:")

    @dp.message(ListingForm.details)
    async def man_det(m: Message, state: FSMContext):
        await state.update_data(details=m.text.strip(), photos=[])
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
        lid = add_listing(data["title"], data["price"], data["address"], data["details"], "|".join(data.get("photos", [])), c.from_user.id, "pending")
        row = get_listing(lid)
        await state.clear()
        await c.message.answer("👀 <b>Предпросмотр</b>\n\n" + listing_caption(row), reply_markup=confirm_menu(lid))
        await c.answer()

    @dp.callback_query(F.data.startswith("pub:"))
    async def pub_lid(c: CallbackQuery):
        lid = int(c.data.split(":")[1])
        row = get_listing(lid)
        if not row: return await c.answer("Не найдено", show_alert=True)
        try:
            await send_listing(bot, row)
            update_status(lid, "published")
            await c.message.answer(f"✅ Объявление №{lid} опубликовано!", reply_markup=main_menu())
            await c.answer()
        except Exception:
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
    async def objs(m: Message):
        rows = list_listings(10)
        txt = "\n".join([f"№{r['id']} · {r['title']} · {r['status']}" for r in rows]) or "Пока пусто."
        await m.answer(f"<b>Последние объекты:</b>\n{txt}", reply_markup=main_menu())

    @dp.message(F.text == "📊 Статистика")
    async def stats(m: Message):
        s = get_stats()
        await m.answer(f"📊 Всего: {s['total']} | Опубл.: {s['published']} | Черновики: {s['draft']} | Заявки: {s['leads']}", reply_markup=main_menu())

    @dp.message(F.text == "👥 Заявка клиента")
    async def lead_info(m: Message):
        await m.answer("Формат заявки:\n<code>/lead Имя | Телефон | Запрос</code>")

    @dp.message(Command("lead"))
    async def lead_add(m: Message):
        parts = [p.strip() for p in (m.text or "").partition(" ")[2].split("|")]
        if len(parts) == 3 and all(parts):
            add_lead(parts[0], parts[1], parts[2])
            await m.answer("✅ Заявка сохранена.", reply_markup=main_menu())

    asyncio.create_task(scheduler(bot))
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
