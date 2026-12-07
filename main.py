import html
import json
import os
import random
import re
import time
from urllib.parse import quote_plus

import requests
import telebot
from telebot import types

TOKEN = os.environ.get("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Не найден BOT_TOKEN в переменных окружения!")

KP_API_KEY = os.environ.get("KP_API_KEY", "").strip()

bot = telebot.TeleBot(TOKEN, parse_mode="HTML")

DATA_DIR = os.environ.get("DATA_DIR", ".")
os.makedirs(DATA_DIR, exist_ok=True)
STORAGE_FILE = os.path.join(DATA_DIR, "user_data.json")

CACHE = {}
CACHE_TTL = 6 * 3600
USER_STATE = {}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}
SHIKI_HEADERS = {"User-Agent": "EveningRouletteBot/3.0"}
KP_BASE = "https://kinopoiskapiunofficial.tech"
SHIKI_BASE = "https://shikimori.one"


# ---------- Хранилище и кэш ----------

def load_storage():
    if os.path.exists(STORAGE_FILE):
        try:
            with open(STORAGE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_storage():
    try:
        with open(STORAGE_FILE, "w", encoding="utf-8") as f:
            json.dump(STORAGE, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


STORAGE = load_storage()


def get_db(uid):
    k = str(uid)
    if k not in STORAGE:
        STORAGE[k] = {"seen": [], "favs": []}
    return STORAGE[k]


def get_shown(uid, cat):
    st = USER_STATE.setdefault(uid, {})
    return st.setdefault("shown", {}).setdefault(cat, set())


def cache_get(key):
    item = CACHE.get(key)
    if item and (time.time() - item["ts"] < CACHE_TTL):
        return item["val"]
    return None


def cache_set(key, val):
    CACHE[key] = {"ts": time.time(), "val": val}


# ---------- Текст и перевод ----------

def esc(text):
    return html.escape(str(text or ""))


def clean_html(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def clean_bbcode(text):
    if not text:
        return ""
    text = re.sub(r"\[spoiler[^\]]*\].*?\[/spoiler\]", "", text, flags=re.S | re.I)
    text = re.sub(r"\[/?[a-z_]+(?:=[^\]]*)?\]", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def trim(text, limit=420):
    text = clean_html(text)
    if len(text) <= limit:
        return text
    return text[: limit - 3].rsplit(" ", 1)[0] + "..."


def is_mostly_russian(text):
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True
    cyr = sum(1 for c in letters if "а" <= c.lower() <= "я" or c.lower() == "ё")
    return (cyr / len(letters)) >= 0.35


def translate_ru(text):
    text = trim(text, 550)
    if not text or is_mostly_russian(text):
        return text
    try:
        r = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "en", "tl": "ru", "dt": "t", "q": text},
            timeout=5,
        )
        if r.status_code == 200:
            return "".join(p[0] for p in r.json()[0] if p and p[0])
    except Exception:
        pass
    return text


# ---------- Настройки фильтров ----------

LABELS = {
    "g_price": {"any": "Любая цена", "free": "🆓 Бесплатные", "paid": "💰 Платные"},
    "g_mode": {"any": "Любой режим", "solo": "👤 Одиночная", "coop": "👥 Кооп / Онлайн"},
    "g_sort": {"pop": "🔥 Актуальные", "new": "🆕 Новинки", "rev": "⭐ Лучшие отзывы"},
    "era": {"any": "Любые годы", "new": "🆕 2022+", "mid": "2015–2021", "old": "2000–2014", "classic": "Классика (<2000)"},
    "kp_sort": {"hits": "🔥 Хиты (7.5+)", "top": "⭐ Топ рейтинг (8.0+)", "new": "🆕 Новинки (6.8+)", "gems": "🔍 Жемчужины (7.0+)"},
    "kp_country": {"any": "🌍 Любая страна", "ru": "🇷🇺 Россия", "us": "🇺🇸 США", "kr": "🇰🇷 Юж. Корея", "gb": "🇬🇧 Британия", "jp": "🇯🇵 Япония", "fr": "🇫🇷 Франция"},
    "s_type": {"TV_SERIES": "📺 Сериалы", "MINI_SERIES": "🎞 Мини-сериалы"},
    "a_kind": {"any": "Любой формат", "tv": "📺 TV-сериал", "movie": "🎬 Полнометражка", "ova": "🎞 OVA / ONA"},
    "a_status": {"any": "Любой статус", "released": "✅ Вышедшее", "ongoing": "🔥 Онгоинг"},
    "a_sort": {"pop": "🔥 Популярное (7.5+)", "top": "⭐ Топ рейтинг (8.0+)", "new": "🆕 Свежее (7.0+)"},
}

CYCLES = {
    "g_price": ["any", "paid", "free"],
    "g_mode": ["any", "solo", "coop"],
    "g_sort": ["pop", "new", "rev"],
    "era": ["any", "new", "mid", "old", "classic"],
    "kp_sort": ["hits", "top", "new", "gems"],
    "kp_country": ["any", "ru", "us", "kr", "gb", "jp", "fr"],
    "s_type": ["TV_SERIES", "MINI_SERIES"],
    "a_kind": ["any", "tv", "movie", "ova"],
    "a_status": ["any", "released", "ongoing"],
    "a_sort": ["pop", "top", "new"],
}

ERA_RANGES = {
    "any": (1970, 2027),
    "new": (2022, 2027),
    "mid": (2015, 2021),
    "old": (2000, 2014),
    "classic": (1950, 1999),
}


def default_filters(cat):
    if cat == "game":
        return {"tags": ["615955"], "g_price": "any", "g_mode": "any", "g_sort": "pop"}
    if cat == "movie":
        return {"genre": None, "kp_country": "any", "era": "any", "kp_sort": "hits"}
    if cat == "series":
        return {"genre": None, "kp_country": "any", "era": "any", "kp_sort": "hits", "s_type": "TV_SERIES"}
    return {"tags": [], "a_kind": "any", "a_status": "any", "era": "any", "a_sort": "pop"}


# =====================================================================
# 1. ИГРЫ — Живой поиск Steam + цены РФ/КЗ + GameStatus / Denuvo
# =====================================================================

CURATED_STEAM_TAGS = [
    ("615955", "📈 Инкременталка (Idler)"),
    ("379975", "🖱 Кликер"),
    ("255534", "⚙️ Автоматизация"),
    ("35079", "🧰 Симулятор работы"),
    ("91114", "🏪 Владелец магазина"),
    ("12472", "📊 Менеджмент / Тайкун"),
    ("7332", "🏗 Строительство базы"),
    ("220585", "🏘 Симулятор колонии"),
    ("1716", "🎲 Рогалик"),
    ("42804", "⚔️ Экшен-рогалик"),
    ("1662", "🏕 Выживание"),
    ("1702", "🔨 Крафтинг"),
    ("599", "🎛 Симулятор"),
    ("9", "🧠 Стратегия"),
    ("3810", "🧱 Песочница"),
    ("122", "🗺 RPG"),
    ("19", "⚡ Экшен"),
    ("1774", "🔫 Шутер"),
    ("1667", "👻 Хоррор"),
    ("1664", "🧩 Головоломка"),
    ("1742", "📖 Глубокий сюжет"),
    ("97376", "☕ Уютная (Cozy)"),
    ("492", "💎 Инди"),
    ("1695", "🌍 Открытый мир"),
]


def get_steam_all_tags():
    ck = "steam_all_tags_ru"
    cached = cache_get(ck)
    if cached is not None:
        return cached
    try:
        r = requests.get("https://store.steampowered.com/tagdata/populartags/russian", headers=HEADERS, timeout=10)
        if r.status_code == 200:
            raw = r.json()
            tags = [(str(t["tagid"]), t["name"]) for t in raw if t.get("tagid") and t.get("name")]
            if tags:
                cache_set(ck, tags)
                return tags
    except Exception as e:
        print(f"Steam tags fetch error: {e}", flush=True)
    return CURATED_STEAM_TAGS


def steam_tag_name(tid):
    tid = str(tid)
    for k, v in CURATED_STEAM_TAGS:
        if k == tid:
            return v
    for k, v in get_steam_all_tags():
        if k == tid:
            return v
    return f"Тег #{tid}"


def parse_steam_search_html(raw_html):
    games = []
    chunks = raw_html.split('<a href="https://store.steampowered.com/app/')
    for chunk in chunks[1:]:
        m_id = re.match(r"(\d+)/", chunk)
        if not m_id:
            continue
        appid = m_id.group(1)

        m_title = re.search(r'<span class="title">(.*?)</span>', chunk, re.S)
        if not m_title:
            continue
        title = clean_html(m_title.group(1))

        m_date = re.search(r'class="col search_released[^"]*">(.*?)</div>', chunk, re.S)
        rel_date = clean_html(m_date.group(1)) if m_date else ""

        review_pct = None
        m_tip = re.search(r'data-tooltip-html="([^"]+)"', chunk)
        if m_tip:
            m_pct = re.search(r"(\d+)%", html.unescape(m_tip.group(1)))
            if m_pct:
                review_pct = int(m_pct.group(1))

        price_str = ""
        m_price = re.search(r'<div class="discount_final_price"[^>]*>(.*?)</div>', chunk, re.S)
        if m_price:
            price_str = clean_html(m_price.group(1))

        short_parts = []
        if review_pct is not None:
            short_parts.append(f"⭐ {review_pct}%")
        if price_str:
            short_parts.append(price_str)
        if rel_date:
            short_parts.append(rel_date)

        games.append({
            "id": f"game:{appid}",
            "cat": "game",
            "appid": appid,
            "title": title,
            "review_pct": review_pct,
            "short_meta": " • ".join(short_parts) or "Steam",
            "url": f"https://store.steampowered.com/app/{appid}/",
            "url_label": "🎮 Открыть в Steam",
            "trailer_q": f"{title} gameplay trailer",
            "hydrated": False,
        })
    return games


def fetch_steam_search(tags, g_price, g_mode, g_sort):
    tags_str = ",".join(sorted(tags)) if tags else ""
    ck = f"steam_srch:{tags_str}:{g_price}:{g_mode}:{g_sort}"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    params = {
        "query": "",
        "count": 50,
        "infinite": 1,
        "category1": 998,  # Только игры (без DLC и саундтреков)
        "cc": "kz",        # Показывает и игры, скрытые в РФ, чтобы потом честно показать статус
        "l": "russian",
        "ignore_preferences": 1,
    }
    if tags_str:
        params["tags"] = tags_str
    if g_price == "free":
        params["maxprice"] = "free"
    elif g_price == "paid":
        params["hidef2p"] = 1
    if g_mode == "solo":
        params["category3"] = 2
    elif g_mode == "coop":
        params["category3"] = 9

    if g_sort == "new":
        params["sort_by"] = "Released_DESC"
    elif g_sort == "rev":
        params["sort_by"] = "Reviews_DESC"

    all_games = []
    seen_app = set()
    for start in (0, 50):
        params["start"] = start
        try:
            r = requests.get("https://store.steampowered.com/search/results/", params=params, headers=HEADERS, timeout=12)
            if r.status_code != 200:
                break
            data = r.json()
            raw_html = data.get("results_html", "")
            parsed = parse_steam_search_html(raw_html)
            for g in parsed:
                if g["appid"] not in seen_app:
                    seen_app.add(g["appid"])
                    all_games.append(g)
            if len(parsed) < 35:
                break
        except Exception as e:
            print(f"Steam search error: {e}", flush=True)
            break

    # Для сортировки "Новинки" отсекаем мусор с провальными отзывами, если есть отзывы
    if g_sort == "new":
        good = [g for g in all_games if g["review_pct"] is None or g["review_pct"] >= 68]
        if len(good) >= 10:
            all_games = good
    else:
        good = [g for g in all_games if g["review_pct"] is None or g["review_pct"] >= 75]
        if len(good) >= 10:
            all_games = good

    if all_games:
        cache_set(ck, all_games)
    return all_games


def check_crack_status(title, is_free, drm_notice, categories):
    if is_free:
        return "🆓 Бесплатная (взлом не нужен)"

    drm_l = (drm_notice or "").lower()
    has_denuvo = "denuvo" in drm_l

    # Пробуем проверить в базе GameStatus.info (быстрый запрос 2.5 сек)
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if slug:
        ck = f"gs:{slug}"
        gs_res = cache_get(ck)
        if gs_res is None:
            gs_res = ""
            try:
                r = requests.get(f"https://gamestatus.info/back/api/gameinfo/game/{slug}/", headers=HEADERS, timeout=2.5)
                if r.status_code == 200:
                    d = r.json()
                    if isinstance(d, dict) and (d.get("title") or d.get("slug") or d.get("id")):
                        st = str(d.get("readable_status") or d.get("status") or "").lower()
                        c_date = d.get("crack_date") or d.get("hack_date") or ""
                        prots = d.get("protections") or ""
                        if isinstance(prots, list):
                            prots = ", ".join(str(p) for p in prots)
                        groups = d.get("hacked_groups") or ""
                        if isinstance(groups, list):
                            groups = ", ".join(str(g) for g in groups)

                        if c_date or "crack" in st or "взлом" in st or groups:
                            extra = f" ({groups})" if groups else (f" ({c_date})" if c_date else "")
                            gs_res = f"✅ Взломана{extra} [GameStatus]"
                        elif "uncrack" in st or "не взлом" in st or "denuvo" in str(prots).lower():
                            gs_res = f"🔒 Не взломана ({prots or 'Denuvo'}) [GameStatus]"
            except Exception:
                pass
            cache_set(ck, gs_res)
        if gs_res:
            return gs_res

    if has_denuvo:
        return "🔒 Есть Denuvo (статус уточняй на трекерах)"

    cat_ids = {c.get("id") for c in (categories or [])}
    # Если только онлайн (нет id=2 Одиночная, но есть MMO/Онлайн)
    if 2 not in cat_ids and (cat_ids & {1, 20, 36, 49}):
        return "🌐 Онлайн-привязка (обычно без кряка)"

    return "🔓 Без Denuvo (стандартная защита Steam — обычно есть на торрентах)"


def hydrate_game(item):
    if item.get("hydrated"):
        return item
    appid = item["appid"]
    ru_ok, ru_d = False, {}
    kz_ok, kz_d = False, {}

    try:
        r_ru = requests.get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": appid, "cc": "ru", "l": "russian"},
            headers=HEADERS,
            timeout=8,
        )
        j_ru = r_ru.json().get(appid, {})
        if j_ru.get("success"):
            ru_ok, ru_d = True, j_ru["data"]
    except Exception as e:
        print(f"Steam RU error ({appid}): {e}", flush=True)

    try:
        r_kz = requests.get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": appid, "cc": "kz", "l": "russian"},
            headers=HEADERS,
            timeout=8,
        )
        j_kz = r_kz.json().get(appid, {})
        if j_kz.get("success"):
            kz_ok, kz_d = True, j_kz["data"]
    except Exception as e:
        print(f"Steam KZ error ({appid}): {e}", flush=True)

    d = ru_d if ru_ok else kz_d
    if not d:
        item["meta"] = f"🎮 Игра • {item['short_meta']}"
        item["desc"] = "Не удалось загрузить детали, но страницу можно открыть в Steam."
        item["hydrated"] = True
        return item

    title = d.get("name") or item["title"]
    item["title"] = title
    is_free = bool(ru_d.get("is_free") or kz_d.get("is_free"))
    ru_p = ru_d.get("price_overview") if ru_ok else None
    kz_p = kz_d.get("price_overview") if kz_ok else None

    # Форматируем цену и доступность в РФ и КЗ
    if is_free:
        ru_line = "🇷🇺 РФ: ✅ Доступна (Бесплатно)" if ru_ok else "🇷🇺 РФ: ❌ Недоступна"
        kz_line = "🇰🇿 КЗ: Бесплатно"
    else:
        if ru_ok and ru_p:
            disc = f" (-{ru_p['discount_percent']}%)" if ru_p.get("discount_percent") else ""
            ru_line = f"🇷🇺 РФ: ✅ {ru_p['final_formatted']}{disc}"
        elif kz_ok and kz_p:
            ru_line = "🇷🇺 РФ: ❌ Недоступна для покупки"
        else:
            ru_line = "🇷🇺 РФ: ❓ Цена не указана"

        if kz_ok and kz_p:
            disc_k = f" (-{kz_p['discount_percent']}%)" if kz_p.get("discount_percent") else ""
            kz_line = f"🇰🇿 КЗ: {kz_p['final_formatted']}{disc_k}"
        else:
            kz_line = ""

    crack_line = check_crack_status(title, is_free, d.get("drm_notice", ""), d.get("categories"))

    raw_desc = d.get("short_description", "")
    desc = translate_ru(raw_desc) if raw_desc else "Описание отсутствует."

    rel = (d.get("release_date") or {}).get("date", "")
    meta_parts = ["🎮 Steam"]
    if item.get("review_pct") is not None:
        meta_parts.append(f"⭐ {item['review_pct']}%")
    if rel:
        meta_parts.append(f"📅 {rel}")

    extra_lines = [ru_line]
    if kz_line:
        extra_lines.append(kz_line)
    extra_lines.append(f"🏴‍☠️ {crack_line}")

    item["meta"] = " • ".join(meta_parts)
    item["extra"] = "\n".join(extra_lines)
    item["desc"] = desc
    item["image"] = d.get("header_image")
    item["hydrated"] = True
    return item


