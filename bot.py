"""
Телеграм-бот для подбора путешествий с помощью ИИ.

Бот по очереди спрашивает:
1. Город вылета
2. Сколько человек едет
3. Гражданство (для учёта визовых ограничений)
4. Дату / время года
5. Длительность поездки
6. Желаемую погоду
7. Бюджет

Потом просит ИИ подобрать 3 направления с примером отеля и добавляет
под каждым ссылки: Google, Booking, Google Flights и Aviasales.

Запуск:  python bot.py
"""

import os
import re
import logging
import urllib.parse

from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)
from anthropic import Anthropic

# ---------------------------------------------------------------------------
# НАСТРОЙКИ — впиши свои значения (в кавычках)
# ---------------------------------------------------------------------------

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "ВСТАВЬ_СЮДА_ТОКЕН_БОТА")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "ВСТАВЬ_СЮДА_API_КЛЮЧ")
ANTHROPIC_BASE_URL = os.environ.get("ANTHROPIC_BASE_URL", "https://clodex.xyz")
MODEL_NAME = os.environ.get("MODEL_NAME", "claude-fable-5")

# Таймаут на обращение к ИИ (в секундах) — чтобы бот не зависал молча,
# если сторонний сервис долго не отвечает
REQUEST_TIMEOUT_SECONDS = 60

# Максимальная длина одного сообщения в Telegram (с запасом от лимита в 4096)
TELEGRAM_MAX_MESSAGE_LENGTH = 4000

