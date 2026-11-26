"""
Маленький сервер-посредник между сайтом и ИИ.
Задача: держать ключ ИИ в секрете на сервере, принимать анкету с сайта
и возвращать три варианта поездки (тот же запрос, что и в Telegram-боте).

Файлы проекта:
  server.py          - этот файл
  requirements.txt   - список библиотек
  .env               - сюда кладём ключ (не публикуется никуда)
"""

import os
import re
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from anthropic import Anthropic

app = Flask(__name__)
CORS(app)  # разрешаем сайту (другой домен) обращаться к этому серверу

import json
from urllib.parse import quote

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_BASE_URL = os.environ.get("ANTHROPIC_BASE_URL", "https://clodex.xyz")
MODEL_NAME = os.environ.get("MODEL_NAME", "claude-fable-5")

client = Anthropic(api_key=ANTHROPIC_API_KEY, base_url=ANTHROPIC_BASE_URL, max_retries=0)


def build_prompt(data, exclude=None, forced_destination=None):
    """Собирает текст запроса к ИИ на основе анкеты с сайта."""
    parts = []
    parts.append(f"Город вылета: {data.get('city', '')}")
    parts.append(f"Взрослых: {data.get('adults', '')}")
    children = str(data.get("children", "0"))
    if children in ("", "Нет"):
        children = "0"
    parts.append(f"Детей: {children}")
    if children != "0":
        parts.append(f"Возраст детей: {data.get('children_ages', '')}")
    parts.append(f"Гражданство: {data.get('citizenship', '')}")
    parts.append(f"Даты: {data.get('dates', '')}")
    parts.append(f"Ночей: {data.get('nights', '')}")
    parts.append(f"Желаемая температура воздуха днём в месте отдыха в эти даты: {data.get('weather', '')}")
    parts.append(f"Бюджет, руб: {data.get('budget', '')}")
    parts.append(f"Всё включено: {data.get('all_inclusive', '')}")

    exclude_text = ""
    if exclude:
        exclude_text = "Не предлагай снова: " + ", ".join(exclude) + ". "

    if forced_destination:
        task_text = (
            f"Дай только один вариант — город {forced_destination}. "
            "Если для этого гражданства туда сложно или нужна виза, "
            "напиши это в поле important."
        )
    else:
        task_text = "Предложи 3 варианта направления для поездки."

    system = (
        "Ты туристический помощник. Пиши на русском, живо и коротко. "
        "Учитывай гражданство при выборе стран. ЖЁСТКИЕ ПРАВИЛА: "
        "1) Предлагай ТОЛЬКО страны, куда человек с этим гражданством может "
        "въехать без визы, с визой по прибытии или по простой электронной "
        "визе. НЕ предлагай страны Шенгенской зоны (в том числе Исландию, "
        "Норвегию, Финляндию), Великобританию, США, Канаду, Австралию и любые "
        "места, где нужна виза через посольство. "
        "2) Только направления, куда из города вылета есть прямой рейс или "
        "рейс не больше чем с одной пересадкой. "
        "3) Для зимы и снега выбирай из мест, подходящих по пунктам 1 и 2 "
        "(например, горнолыжные курорты России и стран без визы). "
        "Если не уверен в условиях въезда или рейсов, не предлагай такое место. "
        "Ответь СТРОГО одним JSON-объектом, без пояснений до и после, "
        "без markdown и без символов ** и ---. Формат: "
        '{"destinations":[{"title":"Город, Страна","city":"Город",'
        '"iata":"трёхбуквенный IATA-код города прилёта, большими латинскими буквами",'
        '"wiki":"название статьи русской Википедии про этот город или курорт",'
        '"dates":"даты поездки","nights":число,'
        '"total_price":"примерная стоимость поездки на всех в рублях",'
        '"why":"2-3 коротких предложения, почему это подходит",'
        '"highlights":["3-4 коротких пункта, что посмотреть или сделать"],'
        '"hotels":[{"name":"реальное название отеля","stars":число,'
        '"price":"цена за ночь в рублях","note":"одно короткое предложение"}],'
        '"visa":"без визы, по прибытии или электронная",'
        '"flight":"прямой или одна пересадка",'
        '"important":"виза или другие важные условия, иначе пустая строка"}]}. '
        "В hotels дай 2 реальных отеля. Не добавляй ссылки. "
        + exclude_text + task_text
    )

    return system, "\n".join(parts)


