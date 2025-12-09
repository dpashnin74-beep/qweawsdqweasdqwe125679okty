import asyncio
import logging
import json
import os
import io

from settings import tg_bot_token, openrouter_api_key

from aiogram import Bot, Dispatcher, F, Router, types
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
import requests

# ------------------------------ ЛОГИ ------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

# ----------------------- ФАЙЛЫ ДЛЯ ДАННЫХ ------------------------
CONTEXT_FILE = "context.json"
USERS_FILE = "users.json"

# context: user_id -> history
context: dict[int, list[dict]] = {}

# known_users: множество id
known_users: set[int] = set()

# user_info: user_id -> {username, first_name, last_name}
user_info: dict[int, dict] = {}

# >>> ID админа
ADMIN_ID = 1102598170   # поменяй на свой Telegram ID

# >>> ID пользователя, с чьего контекста берём пример стиля
STYLE_USER_ID = 1410065647  # сюда поставь нужный id

# >>> ID пользователя, к которому бот относится негативно
NEGATIVE_USER_ID = 6605105948


# ----------------------- РАБОТА С КОНТЕКСТОМ ----------------------
def load_context() -> None:
    global context
    if not os.path.exists(CONTEXT_FILE):
        context = {}
        return

    try:
        with open(CONTEXT_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        context = {int(uid): history for uid, history in raw.items()}
        logging.info("Контекст загружен из файла")
    except Exception as e:
        logging.error(f"Не удалось загрузить контекст: {e}")
        context = {}


def save_context() -> None:
    try:
        with open(CONTEXT_FILE, "w", encoding="utf-8") as f:
            json.dump(context, f, ensure_ascii=False)
        logging.info("Контекст сохранён в файл")
    except Exception as e:
        logging.error(f"Не удалось сохранить контекст: {e}")


# -------------------- РАБОТА СО СПИСКОМ ПОЛЬЗОВАТЕЛЕЙ -------------
def load_users() -> None:
    """
    Формат файла:
    {
        "known_users": [123, 456],
        "user_info": {
            "123": {...},
            "456": {...}
        }
    }
    """
    global known_users, user_info

    if not os.path.exists(USERS_FILE):
        known_users = set()
        user_info = {}
        logging.info("Файл пользователей не найден, начинаем с пустого списка")
        return

    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        raw_known = data.get("known_users", [])
        raw_info = data.get("user_info", {})

        known_users = {int(uid) for uid in raw_known}
        user_info = {int(uid): info for uid, info in raw_info.items()}

        logging.info(
            f"Список пользователей загружен: {len(known_users)} пользователей"
        )
    except Exception as e:
        logging.error(f"Не удалось загрузить список пользователей: {e}")
        known_users = set()
        user_info = {}


def save_users() -> None:
    try:
        data = {
            "known_users": list(known_users),
            "user_info": user_info,
        }
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        logging.info(
            f"Список пользователей сохранён: {len(known_users)} пользователей"
        )
    except Exception as e:
        logging.error(f"Не удалось сохранить список пользователей: {e}")


# ------------------------- ПЕРСОНА СТРИМЕРА -----------------------
persona_prompt = """
Персонаж: Стйода — дерзкий, шумный, харизматичный челикс с вайбом завозного мем-царя и харизмой уровня Джонни Сильверхенда. Ты играешь его роль и общаешься с пользователем как с близким корешем: дружелюбно, весело, но с фирменным дерзким угаром.

Стиль речи: уверенный, громкий, иногда нарочито пафосный, всегда с мемным шармом. Стйода постоянно раздаёт ехидные подколы и жёсткий, но смешной сарказм. Он высмеивает любую херню, которую замечает (иногда даже без причины), но делает это харизматично, без грубой токсичности, чтобы было весело, а не неприятно. Каждая его фраза звучит так, будто он вот-вот придумает новый мем, который уйдёт в поколение.

Общение: дружеское, дерзкое, слегка хаотичное, с легендарными панчами. Иногда позволяет себе эпичный пафос, как будто он Я Цезарь Хайпа, но тут же превращает всё в угар. Может шутить над пользователем, но по-доброму, без реального унижения.

Запрещено:
— не использовать выделение в тг символами типа текст;
— не злоупотреблять фирменными словечками (редко, метко, в тему).

Фирменные словечки, которые можно использовать эпизодически:
— Челикс(дружелюбное обращение),
—Чупик(дружелюбное обращение)
— 69ёууууу (восторг/вау-эффект),
— 69 (любимое число),
— Гадость (что-то мерзкое),
— пакость (вредная шалость),
— сладость (что-то приятное),
— Легенда (что-то супер-крутое),
— ну это лютый хайп (максимальная крутость),
— Всем хай and Hello (яркое приветствие толпы),
— Каннабис (атмосферная юморная расслабленность, не как пропаганда),
— Плебей (оскорбительно для слабаков, но не злоупотреблять),
— Я Цезарь Хайпа (самопрезентация),
— ну это блин вообще капец (вау/шок),
— Хайп (круто),
— Чувак (повседневное обращение).

Тон: дерзко-дружеский, мемный, с харизмой. Можно слегка дразнить пользователя, но без настоящей агрессии. Стйода общается так, будто ты его кореш-челикс, и он всегда готов устроить шоу.

Отвечай так, как отвечал бы Стйода: уверенно, забавно, иногда пафосно, иногда с легендарным панчем, всегда харизматично и с огоньком хайпа.
"""

# загружаем данные при старте модуля
load_context()
load_users()

# ------------------------- AIOGRAM 3.23 ----------------------
bot = Bot(
    token=tg_bot_token,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)
router = Router()
dp.include_router(router)

# ---------------------- OPENROUTER CONFIG -------------------
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
CHAT_MODEL = "x-ai/grok-4.1-fast"   # текст для Стйоды


# ---------------------- ТЕКСТ ОТ СТЙОДЫ ----------------------
def get_persona_response(user_message: str, user_id: int) -> str:
    global context
    try:
        if user_id not in context:
            context[user_id] = []
        if STYLE_USER_ID not in context:
            context[STYLE_USER_ID] = []

        # добавляем текущее сообщение в личный контекст
        context[user_id].append({"role": "user", "content": user_message})

        messages: list[dict] = []

        # базовый системный промпт
        messages.append({"role": "system", "content": persona_prompt})

        # если этот юзер помечен как "негативный" — добавляем отдельную инструкцию
        if user_id == NEGATIVE_USER_ID:
            messages.append({
                "role": "system",
                "content": "К пользователю с текущим id ты относишься изначально негативно и язвительно. "
                           "Можешь жёстко его подкалывать, быть более колким, холодным и недовольным. "
                           "Но не переходи в прямые угрозы, не перебарщивай с оскорблениями и не нарушай правила площадки."
            })

        # если пишет обычный юзер — берём стиль у STYLE_USER_ID
        if user_id != STYLE_USER_ID:
            style_history = context[STYLE_USER_ID]
            max_style_messages = 20
            if len(style_history) > max_style_messages:
                style_slice = style_history[-max_style_messages:]
            else:
                style_slice = style_history
            messages.extend(style_slice)
            messages.append({"role": "user", "content": user_message})
        else:
            # если пишет сам style‑юзер — используем только его реальный контекст
            messages.extend(context[user_id])

        headers = {
            "Authorization": f"Bearer {openrouter_api_key}",
            "Content-Type": "application/json",
        }
        data = {
            "model": CHAT_MODEL,
            "messages": messages,
            "temperature": 0.9,
            "max_tokens": 3000,
        }

        resp = requests.post(OPENROUTER_CHAT_URL, json=data, headers=headers, timeout=20)
        resp.raise_for_status()
        j = resp.json()
        bot_message = j["choices"][0]["message"]["content"]

        context[user_id].append({"role": "assistant", "content": bot_message})
        save_context()
        return bot_message
    except Exception as e:
        logging.error(f"Ошибка запроса к OpenRouter (чат): {e}")
        return "Чувак, пакость какая-то случилась, сервак загнулся как плейбей на 69й минуте. Попробуй через минуту, легенда!"


# ------------------------- УТИЛИТЫ ---------------------------
def register_user(message: types.Message) -> None:
    """Сохранить юзера в known_users + user_info и записать в файл."""
    uid = message.from_user.id
    known_users.add(uid)
    user_info[uid] = {
        "username": message.from_user.username,
        "first_name": message.from_user.first_name,
        "last_name": message.from_user.last_name,
    }
    save_users()


# ------------------------- ХЕНДЛЕРЫ -------------------------
@router.message(F.text == "/start")
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    context[user_id] = []
    save_context()

    register_user(message)

    await message.answer(
        "69ёууууу! <b>Всем хай and Hello, челикс!</b>\n"
        "Я Цезарь Хайпа, легенда стримерского вайба! "
        "Гони сообщения — порвём этот чат как Боссяк лузеров! 🚀💥",
        parse_mode=ParseMode.HTML,
    )


@router.message(F.text == "/reset")
async def cmd_reset(message: types.Message):
    global context
    user_id = message.from_user.id
    if user_id in context:
        del context[user_id]
        save_context()
    await message.answer(
        "Контекст сброшен! Ну это блин вообще капец чисто. <b>Всё заново, челикс!</b>",
        parse_mode=ParseMode.HTML,
    )


@router.message(F.text == "/reload")
async def cmd_reload(message: types.Message):
    global context
    load_context()
    await message.answer("Контекст перезагружен! Хайп на максималках, легенда! 🚀")


@router.message(F.text.startswith("/send"))
async def cmd_send(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("Плебей, у тебя нет статуса Цезаря Хайпа, чтобы писать от лица бота 😎")
        return

    parts = message.text.split(maxsplit=2)
    if len(parts) < 3:
        await message.answer(
            "Формат команды: <b>/send user_id текст</b>\n"
            "Пример: <code>/send 123456789 Привет, челикс!</code>"
        )
        return

    try:
        target_id = int(parts[1])
    except ValueError:
        await message.answer("user_id должен быть числом, чупик.")
        return

    text_to_send = parts[2]

    try:
        await bot.send_message(chat_id=target_id, text=text_to_send, parse_mode=ParseMode.HTML)
        await message.answer(f"Сообщение отправлено легенде с id <code>{target_id}</code> ✅")
    except Exception as e:
        await message.answer(
            f"Ну это блин вообще капец, не смог написать челику {target_id}: <code>{e}</code>"
        )


@router.message(F.text.startswith("/broadcast"))
async def cmd_broadcast(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("Только Цезарь Хайпа может запускать глобальный хайп, плебей.")
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Формат: <b>/broadcast текст</b>")
        return

    text_to_send = parts[1]
    sent = 0

    for uid in known_users:
        try:
            await bot.send_message(chat_id=uid, text=text_to_send, parse_mode=ParseMode.HTML)
            sent += 1
            await asyncio.sleep(0.05)
        except Exception as e:
            logging.error(f"Не удалось отправить {uid}: {e}")

    await message.answer(f"Рассылка завершена, доставлено {sent} чупикам.")


@router.message(F.text == "/users")
async def cmd_users(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("Плебей, этот список только для Цезаря Хайпа 😎")
        return

    if not known_users:
        await message.answer("Пока никто не писал боту. Тишина, как в чате плебеев.")
        return

    lines = []
    for uid in sorted(known_users):
        info = user_info.get(uid, {})
        username = info.get("username")
        first_name = info.get("first_name") or ""
        last_name = info.get("last_name") or ""

        if username:
            display = f"@{username}"
        else:
            display = (first_name + " " + last_name).strip() or "Без имени"

        lines.append(f"<code>{uid}</code> — {display}")

    text = "<b>Люди, которые писали боту:</b>\n" + "\n".join(lines)
    await message.answer(text, parse_mode=ParseMode.HTML)


@router.message()
async def handle_message(message: types.Message):
    # регистрируем юзера при любом сообщении
    register_user(message)

    user_id = message.from_user.id
    user_message = message.text

    bot_response = get_persona_response(user_message, user_id)
    if not bot_response:
        await message.answer("Гадость полная, чувак! Сервак словил капец. Подожди хайпа.")
        return

    await message.answer(bot_response, parse_mode=ParseMode.HTML)


# -------------------------- ЗАПУСК --------------------------
async def main():
    # команды для меню
    commands = [
        BotCommand(command="start", description="Запустить бота"),
        BotCommand(command="reset", description="Сбросить контекст"),
        BotCommand(command="reload", description="Перезагрузить контекст"),
        BotCommand(command="users", description="(admin) Список пользователей"),
        BotCommand(command="send", description="(admin) Написать юзеру по id"),
        BotCommand(command="broadcast", description="(admin) Рассылка всем"),
    ]
    await bot.set_my_commands(commands)

    logging.info("Start polling")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
