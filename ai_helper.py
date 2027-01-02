import json
import logging
import os
from google import genai
from google.genai import types
from google.genai.errors import APIError

log = logging.getLogger("moy-dom-kazan")
MODEL_ID = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

SYSTEM_STYLE = (
    "Ты — опытный редактор и эксперт по аренде недвижимости в Казани для Telegram-канала «МОЙ ДОМ КАЗАНЬ». "
    "Пиши живо, грамотно, по делу и дружелюбно. "
    "Используй только разрешённые в Telegram HTML-теги: <b> и <i>. Не используй Markdown (** или # для заголовков). "
    "В конце объявлений добавляй релевантные хештеги Казани, например: "
    "#1комн_Казань, #2комн_Казань, #3комн_Казань, #Студия_Казань, "
    "#НовоСавиновский, #Вахитовский, #Советский, #Приволжский, #Московский, #Кировский, #Авиастроительный."
    " Обязательно добавляй в описание объявления блок о преимуществах локации по указанному адресу или ЖК Казани: назови 2–3 конкретных реальных ориентира поблизости (ближайшую станцию метро, крупные ТЦ, парки, скверы, набережную, крупные магистрали или известные заведения) вместо общих фраз вроде 'рядом магазины и остановки', опираясь только на реальную географию Казани без выдумок."
)

class FriendlyAIError(Exception):
    """Понятная ошибка для администратора без сырых логов."""

def _get_client() -> genai.Client:
    raw_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    api_key = raw_key.strip().strip('"').strip("'")
    if not api_key:
        raise FriendlyAIError("Не задан GEMINI_API_KEY в переменных окружения Bothost.")
    return genai.Client(api_key=api_key)

async def _generate(contents, config: types.GenerateContentConfig) -> str:
    try:
        client = _get_client()
        resp = await client.aio.models.generate_content(
            model=MODEL_ID,
            contents=contents,
            config=config,
        )
        return (resp.text or "").strip()
    except FriendlyAIError:
        raise
    except APIError as e:
        log.exception("Gemini APIError")
        msg = str(e)
        if "401" in msg or "API_KEY_INVALID" in msg or "UNAUTHENTICATED" in msg:
            raise FriendlyAIError(
                "Неверный API-ключ Gemini (ошибка 401). Проверьте GEMINI_API_KEY в настройках Bothost "
                "(используйте ключ формата AIza... без пробелов и кавычек)."
            ) from e
        if "400" in msg and "location" in msg.lower():
            raise FriendlyAIError(
                "Сервер Bothost находится в регионе, где Google блокирует прямой доступ к Gemini. "
                "Нужно настроить прокси или сменить локацию сервера."
            ) from e
        if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
            raise FriendlyAIError("Превышен лимит запросов к Gemini API. Подождите 1 минуту и повторите.") from e
        raise FriendlyAIError(f"Ошибка сервиса Gemini (код {e.code}). Попробуйте позже.") from e
    except Exception as e:
        log.exception("Unexpected AI error")
        raise FriendlyAIError("Не удалось связаться с нейросетью. Проверьте подключение и повторите.") from e

def _extract_json(raw: str) -> dict:
    txt = (raw or "").strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end != -1:
        txt = txt[start : end + 1]
    return json.loads(txt)

async def generate_listing_from_media(
    photos_bytes: list[bytes], notes: str, audio_bytes: bytes | None
) -> dict:
    prompt = (
        "Изучи фотографии квартиры, текстовые заметки и голосовое сообщение (если есть). "
        "Составь привлекательное объявление об аренде жилья в Казани для канала «МОЙ ДОМ КАЗАНЬ».\n"
        f"Заметки администратора: {notes or 'не указаны'}\n\n"
        "Верни СТРОГО валидный JSON без лишнего текста со следующими полями:\n"
        '{"title": "Короткий цепляющий заголовок (например: 1-комнатная квартира, 42 м², ЖК Арт Сити)", '
        '"price": "Цена и условия ЖКУ (например: 35 000 ₽/мес + КУ, залог 15 000 ₽)", '
        '"address": "Район Казани, улица, дом, ЖК, ближайшее метро", '
        '"details": "Подробное описание ремонта, мебели, техники, инфраструктуры района и условий проживания (до 650 символов, HTML <b> и <i>, в конце 2-4 хештега Казани)"}'
    )
    parts: list = [prompt]
    for img in photos_bytes:
        parts.append(types.Part.from_bytes(data=img, mime_type="image/jpeg"))
    if audio_bytes:
        parts.append(types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg"))

    raw = await _generate(
        contents=parts,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_STYLE,
            temperature=0.5,
            response_mime_type="application/json",
        ),
    )
    data = _extract_json(raw or "{}")
    return {
        "title": str(data.get("title", "Квартира в аренду в Казани")).strip(),
        "price": str(data.get("price", "Цена по запросу")).strip(),
        "address": str(data.get("address", "г. Казань")).strip(),
        "details": str(data.get("details", "")).strip(),
    }

