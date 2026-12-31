import asyncio
import logging
import os
from datetime import datetime
from aiogram import Bot
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from ai_helper import classify_chat_message
from db import is_duplicate_msg, list_watch_chats

log = logging.getLogger("moy-dom-kazan.monitor")

async def start_tg_monitor(bot: Bot, admin_ids: set[int], found_leads: dict, menu_builder):
    api_id = os.getenv("TG_API_ID", "").strip()
    api_hash = os.getenv("TG_API_HASH", "").strip()
    session_str = os.getenv("TG_SESSION", "").strip()

    if not (api_id and api_hash and session_str):
        log.info("TG monitor skipped: TG_API_ID / TG_API_HASH / TG_SESSION not set in ENV.")
        return

    client = TelegramClient(StringSession(session_str), int(api_id), api_hash)

    @client.on(events.NewMessage())
    async def handler(event):
        try:
            if not event.is_group and not event.is_channel:
                return
            text = (event.raw_text or "").strip()
            if len(text) < 25:
                return

            chat = await event.get_chat()
            username = (getattr(chat, "username", "") or "").lower()
            chat_id_str = str(event.chat_id)
            title = getattr(chat, "title", "") or username or chat_id_str

            env_chats = [c.strip().lower().lstrip("@").replace("https://t.me", "") for c in os.getenv("WATCH_CHATS", "").split(",") if c.strip()]
            db_chats = [c.strip().lower().lstrip("@").replace("https://t.me", "") for c in list_watch_chats()]
            watched = set(env_chats + db_chats)

            if watched and (username not in watched) and (chat_id_str not in watched) and (f"-100{abs(event.chat_id)}" not in watched):
                return

            if is_duplicate_msg(text):
                return

            res = await classify_chat_message(text, title)
            if not res:
                return

            sender = await event.get_sender()
            s_user = getattr(sender, "username", None)
            author_link = f"@{s_user}" if s_user else (res.get("contact") or "скрыт (см. в группе)")

            key = f"tg{int(datetime.now().timestamp())}_{event.id}"
            found_leads[key] = {
                "role": res["role"],
                "name": getattr(sender, "first_name", "Автор") or "Автор",
                "contact": author_link,
                "summary": res["summary"],
                "raw": text,
            }

            badge = "🏠 <b>НОВЫЙ СОБСТВЕННИК В ГРУППЕ!</b>" if res["role"] == "owner" else "👤 <b>НОВЫЙ КЛИЕНТ (СНИМУ) В ГРУППЕ!</b>"
            msg_text = (
                f"{badge}\n"
                f"💬 Группа: <b>{title}</b>\n"
                f"📌 {res['summary']}\n"
                f"📞 Автор/контакт: {author_link}\n\n"
                f"<i>{text[:500]}</i>"
            )
            for aid in admin_ids:
                await bot.send_message(aid, msg_text, reply_markup=menu_builder(key, res["role"]))
        except Exception:
            log.exception("TG monitor message error")

    try:
        await client.start()
        log.info("TG group monitor started successfully.")
        await client.run_until_disconnected()
    except Exception:
        log.exception("TG monitor connection failed")
        await asyncio.sleep(10)