if ANTHROPIC_BASE_URL:
    anthropic_client = Anthropic(
        api_key=ANTHROPIC_API_KEY,
        base_url=ANTHROPIC_BASE_URL,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
else:
    anthropic_client = Anthropic(
        api_key=ANTHROPIC_API_KEY,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Состояния диалога
# ---------------------------------------------------------------------------

(
    DEPARTURE_CITY,
    ADULTS,
    ADULTS_OTHER,
    CHILDREN_COUNT,
    CHILDREN_COUNT_OTHER,
    CHILDREN_AGES,
    CITIZENSHIP,
    CITIZENSHIP_OTHER,
    DATE,
    DURATION,
    WEATHER,
    BUDGET,
    ALL_INCLUSIVE,
    MORE_OPTIONS,
    MORE_CHOICE,
    CONTINENT,
    COUNTRY,
    CITY,
) = range(18)

# ---------------------------------------------------------------------------
# Шаги диалога
# ---------------------------------------------------------------------------


BACK = "⬅ Назад"

# Справочник: регион -> страна -> популярные города.
# Здесь страны, куда россиянам обычно можно долететь (прямым рейсом
# или с одной пересадкой). Список примерный: визы и рейсы меняются,
# поэтому перед покупкой билетов всё нужно перепроверять.
DESTINATIONS = {
    "Азия": {
        "Таиланд": ["Бангкок", "Пхукет", "Паттайя", "Самуи"],
        "Вьетнам": ["Нячанг", "Фукуок", "Дананг", "Ханой"],
        "Китай": ["Санья", "Шанхай", "Пекин", "Гуанчжоу"],
        "Индонезия": ["Бали", "Джакарта", "Ломбок"],
        "Шри-Ланка": ["Коломбо", "Галле", "Канди"],
        "Малайзия": ["Куала-Лумпур", "Лангкави", "Пенанг"],
        "Индия": ["Гоа", "Дели", "Мумбаи"],
        "Мальдивы": ["Мале"],
        "Узбекистан": ["Ташкент", "Самарканд", "Бухара"],
    },
    "Ближний Восток": {
        "ОАЭ": ["Дубай", "Абу-Даби", "Шарджа", "Рас-эль-Хайма"],
        "Турция": ["Стамбул", "Анталья", "Бодрум", "Мармарис"],
        "Иордания": ["Амман", "Акаба"],
        "Оман": ["Маскат", "Салала"],
        "Катар": ["Доха"],
    },
    "Европа и Кавказ": {
        "Грузия": ["Тбилиси", "Батуми"],
        "Армения": ["Ереван"],
        "Азербайджан": ["Баку"],
        "Сербия": ["Белград", "Нови-Сад"],
        "Черногория": ["Будва", "Котор", "Тиват"],
        "Албания": ["Тирана", "Саранда", "Дуррес"],
        "Беларусь": ["Минск"],
    },
    "Африка": {
        "Египет": ["Шарм-эль-Шейх", "Хургада", "Каир"],
        "Марокко": ["Марракеш", "Агадир", "Касабланка"],
        "Тунис": ["Хаммамет", "Сусс", "Джерба"],
        "Танзания": ["Занзибар", "Дар-эс-Салам"],
        "Маврикий": ["Гран-Бе", "Порт-Луи"],
        "Сейшелы": ["Маэ", "Праслен"],
    },
    "Америка": {
        "Куба": ["Гавана", "Варадеро"],
        "Доминикана": ["Пунта-Кана", "Санто-Доминго"],
        "Мексика": ["Канкун", "Мехико"],
        "Бразилия": ["Рио-де-Жанейро", "Сальвадор"],
        "Аргентина": ["Буэнос-Айрес"],
    },
}


def make_keyboard(items: list[str], with_back: bool = True) -> ReplyKeyboardMarkup:
    """Кнопки по две в ряд + кнопка «Назад»."""
    rows = [items[i:i + 2] for i in range(0, len(items), 2)]
    if with_back:
        rows.append([BACK])
    return ReplyKeyboardMarkup(rows, one_time_keyboard=True, resize_keyboard=True)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.message.reply_text(
        "Привет! Я помогу подобрать направление для путешествия.\n\n"
        "Для начала: из какого города ты планируешь вылетать?",
        reply_markup=ReplyKeyboardRemove(),
    )
    return DEPARTURE_CITY


async def get_departure_city(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["departure_city"] = update.message.text
    reply_keyboard = [["1", "2"], ["3", "4"], ["Другое"]]
    await update.message.reply_text(
        "Сколько взрослых едет в поездку?",
        reply_markup=ReplyKeyboardMarkup(
            reply_keyboard, one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return ADULTS


async def get_adults(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.message.text == "Другое":
        await update.message.reply_text(
            "Напиши, сколько взрослых едет, цифрой.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return ADULTS_OTHER

    context.user_data["travelers_count"] = f"взрослых: {update.message.text}"
    return await ask_children_count(update)


async def get_adults_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["travelers_count"] = f"взрослых: {update.message.text}"
    return await ask_children_count(update)


async def ask_children_count(update: Update) -> int:
    reply_keyboard = [["Нет", "1"], ["2", "3"], ["Другое"]]
    await update.message.reply_text(
        "Сколько с вами детей?",
        reply_markup=ReplyKeyboardMarkup(
            reply_keyboard, one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return CHILDREN_COUNT


async def get_children_count(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.message.text == "Другое":
        await update.message.reply_text(
            "Напиши, сколько детей едет, цифрой.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return CHILDREN_COUNT_OTHER

    return await handle_children_value(update, context, update.message.text)


async def get_children_count_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await handle_children_value(update, context, update.message.text)


async def handle_children_value(
    update: Update, context: ContextTypes.DEFAULT_TYPE, text: str
) -> int:
    """Если детей нет — идём к гражданству, иначе спрашиваем возраст."""
    if text.strip().lower() in ("нет", "0"):
        context.user_data["children"] = "детей нет"
        return await ask_citizenship(update)

    context.user_data["children_count"] = text
    await update.message.reply_text(
        "Сколько лет детям? Напиши возраст каждого, например «5 и 9».",
        reply_markup=ReplyKeyboardRemove(),
    )
    return CHILDREN_AGES


async def get_children_ages(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    count = context.user_data.get("children_count", "не указано")
    context.user_data["children"] = f"детей: {count}, возраст: {update.message.text}"
    return await ask_citizenship(update)


async def ask_citizenship(update: Update) -> int:
    reply_keyboard = [["Россия", "Беларусь"], ["Казахстан", "Другое"]]
    await update.message.reply_text(
        "Какое у тебя гражданство? Это нужно, чтобы учесть визовые "
        "ограничения и предложить реально доступные направления.",
        reply_markup=ReplyKeyboardMarkup(
            reply_keyboard, one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return CITIZENSHIP


async def get_citizenship(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.message.text == "Другое":
        await update.message.reply_text(
            "Напиши, пожалуйста, своё гражданство текстом.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return CITIZENSHIP_OTHER

    context.user_data["citizenship"] = update.message.text
    await update.message.reply_text(
        "Когда ты планируешь поехать? Можно написать конкретную дату "
        "(например, «15 июня») или время года (например, «зимой»).",
        reply_markup=ReplyKeyboardRemove(),
    )
    return DATE


async def get_citizenship_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["citizenship"] = update.message.text
    await update.message.reply_text(
        "Когда ты планируешь поехать? Можно написать конкретную дату "
        "(например, «15 июня») или время года (например, «зимой»)."
    )
    return DATE


async def get_date(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["date"] = update.message.text
    await update.message.reply_text("На сколько дней планируешь поездку?")
    return DURATION


async def get_duration(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["duration"] = update.message.text
    reply_keyboard = [
        ["Тепло и солнечно", "Прохладно"],
        ["Снег и зима", "Не важно"],
    ]
    await update.message.reply_text(
        "Отлично! Какую погоду ты хочешь застать в поездке?",
        reply_markup=ReplyKeyboardMarkup(
            reply_keyboard, one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return WEATHER


async def get_weather(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["weather"] = update.message.text
    await update.message.reply_text(
        "Понял. А какой у тебя примерный бюджет на поездку, в рублях? "
        "Напиши сумму текстом, например «150000» или «около 200 тысяч».",
        reply_markup=ReplyKeyboardRemove(),
    )
    return BUDGET


async def get_budget(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["budget"] = update.message.text
    reply_keyboard = [["Да, хочу всё включено", "Не важно / не обязательно"]]
    await update.message.reply_text(
        "Хочешь отель по системе «всё включено»?",
        reply_markup=ReplyKeyboardMarkup(
            reply_keyboard, one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return ALL_INCLUSIVE


async def get_all_inclusive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["all_inclusive"] = update.message.text
    return await show_suggestion(update, context)


async def show_suggestion(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    exclude: str = "",
    forced_destination: str = "",
) -> int:
    await update.message.reply_text(
        "Спасибо! Подбираю варианты, это займёт несколько секунд...",
        reply_markup=ReplyKeyboardRemove(),
    )

    data = context.user_data
    departure_city = data.get("departure_city", "не указано")

    suggestion = ask_ai_for_travel_suggestion(
        departure_city=departure_city,
        travelers_count=data.get("travelers_count", "не указано"),
        children=data.get("children", "не указано"),
        citizenship=data.get("citizenship", "не указано"),
        date=data.get("date", "не указано"),
        duration=data.get("duration", "не указано"),
        weather=data.get("weather", "не указано"),
        budget=data.get("budget", "не указано"),
        all_inclusive=data.get("all_inclusive", "не указано"),
        exclude=exclude,
        forced_destination=forced_destination,
    )

    # Запоминаем всё, что уже показали, чтобы не повторяться
    context.user_data["shown"] = context.user_data.get("shown", "") + "\n" + suggestion

    suggestion_with_links = add_search_links(suggestion, departure_city)
    await send_destinations_separately(update, suggestion_with_links)
    return await ask_more_options(update)


async def ask_more_options(update: Update) -> int:
    reply_keyboard = [["Да", "Нет"]]
    await update.message.reply_text(
        "Хочешь посмотреть что-то другое?",
        reply_markup=ReplyKeyboardMarkup(
            reply_keyboard, one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return MORE_OPTIONS


async def get_more_options(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text

    if text == "Да":
        reply_keyboard = [["Другие города"], ["Выбрать страну"]]
        await update.message.reply_text(
            "Что показать?",
            reply_markup=ReplyKeyboardMarkup(
                reply_keyboard, one_time_keyboard=True, resize_keyboard=True
            ),
        )
        return MORE_CHOICE

    await update.message.reply_text(
        "Хорошо! Если захочешь подобрать поездку ещё раз — напиши /start",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


async def get_more_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text

    if text == "Другие города":
        return await show_suggestion(
            update, context, exclude=context.user_data.get("shown", "")
        )

    if text == "Выбрать страну":
        return await ask_continent(update)

    reply_keyboard = [["Другие города"], ["Выбрать страну"]]
    await update.message.reply_text(
        "Выбери один из вариантов на клавиатуре.",
        reply_markup=ReplyKeyboardMarkup(
            reply_keyboard, one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return MORE_CHOICE


async def ask_continent(update: Update) -> int:
    await update.message.reply_text(
        "Выбери регион. Я показываю страны, куда россиянам обычно можно "
        "долететь прямым рейсом или с одной пересадкой.",
        reply_markup=make_keyboard(list(DESTINATIONS.keys())),
    )
    return CONTINENT


async def get_continent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text
    if text == BACK:
        return await ask_more_options(update)
    if text not in DESTINATIONS:
        return await ask_continent(update)

    context.user_data["continent"] = text
    return await ask_country(update, text)


async def ask_country(update: Update, continent: str) -> int:
    await update.message.reply_text(
        f"{continent}: выбери страну.",
        reply_markup=make_keyboard(list(DESTINATIONS[continent].keys())),
    )
    return COUNTRY


async def get_country(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text
    continent = context.user_data.get("continent", "")
    if text == BACK:
        return await ask_continent(update)
    if continent not in DESTINATIONS or text not in DESTINATIONS[continent]:
        return await ask_continent(update)

    context.user_data["country"] = text
    return await ask_city(update, continent, text)


async def ask_city(update: Update, continent: str, country: str) -> int:
    await update.message.reply_text(
        f"{country}: выбери город.",
        reply_markup=make_keyboard(DESTINATIONS[continent][country]),
    )
    return CITY


async def get_city(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text
    continent = context.user_data.get("continent", "")
    country = context.user_data.get("country", "")
    if text == BACK:
        return await ask_country(update, continent)
    if text not in DESTINATIONS.get(continent, {}).get(country, []):
        return await ask_city(update, continent, country)

    return await show_suggestion(
        update, context, forced_destination=f"{text}, {country}"
    )


async def send_destinations_separately(update: Update, text: str) -> None:
    """Делит текст на отдельные направления (по строкам «1. Город...»,
    «2. Город...» и т.д.) и отправляет каждое отдельным сообщением."""
    import re

    # Разбиваем перед каждой строкой вида "1. ", "2. " и т.п. в начале строки
    parts = re.split(r"\n(?=\d+\.\s)", text.strip())

    if len(parts) <= 1:
        # Не нашли нумерацию — отправляем как есть (например, одно
        # направление или ответ без разбивки)
        await send_long_message(update, text)
        return

    for part in parts:
        part = part.strip()
        if part:
            await send_long_message(update, part)


async def send_long_message(update: Update, text: str) -> None:
    """Отправляет текст одним или несколькими сообщениями, если он слишком длинный."""
    if len(text) <= TELEGRAM_MAX_MESSAGE_LENGTH:
        await update.message.reply_text(text, disable_web_page_preview=True)
        return

    # Режем по строкам, чтобы не разрывать ссылку или предложение посередине
    lines = text.split("\n")
    chunk_lines = []
    chunk_length = 0

    for line in lines:
        # +1 за символ переноса строки
        if chunk_length + len(line) + 1 > TELEGRAM_MAX_MESSAGE_LENGTH and chunk_lines:
            await update.message.reply_text(
                "\n".join(chunk_lines), disable_web_page_preview=True
            )
            chunk_lines = []
            chunk_length = 0

        chunk_lines.append(line)
        chunk_length += len(line) + 1

    if chunk_lines:
        await update.message.reply_text(
            "\n".join(chunk_lines), disable_web_page_preview=True
        )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        "Хорошо, отменил. Напиши /start, когда захочешь начать заново.",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# Запрос к ИИ
# ---------------------------------------------------------------------------


def ask_ai_for_travel_suggestion(
    departure_city: str,
    travelers_count: str,
    children: str,
    citizenship: str,
    date: str,
    duration: str,
    weather: str,
    budget: str,
    all_inclusive: str,
    exclude: str = "",
    forced_destination: str = "",
) -> str:
    if exclude:
        exclude_text = (
            "Пользователь уже видел эти варианты, предложи другие города "
            "или страны, не повторяй их: " + exclude + "\n\n"
        )
    else:
        exclude_text = ""

    if forced_destination:
        task_text = (
            f"Пользователь сам выбрал направление: {forced_destination}. "
            "Предложи только его (одно направление, под номером 1) в "
            "формате ниже. Если для его гражданства нужна виза или въезд "
            "затруднён, добавь в конце короткую строку «Важно: ...»."
        )
    else:
        task_text = "Предложи 3 подходящих направления."

    prompt = (
        "Ты — помощник по подбору путешествий. Пользователь указал:\n"
        f"- Город вылета: {departure_city}\n"
        f"- Количество человек: {travelers_count}\n"
        f"- Дети среди путешественников (количество и возраст, если есть): {children}\n"
        f"- Гражданство: {citizenship}\n"
        f"- Дата/сезон поездки: {date}\n"
        f"- Длительность поездки: {duration}\n"
        f"- Желаемая погода: {weather}\n"
        f"- Бюджет (в рублях): {budget}\n"
        f"- Хочет отель «всё включено»: {all_inclusive}\n\n"
        f"{exclude_text}"
        f"{task_text} Обязательно учти визовые "
        "ограничения и реальную доступность направлений для человека с "
        "указанным гражданством — не предлагай страны, въезд в которые "
        "для него закрыт или сильно затруднён. Учитывай количество людей "
        "и возраст детей (если они есть) при оценке бюджета, выборе "
        "отеля и подходящих активностей. Если пользователь хочет «всё "
        "включено» — предлагай отели именно с такой системой питания.\n\n"
        "ЖЁСТКИЕ ПРАВИЛА ОТБОРА, нарушать нельзя: "
        "1) Предлагай ТОЛЬКО страны, куда человек с указанным гражданством "
        "может въехать без визы, с визой по прибытии или по простой "
        "электронной визе. НЕ предлагай страны Шенгенской зоны (в том "
        "числе Исландию, Норвегию, Финляндию), Великобританию, США, Канаду, "
        "Австралию и любые места, где нужна виза через посольство, если "
        "пользователь сам прямо об этом не просил. "
        "2) Предлагай только направления, куда из города вылета есть "
        "прямой рейс или рейс не больше чем с одной пересадкой; варианты "
        "с двумя и более пересадками не предлагай. "
        "3) Если пользователь хочет зиму или снег — выбирай из мест, "
        "доступных ему по пунктам 1 и 2 (например, горнолыжные курорты "
        "России и стран, куда можно въехать без визы). "
        "Если не уверен в условиях въезда или рейсов — не предлагай такое "
        "направление.\n\n"
        "Для каждого направления пиши строго в таком формате, коротко, "
        "по одной строке на каждый пункт, без длинных объяснений:\n"
        "1. Город, Страна\n"
        "   Даты: (конкретные даты вылета и возвращения исходя из "
        "сезона/даты и длительности поездки, и количество ночей — "
        "одной короткой строкой)\n"
        "   Почему подходит: (максимум одно короткое предложение)\n"
        "   Перелёт: (прямой рейс или одна пересадка, одной короткой строкой)\n"
        "   Виза: (без визы / виза по прибытии / электронная виза)\n"
        "   Отель: (название отеля, система питания если «всё включено» "
        "выбрано, и ориентировочная стоимость проживания в рублях — "
        "одной короткой строкой, без слова «пример»)\n\n"
        "Строка с названием должна начинаться с номера и содержать только "
        "«Город, Страна». Пиши по-русски, живо и увлекательно, с лёгкими "
        "яркими деталями о месте, но по-прежнему кратко — не больше 5-6 "
        "строк текста на каждое направление, не считая заголовка."
    )

    try:
        response = anthropic_client.messages.create(
            model=MODEL_NAME,
            max_tokens=900,
            messages=[{"role": "user", "content": prompt}],
        )
        # Модель может сначала вернуть блок "размышлений" — ищем блок с текстом
        for block in response.content:
            if hasattr(block, "text"):
                return block.text
        return "Не получилось разобрать ответ ИИ, попробуй ещё раз."
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка при обращении к ИИ")
        if "timeout" in str(exc).lower() or "timed out" in str(exc).lower():
            return (
                "Извини, сервис с ИИ слишком долго не отвечал, и пришлось "
                "прервать ожидание. Попробуй отправить /start ещё раз — "
                "иногда помогает со второй попытки."
            )
        return (
            "Извини, не получилось получить рекомендации "
            f"(ошибка: {exc}). Попробуй ещё раз чуть позже."
        )


# ---------------------------------------------------------------------------
# Ссылки под каждым направлением
# ---------------------------------------------------------------------------


def add_search_links(text: str, departure_city: str) -> str:
    """В конце блока каждого направления (перед следующим пунктом или
    в самом конце текста) добавляет ссылки на отели и перелёты."""
    title_pattern = re.compile(r"^\s*\d+[\.\)]\s*(.+)")

    lines = text.split("\n")
    result_lines = []
    current_place = None

    def append_links(place: str) -> None:
        place_q = urllib.parse.quote(place)
        result_lines.append(
            f"   Отели (Островок): https://ostrovok.ru/hotel/search/?q={place_q}"
        )
        result_lines.append("   Перелёты (Aviasales): https://www.aviasales.ru")

    for line in lines:
        match = title_pattern.match(line)
        if match:
            if current_place:
                append_links(current_place)
                result_lines.append("")
            current_place = match.group(1).strip(" *")

        result_lines.append(line)

    if current_place:
        append_links(current_place)

    return "\n".join(result_lines)


# ---------------------------------------------------------------------------
# Запуск
# ---------------------------------------------------------------------------


def main() -> None:
    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    text_filter = filters.TEXT & ~filters.COMMAND
    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            DEPARTURE_CITY: [MessageHandler(text_filter, get_departure_city)],
            ADULTS: [MessageHandler(text_filter, get_adults)],
            ADULTS_OTHER: [MessageHandler(text_filter, get_adults_other)],
            CHILDREN_COUNT: [MessageHandler(text_filter, get_children_count)],
            CHILDREN_COUNT_OTHER: [MessageHandler(text_filter, get_children_count_other)],
            CHILDREN_AGES: [MessageHandler(text_filter, get_children_ages)],
            CITIZENSHIP: [MessageHandler(text_filter, get_citizenship)],
            CITIZENSHIP_OTHER: [MessageHandler(text_filter, get_citizenship_other)],
            DATE: [MessageHandler(text_filter, get_date)],
            DURATION: [MessageHandler(text_filter, get_duration)],
            WEATHER: [MessageHandler(text_filter, get_weather)],
            BUDGET: [MessageHandler(text_filter, get_budget)],
            ALL_INCLUSIVE: [MessageHandler(text_filter, get_all_inclusive)],
            MORE_OPTIONS: [MessageHandler(text_filter, get_more_options)],
            MORE_CHOICE: [MessageHandler(text_filter, get_more_choice)],
            CONTINENT: [MessageHandler(text_filter, get_continent)],
            COUNTRY: [MessageHandler(text_filter, get_country)],
            CITY: [MessageHandler(text_filter, get_city)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    application.add_handler(conv_handler)
    logger.info("Бот запущен, жду сообщений...")
    application.run_polling()


if __name__ == "__main__":
    main()