async def rewrite_external_ad(raw_text: str) -> str:
    prompt = (
        "Перепиши чужое объявление об аренде квартиры в Казани в фирменный стиль канала «МОЙ ДОМ КАЗАНЬ».\n"
        "Убери контакты чужих агентов/источников, структурируй текст с эмодзи (заголовок, адрес/ЖК, цена и условия, описание, хештеги Казани). "
        "В конце добавь строку: 📩 По вопросам аренды и просмотра — пишите администратору.\n"
        "Ограничение: до 950 символов, только HTML <b> и <i>.\n\n"
        f"Исходный текст:\n{raw_text}"
    )
    return await _generate(
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_STYLE,
            temperature=0.65,
        ),
    )

async def generate_channel_content(topic_type: str) -> str:
    prompts = {
        "weather_horoscope": (
            "Напиши утренний или дневной пост для Telegram-канала «МОЙ ДОМ КАЗАНЬ»: "
            "короткий атмосферный прогноз/настрой для жителей Казани + лёгкий добрый жилищный гороскоп по стихиям "
            "(Огонь, Земля, Воздух, Вода — кому сегодня повезёт с переездом, уютом или выгодной квартирой). "
            "700-1000 символов, HTML <b> и <i>."
        ),
        "realty_tip": (
            "Напиши практичный совет для арендаторов или собственников квартир в Казани "
            "(приёмка квартиры, договор, проверка счётчиков или подготовка к сдаче). "
            "Оформи списком с эмодзи. 800-1100 символов, HTML <b> и <i>."
        ),
        "humor": (
            "Напиши лёгкий, пристойный и добрый юмористический пост для канала недвижимости «МОЙ ДОМ КАЗАНЬ» "
            "(про поиск квартиры, переезд или соседей). 400-700 символов, HTML <b> и <i>."
        ),
        "pinned_menu": (
            "Составь красивый закреплённый пост-визитку для Telegram-канала «МОЙ ДОМ КАЗАНЬ»: "
            "о канале, навигация по хештегам (#1комн_Казань, #2комн_Казань, #3комн_Казань, #Студия_Казань, "
            "#НовоСавиновский, #Вахитовский, #Советский, #Приволжский) и призыв написать админу. HTML <b> и <i>."
        ),
    }
    prompt = prompts.get(topic_type, prompts["realty_tip"])
    return await _generate(
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_STYLE,
            temperature=0.75,
        ),
    )

async def classify_chat_message(text: str, chat_title: str = "") -> dict | None:
    if not text or len(text.strip()) < 20:
        return None
    prompt = (
        "Проанализируй сообщение из чата по аренде недвижимости в Казани.\n"
        f"Название чата: {chat_title}\n"
        f"Текст сообщения:\n{text}\n\n"
        "Определи, относится ли сообщение к реальному СОБСТВЕННИКУ, который хочет сдать квартиру/дом/комнату, "
        "или к реальному АРЕНДАТОРУ (клиенту), который хочет снять жильё.\n"
        "ЖЁСТКО ОТСЕИВАЙ: риелторов, агентства, комиссию, субаренду, рекламу, услуги ремонта/переезда, флуд и вопросы не по теме.\n"
        "Верни СТРОГО JSON:\n"
        '{"role": "owner" | "tenant" | "ignore", '
        '"summary": "Краткая суть на 1-2 строки (что сдают/ищут, район Казани, цена/бюджет)", '
        '"contact": "Указанный телефон или @username из текста, если есть, иначе пустая строка"}'
    )
    raw = await _generate(
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json",
        ),
    )
    data = _extract_json(raw or "{}")
    role = data.get("role", "ignore")
    if role not in ("owner", "tenant"):
        return None
    return {
        "role": role,
        "summary": str(data.get("summary", "")).strip(),
        "contact": str(data.get("contact", "")).strip(),
    }