def find_similar_games(query, banned, limit=5):
    try:
        items_found = []
        for lang in ("russian", "english"):
            r = requests.get(
                "https://store.steampowered.com/api/storesearch/",
                params={"term": query, "l": lang, "cc": "kz"},
                headers=HEADERS,
                timeout=8,
            )
            items_found = r.json().get("items", [])
            if items_found:
                break
        if not items_found:
            return None, []

        src = items_found[0]
        src_id = str(src["id"])
        src_name = src["name"]

        # Тянем актуальные теги прямо со страницы игры в Steam (работает и для новинок 2026 года)
        r_page = requests.get(
            f"https://store.steampowered.com/app/{src_id}/",
            params={"l": "english"},
            headers=HEADERS,
            cookies={"birthtime": "568022401", "mature_content": "1"},
            timeout=10,
        )
        m = re.search(r"InitAppTagModal\(\s*\d+,\s*(\[\{.*?\}\])", r_page.text)
        tag_ids = []
        generic_ids = {"4182", "3859", "492", "3871", "4191", "1756", "4166", "4305", "4085", "4726", "597", "21", "113", "493", "7481"}
        if m:
            raw_tags = json.loads(m.group(1))
            specific = [str(t["tagid"]) for t in raw_tags if str(t["tagid"]) not in generic_ids]
            tag_ids = (specific[:2] if len(specific) >= 2 else [str(t["tagid"]) for t in raw_tags[:2]])

        if not tag_ids:
            return src_name, []

        pool = fetch_steam_search(tag_ids[:2], "any", "any", "pop")
        if len(pool) < 8:
            pool = fetch_steam_search(tag_ids[:1], "any", "any", "pop")

        cands = [g for g in pool if g["appid"] != src_id and g["id"] not in banned]
        top_slice = cands[:25]
        random.shuffle(top_slice)
        return src_name, top_slice[:limit]
    except Exception as e:
        print(f"Similar games error: {e}", flush=True)
        return None, []


