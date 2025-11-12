import os
import json
import asyncio
import logging
from datetime import datetime
import time

import gspread
from google.oauth2.service_account import Credentials
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import FSInputFile, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from dotenv import load_dotenv

# === Настройка логирования ===
logging.basicConfig(filename='bot.log', level=logging.INFO)

# === Загрузка настроек ===
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
SHEET_NAME = os.getenv("SHEET_NAME", "ExpertTour")

# === Подключение к Google Sheets ===
SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
creds = Credentials.from_service_account_file("credentials.json", scopes=SCOPES)
client = gspread.authorize(creds)
sheet = client.open(SHEET_NAME).sheet1
# === Кэш пользователей ===
USERS_CACHE = {}
USERS_LAST_UPDATE = 0
CACHE_TTL = 120  # сек — обновляем кэш максимум раз в 2 минуты

# === Инициализация бота ===
storage = MemoryStorage()
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=storage)

# === Состояния ===
class Register(StatesGroup):
    name = State()

class AwaitTask(StatesGroup):
    waiting_for_task = State()

# === Справка/правила ===
HELP_TEXT = (
    "🤘 Как проходит тур:\n"
    "1) На площадке есть 5 городов и 5 закулисных мемов. У каждой точки висит табличка с 4-значным кодом.\n"
    "2) Нашёл табличку — введи код прямо сюда в чат. Бот откроет задание или засчитает найденный мем.\n"
    "3) На задания отвечай сообщением сюда: текстом, фото, видео, видеосообщением — как удобнее.\n"
    "4) После ответа возвращайся к карте (кнопки ниже) и иди в следующий город.\n\n"
    "🎯 Твоя цель: пройти все 5 городов и отыскать все 5 мемов. Только тогда публика поднимется на ноги, "
    "а на стойке регистрации тебя ждёт мерч от команды Школы цифровых ролей.\n\n"
    "🔍 Где искать коды: у точек в городах квеста, на навигации и рядом с реквизитом — смотри таблички с 4 цифрами.\n"
    "❗ Введённый сюда 4-значный код — это билет в город или найденный мем. Не путай его с ответом на задание 🙂\n"
)

# === Коды станций ===
STATION_CODES = {
    "1427": {"type": "city", "id": "city_1", "name": "🎤 Город Идей"},
    "3693": {"type": "city", "id": "city_2", "name": "💡 Город Вдохновения"},
    "2851": {"type": "city", "id": "city_3", "name": "🤝 Город Коллабораций"},
    "7214": {"type": "city", "id": "city_4", "name": "🧭 Город Открытий"},
    "4539": {"type": "city", "id": "city_5", "name": "⚡ Город Ошибок"},
    "8762": {"type": "meme", "id": "meme_1", "name": "🎸 Первый собес — рок-н-ролл"},
    "4194": {"type": "meme", "id": "meme_2", "name": "🎹 Код и ритм — программист-музыкант"},
    "5835": {"type": "meme", "id": "meme_3", "name": "🌴 Отпуск разработчика"},
    "2467": {"type": "meme", "id": "meme_4", "name": "🤘 Любовь к пересдачам"},
    "9928": {"type": "meme", "id": "meme_5", "name": "🎤 Групповой проект (соло-версия)"},
}

# === Вспомогательные функции ===
def find_user(user_id):
    """
    Оптимизированный поиск пользователя.
    Сначала ищет в кэше, если нет или кэш устарел — подгружает из Google Sheets.
    """
    global USERS_CACHE, USERS_LAST_UPDATE

    # Проверяем, не устарел ли кэш
    if user_id in USERS_CACHE and (time.time() - USERS_LAST_UPDATE < CACHE_TTL):
        return USERS_CACHE[user_id]

    # Если кэш старый или пользователя нет — обновляем данные из Sheets
    records = sheet.get_all_records()
    USERS_CACHE = {str(row["user_id"]): row for row in records}
    USERS_LAST_UPDATE = time.time()

    return USERS_CACHE.get(str(user_id))