async def extract_leads_from_dump(raw_dump: str) -> list[dict]:
    prompt = (
        "Ниже скопирована переписка из группы по аренде недвижимости (WhatsApp / MAX / Telegram) в Казани.\n"
        "Найди в ней ВСЕ сообщения от реальных СОБСТВЕННИКОВ (хотят сдать жильё) и реальных КЛИЕНТОВ (хотят снять жильё).\n"
        "Игнорируй риелторов, рекламу и пустую болтовню.\n"
        "Верни СТРОГО JSON вида:\n"
        '{"items": [{"role": "owner" или "tenant", "name": "Имя автора или Собственник/Клиент", '
        '"contact": "Телефон или контакт из текста", "summary": "Суть предложения или запроса (район, комнаты, цена)", '
        '"raw": "Исходный текст этого объявления"}]}\n\n'
        f"Переписка:\n{raw_dump[:15000]}"
    )
    raw = await _generate(
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.15,
            response_mime_type="application/json",
        ),
    )
    data = _extract_json(raw or "{}")
    items = data.get("items", [])
    return items if isinstance(items, list) else []

async def understand_admin_command(
    text: str | None = None, audio_bytes: bytes | None = None
) -> dict:
    prompt = (
        "Ты — умный личный ассистент администратора Telegram-канала недвижимости «МОЙ ДОМ КАЗАНЬ».\n"
        "Администратор написал тебе сообщение или наговорил голосовое. Пойми его намерение и верни СТРОГО JSON.\n\n"
        "Возможные действия (поле action):\n"
        '1. "add_lead" — если админ просит записать/сохранить клиента или заявку. '
        'Поля: "name" (имя), "phone" (телефон или контакт), "request" (что ищет/предлагает).\n'
        '2. "make_post" — если админ просит написать пост, объявление или переписать текст для канала. '
        'Поля: "post_text" (готовый оформленный HTML-текст поста для канала с <b>, <i> и хештегами Казани), '
        '"publish_now" (true если явно попросил сразу опубликовать, иначе false), "pin" (true если попросил закрепить).\n'
        '3. "add_chat" — если админ просит добавить Telegram-группу/чат в мониторинг. '
        'Поле: "chat_ref" (@username или ссылка t.me/...).\n'
        '4. "analyze_chat" — если админ скинул/переслал кусок переписки из чата (WhatsApp/MAX/TG) и хочет найти там собственников или клиентов.\n'
        '5. "get_stats" — если админ спрашивает статистику по объектам, заявкам или чатам.\n'
        '6. "reply" — если это обычный вопрос, просьба посоветовать или разговор. '
        'Поле: "reply_text" (полезный, чёткий ответ от лица помощника по недвижимости в Казани, HTML <b> и <i>).\n\n'
        f"Текст сообщения (если есть): {text or '(см. голосовое сообщение)'}"
    )
    parts: list = [prompt]
    if audio_bytes:
        parts.append(types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg"))

    raw = await _generate(
        contents=parts,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_STYLE,
            temperature=0.3,
            response_mime_type="application/json",
        ),
    )
    return _extract_json(raw or '{"action": "reply", "reply_text": "Не совсем понял, повторите пожалуйста."}')

async def match_owner_with_clients(offer_text: str, clients: list[dict]) -> list[dict]:
    if not clients or not offer_text.strip():
        return []

    clients_lines = [
        f"ID {c['id']}: Имя: {c.get('name', 'Без имени')}, "
        f"Тел: {c.get('phone', '—')}, Запрос: {c.get('request', '')}"
        for c in clients
    ]
    clients_block = "\n".join(clients_lines)

    prompt = (
        "Ты помощник риелтора в Казани. Сравни найденное объявление об аренде квартиры "
        "со списком активных заявок клиентов и выбери ТОЛЬКО тех клиентов, которым этот вариант "
        "реально подходит по району, количеству комнат и бюджету (допускается превышение бюджета до 10-15%).\n"
        "Если подходящих клиентов нет, верни пустой список.\n"
        "Верни СТРОГО JSON вида:\n"
        '{"matches": [{"id": 1, "name": "Имя", "phone": "Телефон", "reason": "Кратко почему подходит (до 10 слов)"}]}\n\n'
        f"ОБЪЯВЛЕНИЕ:\n{offer_text[:1500]}\n\n"
        f"ЗАЯВКИ КЛИЕНТОВ:\n{clients_block}"
    )

    try:
        raw = await _generate(
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.1,
                response_mime_type="application/json",
            ),
        )
        data = _extract_json(raw or "{}")
        matches = data.get("matches", [])
        return matches if isinstance(matches, list) else []
    except Exception:
        log.exception("Client matching failed")
        return []