# =====================================================================
# 2. ФИЛЬМЫ И СЕРИАЛЫ — Kinopoisk Unofficial API
# =====================================================================

def kp_headers():
    return {"X-API-KEY": KP_API_KEY, "Content-Type": "application/json"}


def get_kp_filters():
    ck = "kp_filters"
    cached = cache_get(ck)
    if cached is not None:
        return cached
    if not KP_API_KEY:
        return {"genres": [], "countries_map": {}}
    try:
        r = requests.get(f"{KP_BASE}/api/v2.2/films/filters", headers=kp_headers(), timeout=10)
        if r.status_code == 200:
            d = r.json()
            skip = {"для взрослых", "церемония", "реальное тв", "ток-шоу", "новости", "игра", "концерт", ""}
            genres = []
            for g in d.get("genres", []):
                name = (g.get("genre") or "").strip()
                if name and name.lower() not in skip:
                    genres.append((str(g["id"]), name.capitalize()))
            genres.sort(key=lambda x: x[1])

            c_map = {}
            wanted = {
                "Россия": "ru", "США": "us", "Корея Южная": "kr",
                "Великобритания": "gb", "Япония": "jp", "Франция": "fr",
            }
            for c in d.get("countries", []):
                cname = (c.get("country") or "").strip()
                if cname in wanted:
                    c_map[wanted[cname]] = c["id"]

            res = {"genres": genres, "countries_map": c_map}
            cache_set(ck, res)
            return res
    except Exception as e:
        print(f"KP filters error: {e}", flush=True)
    return {"genres": [], "countries_map": {}}


def kp_genre_name(gid):
    if not gid:
        return "Любой"
    for k, v in get_kp_filters()["genres"]:
        if k == str(gid):
            return v
    return "Выбран"


def make_kp_item(m, cat):
    fid = m.get("kinopoiskId") or m.get("filmId")
    ru = m.get("nameRu") or m.get("nameEn") or m.get("nameOriginal") or "Без названия"
    orig = m.get("nameOriginal") or m.get("nameEn") or ""
    title = f"{ru} ({orig})" if (orig and orig.lower() != ru.lower()) else ru

    rating = m.get("ratingKinopoisk") or m.get("rating")
    if str(rating).lower() in ("none", "null", ""):
        rating = None
    year = m.get("year")
    if str(year).lower() in ("none", "null", ""):
        year = None

    short_parts = []
    if rating:
        short_parts.append(f"⭐ {rating}")
    if year:
        short_parts.append(str(year))
    g_list = [g.get("genre") for g in (m.get("genres") or [])[:2] if g.get("genre")]
    if g_list:
        short_parts.append(", ".join(g_list))

    return {
        "id": f"kp:{fid}",
        "cat": cat,
        "kp_id": fid,
        "title": title,
        "ru_title": ru,
        "short_meta": " • ".join(short_parts) or "Кинопоиск",
        "image": m.get("posterUrlPreview") or m.get("posterUrl"),
        "url": f"https://www.kinopoisk.ru/film/{fid}/",
        "url_label": "🎬 Открыть на Кинопоиске",
        "trailer_q": f"{ru} {year or ''} трейлер русский",
        "hydrated": False,
    }