def add_links(block, city_country):
    """Добавляет ссылки на Островок и Aviasales в конец блока направления."""
    query = city_country.split(",")[0].strip()
    ostrovok = f"https://ostrovok.ru/hotel/search/?q={query}"
    aviasales = "https://www.aviasales.ru"
    return block.rstrip() + f"\n\n🏨 Отель: {ostrovok}\n✈️ Билеты: {aviasales}"


def split_destinations(text):
    """Разбивает ответ ИИ на отдельные направления по нумерации '1.', '2.'..."""
    parts = re.split(r"\n(?=\d+\.\s)", text.strip())
    return [p.strip() for p in parts if p.strip()]


def parse_ai_json(text):
    """Достаёт JSON из ответа ИИ (убирает ``` и лишний текст). Возвращает список или None."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    a, b = t.find("{"), t.rfind("}")
    if a == -1 or b == -1:
        return None
    try:
        data = json.loads(t[a:b + 1])
    except Exception:
        return None
    dests = data.get("destinations")
    return dests if isinstance(dests, list) and dests else None


def clean_md(text):
    """Убирает markdown-символы из обычного текста."""
    text = re.sub(r"^\s*[-*_]{3,}\s*$", "", text, flags=re.M)
    text = re.sub(r"[*#`]+", "", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def enrich(d):
    """Добавляет ссылки к одному направлению."""
    city = str(d.get("city") or str(d.get("title", "")).split(",")[0]).strip()
    d["city"] = city
    d["links"] = {
        "hotels": f"https://ostrovok.ru/hotel/search/?q={quote(city)}",
        "flights": "https://www.aviasales.ru",
    }
    hotels = d.get("hotels") if isinstance(d.get("hotels"), list) else []
    for h in hotels:
        if isinstance(h, dict):
            h["link"] = f"https://ostrovok.ru/hotel/search/?q={quote(str(h.get('name', '')) + ' ' + city)}"
    d["hotels"] = [h for h in hotels if isinstance(h, dict)]
    return d


@app.route("/suggest", methods=["POST"])
def suggest():
    data = request.get_json(force=True) or {}
    exclude = data.get("exclude", [])
    forced_destination = data.get("forced_destination")

    system, user_text = build_prompt(data, exclude=exclude, forced_destination=forced_destination)

    try:
        response = client.messages.create(
            model=MODEL_NAME,
            max_tokens=2400,
            system=system,
            messages=[{"role": "user", "content": user_text}],
            timeout=50,
        )
        ai_text = response.content[0].text
    except Exception as e:
        return jsonify({"error": f"Не получилось получить ответ от ИИ: {e}"}), 502

    parsed = parse_ai_json(ai_text)
    if parsed:
        results = [enrich(d) for d in parsed if isinstance(d, dict)]
        # страховка: убираем варианты, где ИИ сам пишет про шенген или визу через посольство
        bad = ("шенген", "посольств")
        ok = [d for d in results if not any(w in (str(d.get("visa", "")) + " " + str(d.get("important", ""))).lower() for w in bad)]
        if ok:
            results = ok
        return jsonify({"destinations": results})

    # запасной вариант: ИИ ответил не JSON-ом — показываем чистый текст
    blocks = split_destinations(clean_md(ai_text))
    results = []
    for block in blocks:
        first_line = block.split("\n")[0]
        title = re.sub(r"^\d+\.\s*", "", first_line).strip()
        results.append({"title": title, "text": add_links(block, title)})

    return jsonify({"destinations": results})


@app.route("/", methods=["GET"])
def index():
    return send_from_directory(os.path.dirname(os.path.abspath(__file__)), "index.html")


@app.route("/health", methods=["GET"])
def health():
    return "OK, сервер работает"


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