def update_user(user_id, data: dict):
    """
    Обновление данных пользователя: в Google Sheets и в кэше.
    """
    global USERS_CACHE
    user_id_str = str(user_id)

    # Загружаем таблицу (для синхронизации)
    records = sheet.get_all_records()
    for i, row in enumerate(records, start=2):
        if str(row["user_id"]) == user_id_str:
            # Обновляем существующую строку
            for key, value in data.items():
                if key in row:
                    col_index = list(row.keys()).index(key) + 1
                    sheet.update_cell(i, col_index, str(value))
                    USERS_CACHE.setdefault(user_id_str, row)[key] = value
            # Обновляем timestamp
            sheet.update_cell(i, len(row.keys()), datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            USERS_CACHE[user_id_str]["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return True

    # Если пользователя нет — создаём новую строку
    new_row = {
        "user_id": user_id,
        "full_name": data.get("full_name", ""),
        "cities": json.dumps([]),
        "memes": "0",
        "memes_list": json.dumps([]),
        "start_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "finish_time": "",
        "is_finished": "FALSE",
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    sheet.append_row(list(new_row.values()))
    USERS_CACHE[user_id_str] = new_row
    return True


def parse_json_field(value):
    try:
        return json.loads(value) if value else []
    except:
        return []

def get_menu_keyboard(cities_passed=None):
    cities_passed = cities_passed or []
    def done(city): return " ✅" if city in cities_passed else ""
    keyboard = [
        [KeyboardButton(text=f"Город Идей{done('city_1')}"), KeyboardButton(text=f"Город Вдохновения{done('city_2')}")],
        [KeyboardButton(text=f"Город Коллабораций{done('city_3')}"), KeyboardButton(text=f"Город Открытий{done('city_4')}")],
        [KeyboardButton(text=f"Город Ошибок{done('city_5')}")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)

# === Основная логика ===
async def process_city(message: types.Message, city_name: str, code_info, state: FSMContext):
    user = find_user(message.from_user.id)
    if not user:
        await message.answer("Сначала зарегистрируйся командой /register 😉")
        return

    await state.update_data(current_city=city_name)
    await state.set_state(AwaitTask.waiting_for_task)

    tasks = {
        "city_1": "🎤 Город Идей\nПридумай, что можно улучшить в сообществе экспертов. Пришли сюда текст, фото или видео. После отправки дождись ответа бота — он подскажет, когда можно двигаться дальше.",
        "city_2": "💡 Город Вдохновения\nЗапиши короткий совет для будущих экспертов — текст/видеосообщение/видео.После отправки дождись ответа бота — он подскажет, когда можно двигаться дальше.",
        "city_3": "🤝 Город Коллабораций\nНазови человека или команду, с кем хотел(а) бы сделать совместный проект.После отправки дождись ответа бота — он подскажет, когда можно двигаться дальше.",
        "city_4": "🧭 Город Открытий\nЗаверши фразу: «За время мероприятия я понял(а), что…». После отправки дождись ответа бота — он подскажет, когда можно двигаться дальше.",
        "city_5": "⚡ Город Ошибок\nРасскажи о своём факапе, который хотел(а) бы забыть. Здесь принимаем ТОЛЬКО текстовый ответ."
    }

    await message.answer(
        f"🎫 Билет подтверждён: {code_info['name']}\n\n"
        f"{tasks.get(city_name, '')}\n\n"
        "✍️ Важно: пришли ответ сообщением сюда. Не вводи сейчас другие коды — сохранится только ответ.\n"
        "Когда отправишь — вернёмся на карту и поедем дальше. Для правил — /help.",
        parse_mode="HTML"
    )


@dp.message(Command("help"))
async def show_help(message: types.Message):
    await message.answer(HELP_TEXT, parse_mode="HTML", reply_markup=get_menu_keyboard())

@dp.message(AwaitTask.waiting_for_task)
async def receive_task(message: types.Message, state: FSMContext):
    data = await state.get_data()
    city_name = data.get("current_city")

    if not city_name:
        await message.answer("Ошибка: задание не найдено.")
        await state.clear()
        return

    # Игнорируем неответы (коды и служебные названия)
    if message.text and (message.text.strip().isdigit() or "город" in message.text.lower()):
        await message.answer(
            "⚡ Похоже, это код или название города, а не ответ.\n"
            "Сначала пришли сюда текст/фото/видео/видеосообщение с выполнением задания. "
            "Коды можно вводить позже, когда вернёмся на карту.",
            parse_mode="HTML"
        )
    if city_name == "city_5":
        # Разрешаем только обычный текст (без фото/видео/голоса/видеосообщения)
        if not message.text or message.photo or message.video or message.voice or message.video_note or message.sticker or message.document or message.animation:
            await message.answer(
                "В Городе Ошибок принимаем только текст.\n"
                "Напиши коротко о своём факапе и чему он тебя научил.",
                parse_mode="HTML"
            )
            return
    user = find_user(message.from_user.id)
    cities = parse_json_field(user["cities"])

    # --- сохраняем ответ ---
    answer_type = "text"
    answer_value = message.text or ""
    if message.photo:
        answer_type = "photo"
        answer_value = message.photo[-1].file_id
    elif message.video:
        answer_type = "video"
        answer_value = message.video.file_id
    elif message.voice:
        answer_type = "voice"
        answer_value = message.voice.file_id
    elif message.video_note:
        answer_type = "video_note"  
        answer_value = message.video_note.file_id
       

    # сохраняем только реальный ответ
    if answer_value:
        try:
            answers_sheet = client.open(SHEET_NAME).worksheet("answers")
        except:
            answers_sheet = client.open(SHEET_NAME).add_worksheet(title="answers", rows="1000", cols="6")

        answers_sheet.append_row([
            str(message.from_user.id),
            user.get("full_name", ""),
            city_name,
            answer_type,
            answer_value,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ])

    # --- обновляем города ---
    if city_name not in cities:
        cities.append(city_name)
        update_user(message.from_user.id, {"cities": json.dumps(cities)})

    # --- Завершаем выполнение задания ---
    await state.clear()  # Сбрасываем состояние сразу

    await message.answer(
        "🔥 Толпа ликует! Концерт прошёл идеально.\n"
        "Иди к следующей точке: выбирай город на карте или вводи 4-значный код с таблички.\n"
        "Не забудь: нужно пройти все 5 городов и найти все 5 мемов для приза 🎁",
        parse_mode="HTML",
        reply_markup=get_menu_keyboard(cities)
    )

    await check_progress(message.from_user.id, message)
    
# === Обработка мемов ===
async def process_meme(message: types.Message, meme_name: str, code_info):
    user = find_user(message.from_user.id)
    if not user:
        await message.answer("Сначала зарегистрируйся командой /register 😉")
        return

    memes = parse_json_field(user.get("memes_list", "[]"))
    if meme_name not in memes:
        memes.append(meme_name)
        update_user(message.from_user.id, {"memes": len(memes), "memes_list": json.dumps(memes)})

    await message.answer(
        f"😂 Мем добавлен: {code_info['name']} — {len(memes)}/5.\n"
        "Продолжай охоту по площадке: смотри на таблички с 4-значными кодами у закулисных зон и реквизита.\n"
        "Собери все 5, а также пройди все 5 городов — и забирай мерч от команды Школы цифровых ролей 🎁",
        parse_mode="HTML"
    )

# === Проверка завершения тура ===
async def check_progress(user_id, message):
    user = find_user(user_id)
    cities = parse_json_field(user["cities"])
    memes = int(user.get("memes", 0))

    if len(cities) == 5 and memes == 5:
        update_user(user_id, {"is_finished": "TRUE", "finish_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        await message.answer(
            "🎉 Тур завершён! Публика аплодирует стоя 👏👏👏\n"
            "🎁 Иди к стойке регистрации и забери мерч от команды Школы цифровых ролей."
        )
    elif len(cities) == 5 and memes < 5:
        await message.answer(
            f"✨ Все города пройдены, но собрано только {memes}/5 мемов.\n"
            "Продолжай искать таблички с 4-значными кодами — осталось совсем чуть-чуть!",
            parse_mode="HTML"
        )

# === Команды ===
@dp.message(CommandStart())
async def start(message: types.Message, state: FSMContext):
    user = find_user(message.from_user.id)
    if user:
        cities = parse_json_field(user["cities"])
        await message.answer(
            f"🎤 С возвращением, {user['full_name']}!\n"
            "Сцена прогревается, публика требует продолжения тура.\n\n"
            "Если забыл правила — жми /help.\n"
            "Готов двигаться дальше — выбирай город на карте или вводи 4-значный код с таблички.",
            reply_markup=get_menu_keyboard(cities),
            parse_mode="HTML"
        )
    else:
        await message.answer(
            "🌟 Добро пожаловать на Гастроли знаний!\n"
            "Ты — восходящая звезда, впереди 5 городов и 5 закулисных мемов.\n\n"
            "✍️ Для контракта напиши свою фамилию и имя одной строкой.",
            parse_mode="HTML"
        )
        await state.set_state(Register.name)

@dp.message(Register.name)
async def register_name(message: types.Message, state: FSMContext):
    full_name = message.text.strip()
    update_user(message.from_user.id, {"full_name": full_name})

    await message.answer(
        f"🎉 Контракт подписан, {full_name}!\n"
        "Вот как проходит тур:\n"
        "• Рядом с каждым городом расположена табличка с 4-значным кодом — вводи его сюда, чтобы начать концерт и открыть задание.\n"
        "• Отвечай сообщением сюда: текст/фото/видео/видеосообщение.\n"
        "• По площадке спрятаны мемы — тоже с кодами. Вводи код — соберём коллекцию.\n\n"
        "🎯 Пройди все 5 городов и найди все 5 мемов — и забери приз: мерч от команды Школы цифровых ролей.\n"
        "Для справки — команда /help.\n\n"
        "Вот твоя карта тура — гастроли знаний 2025:",
        reply_markup=get_menu_keyboard(),
        parse_mode="HTML"
    )
    

    map_path = "tour_map.jpg"
    if os.path.exists(map_path):
        photo = FSInputFile(path=map_path)
        await message.answer_photo(
            photo=photo,
            caption=(
                "🗺️ Карта квеста: 5 городов\n"
                "- Город Идей\n"
                "- Город Вдохновения\n"
                "- Город Коллабораций\n"
                "- Город Открытий\n"
                "- Город Ошибок\n\n"
                "🔍 Ищи рядом с точками квеста таблички с 4 цифрами. "
                "Вводи код сюда — и сцена загорается светом рампы!"
            ),
            parse_mode="HTML"
        )
    await state.clear()


# === Обработка кодов ===
@dp.message(F.text.regexp(r'^\d{4}$'))
async def handle_code(message: types.Message, state: FSMContext):
    code = message.text.strip()
    code_info = STATION_CODES.get(code)

    if not code_info:
            await message.answer(
                "❌ Неверный код билета.\n"
                "Проверь табличку у точки квеста: ищи 4-значные номера на сценах-городах и у закулисных мемов, "
                "затем вводи код сюда.",
                parse_mode="HTML"
            )
            return

    if code_info["type"] == "city":
        await process_city(message, code_info["id"], code_info, state)
    else:
        await process_meme(message, code_info["id"], code_info)

# === Фолбэк ===
@dp.message()
async def fallback(message: types.Message):
    await message.answer(
        "🎸 Я здесь, чтобы вести тур!\n"
        "• Вводи 4-значные коды с табличек у точек — откроются задания и мемы.\n"
        "• На задания отвечай сообщением сюда: текст/фото/видео/голос.\n"
        "• Пройди все 5 городов и найди все 5 мемов — получишь мерч 🎁\n\n"
        "Команда помощи — /help",
        parse_mode="HTML",
        reply_markup=get_menu_keyboard()
    )
# === Запуск ===
async def main():
    logging.info("🎸 Бот гастролей запущен!")
    print("🎸 Бот гастролей запущен!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