def fetch_kp_pool(cat, flt):
    if not KP_API_KEY:
        return []
    f_type = "FILM" if cat == "movie" else flt.get("s_type", "TV_SERIES")
    genre = flt.get("genre")
    country_key = flt.get("kp_country", "any")
    era = flt.get("era", "any")
    sort_key = flt.get("kp_sort", "hits")

    ck = f"kp:{f_type}:{genre}:{country_key}:{era}:{sort_key}"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    y_from, y_to = ERA_RANGES.get(era, (1970, 2027))
    order = "NUM_VOTE"
    r_from = 7.5
    if sort_key == "top":
        order, r_from = "RATING", 8.0
    elif sort_key == "new":
        order, r_from = "YEAR", 6.8
        y_from = max(y_from, 2022)
    elif sort_key == "gems":
        order, r_from = "RATING", 7.0

    params = {
        "type": f_type,
        "order": order,
        "ratingFrom": r_from,
        "ratingTo": 10,
        "yearFrom": y_from,
        "yearTo": y_to,
    }
    if genre:
        params["genres"] = int(genre)
    if country_key != "any":
        cid = get_kp_filters()["countries_map"].get(country_key)
        if cid:
            params["countries"] = cid

    items = []
    seen_ids = set()
    # Забираем до 3 страниц (до 60 тайтлов), чтобы хватало на кучу рероллов без повторов
    for page in (1, 2, 3):
        params["page"] = page
        try:
            r = requests.get(f"{KP_BASE}/api/v2.2/films", params=params, headers=kp_headers(), timeout=10)
            if r.status_code != 200:
                print(f"KP films error {r.status_code}: {r.text[:150]}", flush=True)
                break
            data = r.json()
            chunk = data.get("items", [])
            for m in chunk:
                fid = m.get("kinopoiskId")
                if fid and fid not in seen_ids and (m.get("nameRu") or m.get("nameOriginal")):
                    seen_ids.add(fid)
                    items.append(make_kp_item(m, cat))
            total_pages = data.get("totalPages", 1) or 1
            if page >= total_pages or len(chunk) < 15:
                break
        except Exception as e:
            print(f"KP fetch error: {e}", flush=True)
            break

    if items:
        cache_set(ck, items)
    return items


def hydrate_kp(item):
    if item.get("hydrated") or not KP_API_KEY:
        return item
    fid = item["kp_id"]
    try:
        r = requests.get(f"{KP_BASE}/api/v2.2/films/{fid}", headers=kp_headers(), timeout=8)
        if r.status_code == 200:
            d = r.json()
            ru = d.get("nameRu") or item.get("ru_title") or item["title"]
            orig = d.get("nameOriginal") or ""
            item["title"] = f"{ru} ({orig})" if (orig and orig.lower() != ru.lower()) else ru

            parts = ["🎬 Фильм" if item["cat"] == "movie" else "📺 Сериал"]
            if d.get("ratingKinopoisk"):
                parts.append(f"⭐ КП {d['ratingKinopoisk']}")
            if d.get("ratingImdb"):
                parts.append(f"IMDb {d['ratingImdb']}")
            if d.get("year"):
                parts.append(f"📅 {d['year']}")
            if d.get("filmLength"):
                parts.append(f"⏱ {d['filmLength']} мин")

            genres = ", ".join(g["genre"] for g in (d.get("genres") or [])[:3] if g.get("genre"))
            countries = ", ".join(c["country"] for c in (d.get("countries") or [])[:2] if c.get("country"))
            extra_parts = []
            if genres:
                extra_parts.append(f"🏷 {genres}")
            if countries:
                extra_parts.append(f"🌍 {countries}")

            item["meta"] = " • ".join(parts)
            item["extra"] = "\n".join(extra_parts)
            item["desc"] = trim(d.get("description") or d.get("shortDescription") or "Описание отсутствует.", 460)
            item["image"] = d.get("posterUrlPreview") or d.get("posterUrl") or item.get("image")
            item["url"] = d.get("webUrl") or item["url"]
            item["hydrated"] = True
            return item
    except Exception as e:
        print(f"KP detail error ({fid}): {e}", flush=True)

    item["meta"] = item["short_meta"]
    item["desc"] = "Описание временно недоступно — открой страницу на Кинопоиске."
    item["hydrated"] = True
    return item


def find_similar_kp(query, cat, banned, limit=5):
    if not KP_API_KEY:
        return None, []
    try:
        r = requests.get(
            f"{KP_BASE}/api/v2.1/films/search-by-keyword",
            params={"keyword": query, "page": 1},
            headers=kp_headers(),
            timeout=10,
        )
        films = r.json().get("films", [])
        if not films:
            return None, []
        src = films[0]
        fid = src.get("filmId")
        src_name = src.get("nameRu") or src.get("nameEn") or query

        r2 = requests.get(f"{KP_BASE}/api/v2.2/films/{fid}/similars", headers=kp_headers(), timeout=10)
        sims = r2.json().get("items", [])
        cands = [make_kp_item(m, cat) for m in sims if f"kp:{m.get('filmId')}" not in banned]
        random.shuffle(cands[:15])
        return src_name, cands[:limit]
    except Exception as e:
        print(f"KP similar error: {e}", flush=True)
        return None, []


# =====================================================================
# 3. АНИМЕ — Shikimori API (все жанры и темы динамически, без ключа)
# =====================================================================

def get_shiki_genres():
    ck = "shiki_genres_all"
    cached = cache_get(ck)
    if cached is not None:
        return cached
    try:
        r = requests.get(f"{SHIKI_BASE}/api/genres", headers=SHIKI_HEADERS, timeout=10)
        if r.status_code == 200:
            raw = r.json()
            genres = []
            themes = []
            seen_ids = set()
            for g in raw:
                if g.get("entry_type") and g.get("entry_type") != "Anime":
                    continue
                gid = str(g.get("id"))
                rus = (g.get("russian") or g.get("name") or "").strip()
                if not gid or not rus or gid in seen_ids:
                    continue
                if rus.lower() in ("хентай", "яой", "юри", "эротика"):
                    continue
                seen_ids.add(gid)
                kind = g.get("kind", "genre")
                if kind in ("theme", "demographic"):
                    themes.append((gid, rus))
                else:
                    genres.append((gid, rus))

            genres.sort(key=lambda x: x[1])
            themes.sort(key=lambda x: x[1])
            if genres or themes:
                res = {"genre": genres, "theme": themes}
                cache_set(ck, res)
                return res
    except Exception as e:
        print(f"Shikimori genres error: {e}", flush=True)

    fallback = {
        "genre": [("1", "Экшен"), ("10", "Фэнтези"), ("24", "Фантастика"), ("4", "Комедия"), ("8", "Драма"), ("7", "Детектив"), ("22", "Романтика"), ("9", "Этти"), ("36", "Повседневность")],
        "theme": [("62", "Исэкай"), ("35", "Гарем"), ("40", "Психологическое"), ("18", "Меха"), ("31", "Супер сила"), ("23", "Школа")],
    }
    return fallback


def shiki_tag_name(tid):
    tid = str(tid)
    g = get_shiki_genres()
    for grp in ("genre", "theme"):
        for k, v in g[grp]:
            if k == tid:
                return v
    return f"#{tid}"


def make_shiki_item(a):
    aid = a["id"]
    ru = a.get("russian") or a.get("name") or "Без названия"
    orig = a.get("name") or ""
    title = f"{ru} ({orig})" if (orig and orig.lower() != ru.lower()) else ru

    score = a.get("score")
    year = (a.get("aired_on") or "")[:4]
    eps = a.get("episodes") or a.get("episodes_aired")
    kind = a.get("kind", "")
    k_lbl = {"tv": "TV", "movie": "Фильм", "ova": "OVA", "ona": "ONA", "special": "Спешл"}.get(kind, kind.upper())

    img = (a.get("image") or {}).get("original") or (a.get("image") or {}).get("preview")
    if img and img.startswith("/"):
        img = SHIKI_BASE + img

    short_parts = []
    if score and str(score) != "0.0":
        short_parts.append(f"⭐ {score}")
    if year:
        short_parts.append(year)
    if kind == "movie":
        short_parts.append("Полнометражка")
    elif eps:
        short_parts.append(f"{eps} сер.")
    elif k_lbl:
        short_parts.append(k_lbl)

    url_path = a.get("url") or f"/animes/{aid}"
    full_url = SHIKI_BASE + url_path if url_path.startswith("/") else url_path

    return {
        "id": f"anime:{aid}",
        "cat": "anime",
        "shiki_id": aid,
        "title": title,
        "ru_title": ru,
        "short_meta": " • ".join(short_parts) or "Аниме",
        "image": img,
        "url": full_url,
        "url_label": "⛩ Открыть на Shikimori",
        "trailer_q": f"{ru} аниме трейлер",
        "hydrated": False,
    }


def fetch_shiki_pool(flt):
    tags = sorted(flt.get("tags") or [])
    a_kind = flt.get("a_kind", "any")
    a_status = flt.get("a_status", "any")
    era = flt.get("era", "any")
    a_sort = flt.get("a_sort", "pop")

    ck = f"shiki:{','.join(tags)}:{a_kind}:{a_status}:{era}:{a_sort}"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    params = {"limit": 50, "censored": "true"}
    if tags:
        params["genre"] = ",".join(tags)
    if a_kind == "tv":
        params["kind"] = "tv"
    elif a_kind == "movie":
        params["kind"] = "movie"
    elif a_kind == "ova":
        params["kind"] = "ova,ona"

    if a_status != "any":
        params["status"] = a_status

    if era != "any":
        y1, y2 = ERA_RANGES[era]
        params["season"] = f"{y1}_{min(y2, 2026)}"

    if a_sort == "pop":
        params["order"] = "popularity"
        params["score"] = 7.5
    elif a_sort == "top":
        params["order"] = "ranked"
        params["score"] = 8.0
    else:
        params["order"] = "aired_on"
        params["score"] = 7.0

    items = []
    seen_ids = set()
    for page in (1, 2):
        params["page"] = page
        try:
            r = requests.get(f"{SHIKI_BASE}/api/animes", params=params, headers=SHIKI_HEADERS, timeout=10)
            if r.status_code != 200:
                print(f"Shikimori error {r.status_code}", flush=True)
                break
            chunk = r.json()
            for a in chunk:
                aid = a.get("id")
                if aid and aid not in seen_ids:
                    seen_ids.add(aid)
                    items.append(make_shiki_item(a))
            if len(chunk) < 40:
                break
            time.sleep(0.35)
        except Exception as e:
            print(f"Shikimori fetch error: {e}", flush=True)
            break

    # Если при строгой комбинации мало результатов — мягко снижаем порог оценки
    if len(items) < 5 and params.get("score", 0) > 6.5:
        params["score"] = 6.5
        params["page"] = 1
        try:
            r = requests.get(f"{SHIKI_BASE}/api/animes", params=params, headers=SHIKI_HEADERS, timeout=10)
            if r.status_code == 200:
                for a in r.json():
                    aid = a.get("id")
                    if aid and aid not in seen_ids:
                        seen_ids.add(aid)
                        items.append(make_shiki_item(a))
        except Exception:
            pass

    if items:
        cache_set(ck, items)
    return items


def hydrate_shiki(item):
    if item.get("hydrated"):
        return item
    aid = item["shiki_id"]
    try:
        r = requests.get(f"{SHIKI_BASE}/api/animes/{aid}", headers=SHIKI_HEADERS, timeout=8)
        if r.status_code == 200:
            d = r.json()
            parts = ["⛩ Аниме"]
            if d.get("score") and str(d["score"]) != "0.0":
                parts.append(f"⭐ {d['score']}")
            year = (d.get("aired_on") or "")[:4]
            if year:
                parts.append(f"📅 {year}")
            eps = d.get("episodes") or d.get("episodes_aired")
            if d.get("kind") == "movie":
                parts.append("🎬 Полнометражка")
            elif eps:
                parts.append(f"🎞 {eps} сер.")
            st_map = {"released": "Вышло", "ongoing": "Онгоинг", "anons": "Анонс"}
            if d.get("status") in st_map:
                parts.append(st_map[d["status"]])

            genres = ", ".join(g.get("russian") or g.get("name") for g in (d.get("genres") or [])[:5])
            item["meta"] = " • ".join(parts)
            item["extra"] = f"🏷 {genres}" if genres else ""
            raw_desc = clean_bbcode(d.get("description") or "")
            item["desc"] = trim(raw_desc, 460) if raw_desc else "Описание на Shikimori отсутствует."
            item["hydrated"] = True
            return item
    except Exception as e:
        print(f"Shikimori detail error ({aid}): {e}", flush=True)

    item["meta"] = f"⛩ Аниме • {item['short_meta']}"
    item["desc"] = "Описание временно недоступно — открой страницу на Shikimori."
    item["hydrated"] = True
    return item


def find_similar_shiki(query, banned, limit=5):
    try:
        r = requests.get(f"{SHIKI_BASE}/api/animes", params={"search": query, "limit": 3}, headers=SHIKI_HEADERS, timeout=8)
        res = r.json()
        if not res:
            return None, []
        src = res[0]
        aid = src["id"]
        src_name = src.get("russian") or src.get("name") or query

        r2 = requests.get(f"{SHIKI_BASE}/api/animes/{aid}/similar", headers=SHIKI_HEADERS, timeout=8)
        sims = r2.json()
        cands = [make_shiki_item(a) for a in sims if f"anime:{a.get('id')}" not in banned]
        random.shuffle(cands[:15])
        return src_name, cands[:limit]
    except Exception as e:
        print(f"Shikimori similar error: {e}", flush=True)
        return None, []


# ---------- Догрузка карточки ----------

def hydrate_item(item):
    if item["cat"] == "game":
        return hydrate_game(item)
    if item["cat"] in ("movie", "series"):
        return hydrate_kp(item)
    return hydrate_shiki(item)


# ---------- Клавиатуры ----------

def kb_main():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🎮 Игры (Steam)", callback_data="cat:game"),
        types.InlineKeyboardButton("⛩ Аниме", callback_data="cat:anime"),
        types.InlineKeyboardButton("🎬 Фильмы", callback_data="cat:movie"),
        types.InlineKeyboardButton("📺 Сериалы", callback_data="cat:series"),
    )
    kb.add(types.InlineKeyboardButton("🔎 Похожее по названию", callback_data="sim_menu"))
    kb.add(
        types.InlineKeyboardButton("🎲 Полный рандом", callback_data="rnd"),
        types.InlineKeyboardButton("⭐ Избранное", callback_data="favs"),
    )
    return kb


def render_constructor(cat, flt):
    kb = types.InlineKeyboardMarkup(row_width=2)

    if cat == "game":
        sel = flt.get("tags") or []
        t_lbl = ", ".join(steam_tag_name(t) for t in sel) if sel else "Любые"
        text = (
            f"🎮 <b>Конструктор: Игры (живой Steam)</b>\n\n"
            f"• Теги: <b>{esc(t_lbl)}</b>\n"
            f"• Цена: <b>{LABELS['g_price'][flt['g_price']]}</b>\n"
            f"• Режим: <b>{LABELS['g_mode'][flt['g_mode']]}</b>\n"
            f"• Выборка: <b>{LABELS['g_sort'][flt['g_sort']]}</b>\n\n"
            f"<i>Нажимай на кнопки, чтобы менять фильтры (можно выбрать до 3 тегов сразу):</i>"
        )
        kb.add(types.InlineKeyboardButton(f"🏷 Теги ({len(sel)}/3)", callback_data="tags:game:top:0"))
        kb.add(
            types.InlineKeyboardButton(LABELS["g_price"][flt["g_price"]], callback_data="cyc:g_price"),
            types.InlineKeyboardButton(LABELS["g_mode"][flt["g_mode"]], callback_data="cyc:g_mode"),
        )
        kb.add(types.InlineKeyboardButton(LABELS["g_sort"][flt["g_sort"]], callback_data="cyc:g_sort"))

    elif cat == "anime":
        sel = flt.get("tags") or []
        t_lbl = ", ".join(shiki_tag_name(t) for t in sel) if sel else "Любые"
        text = (
            f"⛩ <b>Конструктор: Аниме (Shikimori)</b>\n\n"
            f"• Жанры/Темы: <b>{esc(t_lbl)}</b>\n"
            f"• Формат: <b>{LABELS['a_kind'][flt['a_kind']]}</b>\n"
            f"• Статус: <b>{LABELS['a_status'][flt['a_status']]}</b>\n"
            f"• Эпоха: <b>{LABELS['era'][flt['era']]}</b>\n"
            f"• Выборка: <b>{LABELS['a_sort'][flt['a_sort']]}</b>\n\n"
            f"<i>Можно сочетать жанры и темы (например, Фэнтези + Исэкай):</i>"
        )
        kb.add(
            types.InlineKeyboardButton("📚 Жанры", callback_data="tags:anime:genre:0"),
            types.InlineKeyboardButton("🏷 Темы (Исэкай, Гарем…)", callback_data="tags:anime:theme:0"),
        )
        kb.add(
            types.InlineKeyboardButton(LABELS["a_kind"][flt["a_kind"]], callback_data="cyc:a_kind"),
            types.InlineKeyboardButton(LABELS["a_status"][flt["a_status"]], callback_data="cyc:a_status"),
        )
        kb.add(
            types.InlineKeyboardButton(f"📅 {LABELS['era'][flt['era']]}", callback_data="cyc:era"),
            types.InlineKeyboardButton(LABELS["a_sort"][flt["a_sort"]], callback_data="cyc:a_sort"),
        )

    else:
        is_m = (cat == "movie")
        g_lbl = kp_genre_name(flt.get("genre"))
        head = "🎬 <b>Конструктор: Фильмы (Кинопоиск)</b>" if is_m else "📺 <b>Конструктор: Сериалы (Кинопоиск)</b>"
        extra_s = "" if is_m else f"\n• Формат: <b>{LABELS['s_type'][flt['s_type']]}</b>"
        text = (
            f"{head}\n\n"
            f"• Жанр: <b>{esc(g_lbl)}</b>\n"
            f"• Страна: <b>{LABELS['kp_country'][flt['kp_country']]}</b>\n"
            f"• Эпоха: <b>{LABELS['era'][flt['era']]}</b>{extra_s}\n"
            f"• Выборка: <b>{LABELS['kp_sort'][flt['kp_sort']]}</b>"
        )
        kb.add(types.InlineKeyboardButton(f"🏷 Жанр: {g_lbl}", callback_data=f"tags:{cat}:kp:0"))
        kb.add(
            types.InlineKeyboardButton(LABELS["kp_country"][flt["kp_country"]], callback_data="cyc:kp_country"),
            types.InlineKeyboardButton(f"📅 {LABELS['era'][flt['era']]}", callback_data="cyc:era"),
        )
        if not is_m:
            kb.add(
                types.InlineKeyboardButton(LABELS["s_type"][flt["s_type"]], callback_data="cyc:s_type"),
                types.InlineKeyboardButton(LABELS["kp_sort"][flt["kp_sort"]], callback_data="cyc:kp_sort"),
            )
        else:
            kb.add(types.InlineKeyboardButton(LABELS["kp_sort"][flt["kp_sort"]], callback_data="cyc:kp_sort"))

    kb.add(
        types.InlineKeyboardButton("🎯 Подобрать 1", callback_data="go:one"),
        types.InlineKeyboardButton("📋 Список (5 шт)", callback_data="go:list"),
    )
    kb.add(types.InlineKeyboardButton("🏠 Главное меню", callback_data="menu"))
    return text, kb


def render_tag_picker(cat, tab, page, flt):
    per_page = 14
    kb = types.InlineKeyboardMarkup(row_width=2)

    if cat == "game":
        all_items = CURATED_STEAM_TAGS if tab == "top" else get_steam_all_tags()
        selected = set(flt.get("tags") or [])
        title = "⭐ <b>Популярные теги Steam</b>" if tab == "top" else "🌐 <b>Все теги Steam</b>"
        kb.add(
            types.InlineKeyboardButton(("• ⭐ Топ •" if tab == "top" else "⭐ Топ"), callback_data="tags:game:top:0"),
            types.InlineKeyboardButton(("• 🌐 Все 400+ •" if tab == "all" else "🌐 Все 400+"), callback_data="tags:game:all:0"),
        )
    elif cat == "anime":
        g_data = get_shiki_genres()
        all_items = g_data["theme"] if tab == "theme" else g_data["genre"]
        selected = set(flt.get("tags") or [])
        title = "🏷 <b>Темы аниме (Shikimori)</b>" if tab == "theme" else "📚 <b>Жанры аниме (Shikimori)</b>"
        kb.add(
            types.InlineKeyboardButton(("• 📚 Жанры •" if tab == "genre" else "📚 Жанры"), callback_data="tags:anime:genre:0"),
            types.InlineKeyboardButton(("• 🏷 Темы •" if tab == "theme" else "🏷 Темы"), callback_data="tags:anime:theme:0"),
        )
    else:
        all_items = get_kp_filters()["genres"]
        selected = {str(flt["genre"])} if flt.get("genre") else set()
        title = "🏷 <b>Жанры Кинопоиска</b>"

    total_pages = max(1, (len(all_items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = all_items[page * per_page : (page + 1) * per_page]

    btns = []
    for tid, name in chunk:
        mark = "✅ " if str(tid) in selected else ""
        btns.append(types.InlineKeyboardButton(f"{mark}{name}", callback_data=f"tg:{tid}"))
    kb.add(*btns)

    nav = []
    if page > 0:
        nav.append(types.InlineKeyboardButton("◀️ Назад", callback_data=f"tags:{cat}:{tab}:{page - 1}"))
    nav.append(types.InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav.append(types.InlineKeyboardButton("Вперёд ▶️", callback_data=f"tags:{cat}:{tab}:{page + 1}"))
    if total_pages > 1:
        kb.row(*nav)

    kb.add(
        types.InlineKeyboardButton("🗑 Сбросить", callback_data="tg_clr"),
        types.InlineKeyboardButton("✅ Готово", callback_data=f"cat:{cat}"),
    )
    hint = "Выбери до 3 тегов и нажми «Готово»:" if cat in ("game", "anime") else "Выбери жанр:"
    return f"{title}\n<i>{hint}</i>", kb


def kb_card(item, is_fav, has_batch=False):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🔄 Ещё вариант", callback_data="roll"),
        types.InlineKeyboardButton("⭐ Убрать" if is_fav else "⭐ В избранное", callback_data="fav_t"),
    )
    row2 = [types.InlineKeyboardButton("🚫 Скрыть навсегда", callback_data="ban")]
    if has_batch:
        row2.append(types.InlineKeyboardButton("📋 Назад к списку", callback_data="show_batch"))
    else:
        row2.append(types.InlineKeyboardButton("⚙️ Фильтры", callback_data=f"cat:{item['cat']}"))
    kb.add(*row2)

    yt_url = f"https://www.youtube.com/results?search_query={quote_plus(item['trailer_q'])}"
    kb.add(
        types.InlineKeyboardButton("▶️ Трейлер", url=yt_url),
        types.InlineKeyboardButton(item["url_label"], url=item["url"]),
    )
    kb.add(types.InlineKeyboardButton("🏠 Меню", callback_data="menu"))
    return kb


# ---------- Отправка карточек и списков (без повторов) ----------

def safe_edit(chat_id, msg, text, markup):
    if msg and msg.content_type == "text":
        try:
            bot.edit_message_text(text, chat_id, msg.message_id, reply_markup=markup)
            return
        except Exception:
            pass
    bot.send_message(chat_id, text, reply_markup=markup)


def send_item_card(chat_id, uid, item):
    item = hydrate_item(item)
    st = USER_STATE.setdefault(uid, {})
    st["last_item"] = item
    db = get_db(uid)
    is_fav = any(f["id"] == item["id"] for f in db["favs"])

    blocks = [f"<b>{esc(item['title'])}</b>", f"<i>{esc(item.get('meta') or item.get('short_meta', ''))}</i>"]
    if item.get("extra"):
        blocks.append(esc(item["extra"]))
    blocks.append("")
    blocks.append(esc(item.get("desc", "")))
    caption = "\n".join(blocks)
    if len(caption) > 1000:
        caption = caption[:997] + "..."

    markup = kb_card(item, is_fav, bool(st.get("batch")))
    if item.get("image"):
        try:
            bot.send_photo(chat_id, item["image"], caption=caption, reply_markup=markup)
            return
        except Exception:
            pass
    bot.send_message(chat_id, caption, reply_markup=markup)


def send_batch_list(chat_id, uid, items, header="📋 <b>Вот 5 вариантов по твоим фильтрам:</b>"):
    st = USER_STATE.setdefault(uid, {})
    st["batch"] = items
    st["batch_header"] = header

    lines = [header, ""]
    kb = types.InlineKeyboardMarkup(row_width=5)
    btns = []
    for i, it in enumerate(items, 1):
        lines.append(f"<b>{i}.</b> {esc(it['title'])}\n    <i>{esc(it['short_meta'])}</i>")
        btns.append(types.InlineKeyboardButton(str(i), callback_data=f"pick:{i - 1}"))

    lines.append("\n<i>Нажми на номер, чтобы открыть подробную карточку:</i>")
    kb.add(*btns)
    cat = st.get("cat")
    if cat:
        kb.add(
            types.InlineKeyboardButton("🔄 Другая пятёрка", callback_data="go:list"),
            types.InlineKeyboardButton("⚙️ Фильтры", callback_data=f"cat:{cat}"),
        )
    kb.add(types.InlineKeyboardButton("🏠 Главное меню", callback_data="menu"))
    bot.send_message(chat_id, "\n".join(lines), reply_markup=kb)


def pick_unseen(uid, cat, pool, limit):
    banned = set(get_db(uid)["seen"])
    shown = get_shown(uid, cat)

    fresh = [x for x in pool if x["id"] not in banned and x["id"] not in shown]
    cycled = False
    if not fresh:
        shown.clear()
        fresh = [x for x in pool if x["id"] not in banned]
        cycled = True

    if not fresh:
        return [], cycled

    # В играх с сортировкой "Новинки" берём из первой половины, чтобы не улетать в старьё
    window = fresh[:35] if len(fresh) > 35 else fresh
    chosen = random.sample(window, min(limit, len(window)))
    for it in chosen:
        shown.add(it["id"])
    return chosen, cycled


def execute_pick(chat_id, uid, mode="one"):
    st = USER_STATE.get(uid)
    if not st or not st.get("cat"):
        bot.send_message(chat_id, "Выбери категорию:", reply_markup=kb_main())
        return

    cat, flt = st["cat"], st["filters"]
    if cat in ("movie", "series") and not KP_API_KEY:
        bot.send_message(
            chat_id,
            "⚠️ Для фильмов и сериалов добавь переменную <code>KP_API_KEY</code> с ключом Кинопоиска в настройках Bothost → «Переменные» и перезапусти бота.",
            reply_markup=kb_main(),
        )
        return

    wait = bot.send_message(chat_id, "🎲 Ищу лучшие варианты...")
    pool = []
    try:
        if cat == "game":
            pool = fetch_steam_search(flt.get("tags") or [], flt["g_price"], flt["g_mode"], flt["g_sort"])
        elif cat in ("movie", "series"):
            pool = fetch_kp_pool(cat, flt)
        else:
            pool = fetch_shiki_pool(flt)
    except Exception as e:
        print(f"Execute pick error ({cat}): {e}", flush=True)

    try:
        bot.delete_message(chat_id, wait.message_id)
    except Exception:
        pass

    limit = 1 if mode == "one" else 5
    items, cycled = pick_unseen(uid, cat, pool, limit)

    if not items:
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("⚙️ Ослабить фильтры", callback_data=f"cat:{cat}"))
        kb.add(types.InlineKeyboardButton("🏠 В меню", callback_data="menu"))
        bot.send_message(
            chat_id,
            "😔 По такой строгой комбинации вариантов не нашлось. Попробуй убрать лишний тег или переключить эпоху.",
            reply_markup=kb,
        )
        return

    if mode == "one":
        st["batch"] = None
        send_item_card(chat_id, uid, items[0])
    else:
        hdr = "📋 <b>Вот 5 свежих вариантов:</b>" + (" <i>(список пошёл по новому кругу)</i>" if cycled else "")
        send_batch_list(chat_id, uid, items, hdr)


# ---------- Обработчики ----------

@bot.message_handler(commands=["start", "menu"])
def cmd_start(msg):
    USER_STATE.setdefault(msg.from_user.id, {})["await_sim"] = None
    bot.send_message(
        msg.chat.id,
        "🎲 <b>Вечерний подборщик v3</b>\n\nЖивой Steam (с ценами РФ/КЗ и проверкой защиты), Shikimori со всеми жанрами и темами, и Кинопоиск для фильмов и сериалов:",
        reply_markup=kb_main(),
    )


@bot.message_handler(commands=["fav"])
def cmd_fav(msg):
    show_favs(msg.chat.id, msg.from_user.id)


def show_favs(chat_id, uid):
    favs = get_db(uid)["favs"]
    if not favs:
        bot.send_message(chat_id, "⭐ Избранное пока пустое.", reply_markup=kb_main())
        return
    lines = ["⭐ <b>Твоё избранное:</b>\n"]
    for i, f in enumerate(favs, 1):
        lines.append(f"{i}. <a href=\"{esc(f['url'])}\">{esc(f['title'])}</a>")
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(
        types.InlineKeyboardButton("🗑 Очистить избранное", callback_data="favs_clr"),
        types.InlineKeyboardButton("🏠 В меню", callback_data="menu"),
    )
    bot.send_message(chat_id, "\n".join(lines), reply_markup=kb, disable_web_page_preview=True)


@bot.callback_query_handler(func=lambda c: True)
def on_cb(call):
    uid = call.from_user.id
    chat_id = call.message.chat.id
    data = call.data
    st = USER_STATE.setdefault(uid, {})
    st["await_sim"] = None

    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass

    if data == "noop":
        return

    if data == "menu":
        safe_edit(chat_id, call.message, "🎲 <b>Главное меню</b> — что подбираем?", kb_main())
        return

    if data == "favs":
        show_favs(chat_id, uid)
        return

    if data == "favs_clr":
        get_db(uid)["favs"] = []
        save_storage()
        bot.send_message(chat_id, "🗑 Избранное очищено.", reply_markup=kb_main())
        return

    if data == "rnd":
        cats = ["game", "anime"] + (["movie", "series"] if KP_API_KEY else [])
        cat = random.choice(cats)
        flt = default_filters(cat)
        if cat == "game":
            flt["tags"] = [random.choice(CURATED_STEAM_TAGS)[0]]
        st["cat"] = cat
        st["filters"] = flt
        execute_pick(chat_id, uid, "one")
        return

    if data.startswith("cat:"):
        cat = data.split(":", 1)[1]
        if st.get("cat") != cat or not st.get("filters"):
            st["cat"] = cat
            st["filters"] = default_filters(cat)
        text, kb = render_constructor(cat, st["filters"])
        safe_edit(chat_id, call.message, text, kb)
        return

    if data.startswith("tags:"):
        _, cat, tab, page_s = data.split(":")
        page = int(page_s)
        st["cat"] = cat
        st.setdefault("filters", default_filters(cat))
        st["tag_view"] = (cat, tab, page)
        text, kb = render_tag_picker(cat, tab, page, st["filters"])
        safe_edit(chat_id, call.message, text, kb)
        return

    if data.startswith("tg:"):
        tid = data.split(":", 1)[1]
        cat, tab, page = st.get("tag_view", (st.get("cat", "game"), "top", 0))
        flt = st.setdefault("filters", default_filters(cat))
        if cat in ("game", "anime"):
            tags = flt.setdefault("tags", [])
            if tid in tags:
                tags.remove(tid)
            else:
                if len(tags) >= 3:
                    tags.pop(0)
                tags.append(tid)
            text, kb = render_tag_picker(cat, tab, page, flt)
            safe_edit(chat_id, call.message, text, kb)
        else:
            flt["genre"] = None if str(flt.get("genre")) == tid else tid
            text, kb = render_constructor(cat, flt)
            safe_edit(chat_id, call.message, text, kb)
        return

    if data == "tg_clr":
        cat, tab, page = st.get("tag_view", (st.get("cat", "game"), "top", 0))
        flt = st.setdefault("filters", default_filters(cat))
        if cat in ("game", "anime"):
            flt["tags"] = []
        else:
            flt["genre"] = None
        text, kb = render_tag_picker(cat, tab, page, flt)
        safe_edit(chat_id, call.message, text, kb)
        return

    if data.startswith("cyc:"):
        field = data.split(":", 1)[1]
        cat = st.get("cat", "game")
        flt = st.setdefault("filters", default_filters(cat))
        opts = CYCLES[field]
        cur = flt.get(field, opts[0])
        flt[field] = opts[(opts.index(cur) + 1) % len(opts)]
        text, kb = render_constructor(cat, flt)
        safe_edit(chat_id, call.message, text, kb)
        return

    if data == "go:one":
        execute_pick(chat_id, uid, "one")
        return

    if data == "go:list":
        execute_pick(chat_id, uid, "list")
        return

    if data.startswith("pick:"):
        idx = int(data.split(":", 1)[1])
        batch = st.get("batch") or []
        if 0 <= idx < len(batch):
            wait = bot.send_message(chat_id, "⏳ Загружаю карточку...")
            try:
                send_item_card(chat_id, uid, batch[idx])
            finally:
                try:
                    bot.delete_message(chat_id, wait.message_id)
                except Exception:
                    pass
        return

    if data == "show_batch":
        batch = st.get("batch")
        if batch:
            send_batch_list(chat_id, uid, batch, st.get("batch_header", "📋 <b>Список вариантов:</b>"))
        else:
            bot.send_message(chat_id, "🎲 Выбери категорию:", reply_markup=kb_main())
        return

    if data == "roll":
        execute_pick(chat_id, uid, "one")
        return

    if data == "ban":
        item = st.get("last_item")
        if item:
            db = get_db(uid)
            if item["id"] not in db["seen"]:
                db["seen"].append(item["id"])
                save_storage()
        execute_pick(chat_id, uid, "one")
        return

    if data == "fav_t":
        item = st.get("last_item")
        if not item:
            return
        db = get_db(uid)
        exists = any(f["id"] == item["id"] for f in db["favs"])
        if exists:
            db["favs"] = [f for f in db["favs"] if f["id"] != item["id"]]
            is_fav = False
        else:
            db["favs"].append({"id": item["id"], "title": item["title"], "url": item["url"]})
            is_fav = True
        save_storage()
        try:
            bot.edit_message_reply_markup(
                chat_id,
                call.message.message_id,
                reply_markup=kb_card(item, is_fav, bool(st.get("batch"))),
            )
        except Exception:
            pass
        return

    if data == "sim_menu":
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(
            types.InlineKeyboardButton("🎮 Похожая игра", callback_data="sim_ask:game"),
            types.InlineKeyboardButton("⛩ Похожее аниме", callback_data="sim_ask:anime"),
            types.InlineKeyboardButton("🎬 Похожий фильм", callback_data="sim_ask:movie"),
            types.InlineKeyboardButton("📺 Похожий сериал", callback_data="sim_ask:series"),
        )
        kb.add(types.InlineKeyboardButton("🏠 В меню", callback_data="menu"))
        safe_edit(chat_id, call.message, "🔎 <b>Похожее по названию</b>\n\nВ какой категории ищем аналоги?", kb)
        return

    if data.startswith("sim_ask:"):
        cat = data.split(":", 1)[1]
        st["await_sim"] = cat
        examples = {
            "game": "например: <code>Supermarket Simulator</code>, <code>Cookie Clicker</code> или <code>Factorio</code>",
            "anime": "например: <code>Поднятие уровня в одиночку</code> или <code>Тетрадь смерти</code>",
            "movie": "например: <code>Начало</code> или <code>Джентльмены</code>",
            "series": "например: <code>Во все тяжкие</code> или <code>Тьма</code>",
        }[cat]
        kb = types.InlineKeyboardMarkup().add(types.InlineKeyboardButton("❌ Отмена", callback_data="menu"))
        safe_edit(chat_id, call.message, f"✍️ Напиши название в чат ({examples}):", kb)


@bot.message_handler(content_types=["text"])
def on_text(msg):
    uid = msg.from_user.id
    st = USER_STATE.get(uid) or {}
    sim_cat = st.get("await_sim")
    if not sim_cat:
        bot.send_message(msg.chat.id, "Нажми /start или выбери категорию кнопками ниже 👇", reply_markup=kb_main())
        return

    query = msg.text.strip()
    st["await_sim"] = None
    wait = bot.send_message(msg.chat.id, f"🔎 Ищу похожие варианты на «{esc(query)}»...")
    banned = set(get_db(uid)["seen"])

    src_name, items = None, []
    if sim_cat == "game":
        src_name, items = find_similar_games(query, banned, 5)
    elif sim_cat == "anime":
        src_name, items = find_similar_shiki(query, banned, 5)
    else:
        src_name, items = find_similar_kp(query, sim_cat, banned, 5)

    try:
        bot.delete_message(msg.chat.id, wait.message_id)
    except Exception:
        pass

    if not items:
        kb = types.InlineKeyboardMarkup()
        kb.add(
            types.InlineKeyboardButton("🔁 Попробовать другое название", callback_data=f"sim_ask:{sim_cat}"),
            types.InlineKeyboardButton("🏠 В меню", callback_data="menu"),
        )
        bot.send_message(msg.chat.id, f"😔 Не нашёл похожих вариантов для «{esc(query)}». Проверь название или попробуй на английском (для игр).", reply_markup=kb)
        return

    st["cat"] = None
    send_batch_list(msg.chat.id, uid, items, f"🔎 <b>Похожее на «{esc(src_name or query)}»:</b>")


if __name__ == "__main__":
    print("Evening Picker Bot v3 started!", flush=True)
    bot.infinity_polling(timeout=20, long_polling_timeout=15)
