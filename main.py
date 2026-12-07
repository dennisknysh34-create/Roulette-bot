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
    raise RuntimeError("Не найден BOT_TOKEN в переменных окружения Bothost!")

bot = telebot.TeleBot(TOKEN, parse_mode="HTML")

STORAGE_FILE = "user_data.json"
CACHE = {}
CACHE_TTL = 6 * 3600  # 6 часов
USER_STATE = {}

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; EveningRouletteBot/1.0)"}


# ---------- Хранилище (избранное и скрытое) ----------

def load_storage():
    if os.path.exists(STORAGE_FILE):
        try:
            with open(STORAGE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_storage(data):
    try:
        with open(STORAGE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


STORAGE = load_storage()


def get_user_db(uid):
    key = str(uid)
    if key not in STORAGE:
        STORAGE[key] = {"seen": [], "favs": []}
    return STORAGE[key]


# ---------- Вспомогательные функции ----------

def cache_get(key):
    item = CACHE.get(key)
    if item and (time.time() - item["ts"] < CACHE_TTL):
        return item["val"]
    return None


def cache_set(key, val):
    CACHE[key] = {"ts": time.time(), "val": val}


def clean_html(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def trim_text(text, max_len=420):
    text = clean_html(text)
    if len(text) <= max_len:
        return text
    return text[: max_len - 3].rsplit(" ", 1)[0] + "..."


def translate_to_ru(text):
    text = trim_text(text, 550)
    if not text:
        return ""
    try:
        r = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "en", "tl": "ru", "dt": "t", "q": text},
            timeout=4,
        )
        if r.status_code == 200:
            parts = r.json()[0]
            return "".join(p[0] for p in parts if p and p[0])
    except Exception:
        pass
    return text


def esc(text):
    return html.escape(str(text or ""))


# ---------- Источник 1: ИГРЫ (SteamSpy + Steam Store) ----------

def fetch_steam_tag(tag):
    ck = f"steam_tag:{tag}"
    cached = cache_get(ck)
    if cached is not None:
        return cached
    r = requests.get(
        "https://steamspy.com/api.php",
        params={"request": "tag", "tag": tag},
        headers=HEADERS,
        timeout=12,
    )
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        cache_set(ck, data)
        return data
    return {}


def pick_game(filters, seen_ids):
    genre_tag = filters.get("genre", "Action")
    mode = filters.get("mode", "any")
    length = filters.get("length", "any")

    pool = fetch_steam_tag(genre_tag)
    if mode == "solo":
        mode_pool = fetch_steam_tag("Singleplayer")
        merged = {k: v for k, v in pool.items() if k in mode_pool}
        if len(merged) >= 15:
            pool = merged
    elif mode == "coop":
        mode_pool = fetch_steam_tag("Co-op")
        merged = {k: v for k, v in pool.items() if k in mode_pool}
        if len(merged) >= 10:
            pool = merged

    candidates = []
    for appid, info in pool.items():
        uid_key = f"game:{appid}"
        if uid_key in seen_ids:
            continue
        pos = info.get("positive", 0) or 0
        neg = info.get("negative", 0) or 0
        total = pos + neg
        if total < 300:
            continue
        ratio = pos / total
        if ratio < 0.78:
            continue

        mins = info.get("median_forever", 0) or info.get("average_forever", 0) or 0
        if length == "short" and not (30 <= mins <= 660):
            continue
        if length == "long" and mins <= 660:
            continue

        candidates.append((appid, ratio, mins))

    if not candidates:
        # Мягкий запасной фильтр, если комбинация слишком строгая
        for appid, info in pool.items():
            if f"game:{appid}" in seen_ids:
                continue
            pos = info.get("positive", 0) or 0
            neg = info.get("negative", 0) or 0
            if pos + neg >= 100 and (pos / max(1, pos + neg)) >= 0.72:
                candidates.append((appid, pos / max(1, pos + neg), info.get("median_forever", 0) or 0))

    random.shuffle(candidates)

    for appid, ratio, mins in candidates[:6]:
        try:
            r = requests.get(
                "https://store.steampowered.com/api/appdetails",
                params={"appids": appid, "l": "russian"},
                headers=HEADERS,
                timeout=8,
            )
            res = r.json().get(str(appid), {})
            if not res.get("success"):
                continue
            d = res["data"]
            title = d.get("name", "Без названия")
            desc = trim_text(d.get("short_description", ""), 420)
            date_str = d.get("release_date", {}).get("date", "")
            hours = round(mins / 60, 1) if mins > 0 else None
            time_label = f"~{hours} ч в среднем" if hours else "время не указано"
            pct = int(round(ratio * 100))

            return {
                "id": f"game:{appid}",
                "cat": "game",
                "title": title,
                "meta": f"🎮 Игра • ⭐ {pct}% в Steam • ⏱ {time_label}" + (f" • 📅 {date_str}" if date_str else ""),
                "desc": desc or "Описание отсутствует.",
                "image": d.get("header_image"),
                "url": f"https://store.steampowered.com/app/{appid}/",
                "url_label": "🎮 Открыть в Steam",
                "trailer_q": f"{title} game trailer",
            }
        except Exception:
            continue
    return None


# ---------- Источник 2: ФИЛЬМЫ (iTunes Store) ----------

MOVIE_GENRE_TERMS = {
    "action": ["боевик", "экшен", "шпион"],
    "comedy": ["комедия", "комедийный"],
    "thriller": ["триллер", "детектив", "расследование"],
    "scifi": ["фантастика", "космос", "будущее"],
    "drama": ["драма", "биография"],
    "horror": ["ужасы", "хоррор", "мистика"],
}


def fetch_movies(genre_key):
    ck = f"movies:{genre_key}"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    terms = MOVIE_GENRE_TERMS.get(genre_key, ["фильм"])
    items_by_id = {}
    for country in ("kz", "ru"):
        for term in terms:
            try:
                r = requests.get(
                    "https://itunes.apple.com/search",
                    params={
                        "term": term,
                        "country": country,
                        "media": "movie",
                        "entity": "movie",
                        "lang": "ru_ru",
                        "limit": 60,
                    },
                    headers=HEADERS,
                    timeout=10,
                )
                for m in r.json().get("results", []):
                    tid = m.get("trackId")
                    if tid and m.get("trackName") and (m.get("longDescription") or m.get("shortDescription")):
                        items_by_id[tid] = m
            except Exception:
                continue
        if len(items_by_id) >= 35:
            break

    res = list(items_by_id.values())
    if res:
        cache_set(ck, res)
    return res


def pick_movie(filters, seen_ids):
    genre_key = filters.get("genre", "thriller")
    length = filters.get("length", "any")
    movies = fetch_movies(genre_key)

    candidates = []
    for m in movies:
        mid = f"movie:{m['trackId']}"
        if mid in seen_ids:
            continue
        ms = m.get("trackTimeMillis", 0) or 0
        mins = ms // 60000
        if mins and mins < 65:
            continue
        if length == "short" and mins and mins > 108:
            continue
        candidates.append(m)

    if not candidates:
        candidates = [m for m in movies if f"movie:{m['trackId']}" not in seen_ids]
    if not candidates:
        return None

    m = random.choice(candidates)
    title = m.get("trackName", "Без названия")
    year = (m.get("releaseDate") or "")[:4]
    mins = (m.get("trackTimeMillis", 0) or 0) // 60000
    genre = m.get("primaryGenreName", "Кино")
    desc = trim_text(m.get("longDescription") or m.get("shortDescription") or "", 450)
    poster = (m.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")

    meta_parts = [f"🎬 {genre}"]
    if year:
        meta_parts.append(f"📅 {year}")
    if mins:
        meta_parts.append(f"⏱ {mins} мин")

    kp_url = f"https://www.kinopoisk.ru/index.php?kp_query={quote_plus(title + ' ' + year)}"
    return {
        "id": f"movie:{m['trackId']}",
        "cat": "movie",
        "title": f"{title}" + (f" ({year})" if year else ""),
        "meta": " • ".join(meta_parts),
        "desc": desc,
        "image": poster or None,
        "url": kp_url,
        "url_label": "🔍 Найти на Кинопоиске",
        "trailer_q": f"{title} {year} трейлер русский",
    }


# ---------- Источник 3: СЕРИАЛЫ (TVMaze) ----------

SERIES_GENRE_MAP = {
    "thriller": {"Thriller", "Mystery", "Crime"},
    "scifi": {"Science-Fiction", "Fantasy", "Supernatural"},
    "comedy": {"Comedy"},
    "drama": {"Drama"},
    "action": {"Action", "Adventure"},
}


def fetch_series_catalog():
    ck = "tvmaze_catalog"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    shows = []
    for page in (0, 1, 2):
        try:
            r = requests.get(f"https://api.tvmaze.com/shows?page={page}", headers=HEADERS, timeout=10)
            if r.status_code == 200:
                shows.extend(r.json())
        except Exception:
            continue
    if shows:
        cache_set(ck, shows)
    return shows


def pick_series(filters, seen_ids):
    genre_key = filters.get("genre", "thriller")
    status = filters.get("status", "any")
    target_genres = SERIES_GENRE_MAP.get(genre_key, set())
    shows = fetch_series_catalog()

    candidates = []
    for s in shows:
        sid = f"series:{s.get('id')}"
        if sid in seen_ids:
            continue
        rating = (s.get("rating") or {}).get("average") or 0
        if rating < 7.5:
            continue
        s_genres = set(s.get("genres") or [])
        if target_genres and not (s_genres & target_genres):
            continue
        if status == "ended" and s.get("status") != "Ended":
            continue
        candidates.append(s)

    if not candidates:
        return None

    s = random.choice(candidates)
    title = s.get("name", "Без названия")
    year = (s.get("premiered") or "")[:4]
    rating = (s.get("rating") or {}).get("average")
    runtime = s.get("averageRuntime") or s.get("runtime")
    st_text = "Завершён" if s.get("status") == "Ended" else "Выходит"
    img = (s.get("image") or {}).get("original") or (s.get("image") or {}).get("medium")
    desc = translate_to_ru(s.get("summary") or "")

    meta_parts = ["📺 Сериал"]
    if rating:
        meta_parts.append(f"⭐ {rating}")
    if year:
        meta_parts.append(f"📅 {year}")
    if runtime:
        meta_parts.append(f"⏱ ~{runtime} мин/серия")
    meta_parts.append(st_text)

    kp_url = f"https://www.kinopoisk.ru/index.php?kp_query={quote_plus(title + ' сериал')}"
    return {
        "id": f"series:{s['id']}",
        "cat": "series",
        "title": title,
        "meta": " • ".join(meta_parts),
        "desc": desc or "Описание отсутствует.",
        "image": img,
        "url": kp_url,
        "url_label": "🔍 Найти на Кинопоиске",
        "trailer_q": f"{title} сериал трейлер русский",
    }


# ---------- Источник 4: АНИМЕ (Jikan / MyAnimeList) ----------

ANIME_GENRE_IDS = {
    "action": "1",
    "fantasy": "10",
    "scifi": "24",
    "thriller": "7",
    "comedy": "4",
    "drama": "8",
}


def fetch_anime(genre_key, fmt):
    ck = f"anime:{genre_key}:{fmt}"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    results = []
    gid = ANIME_GENRE_IDS.get(genre_key, "1")
    for page in (1, 2):
        params = {
            "genres": gid,
            "min_score": 7.5,
            "order_by": "members",
            "sort": "desc",
            "sfw": "true",
            "limit": 25,
            "page": page,
        }
        if fmt == "movie":
            params["type"] = "movie"
        elif fmt == "short":
            params["type"] = "tv"

        try:
            r = requests.get("https://api.jikan.moe/v4/anime", params=params, headers=HEADERS, timeout=10)
            if r.status_code == 200:
                data = r.json().get("data", [])
                results.extend(data)
                if len(data) < 25:
                    break
            time.sleep(0.4)
        except Exception:
            break

    if results:
        cache_set(ck, results)
    return results


def pick_anime(filters, seen_ids):
    genre_key = filters.get("genre", "action")
    fmt = filters.get("fmt", "any")
    items = fetch_anime(genre_key, fmt)

    candidates = []
    for a in items:
        aid = f"anime:{a.get('mal_id')}"
        if aid in seen_ids:
            continue
        eps = a.get("episodes")
        if fmt == "short" and eps and not (6 <= eps <= 26):
            continue
        candidates.append(a)

    if not candidates:
        candidates = [a for a in items if f"anime:{a.get('mal_id')}" not in seen_ids]
    if not candidates:
        return None

    a = random.choice(candidates)
    title = a.get("title_english") or a.get("title") or "Без названия"
    orig_title = a.get("title") or ""
    score = a.get("score")
    eps = a.get("episodes")
    year = a.get("year") or (a.get("aired") or {}).get("prop", {}).get("from", {}).get("year")
    img = (a.get("images") or {}).get("jpg", {}).get("large_image_url")
    desc = translate_to_ru(a.get("synopsis") or "")

    meta_parts = ["⛩ Аниме"]
    if score:
        meta_parts.append(f"⭐ {score}")
    if year:
        meta_parts.append(f"📅 {year}")
    if eps:
        meta_parts.append(f"🎞 {eps} сер." if eps > 1 else "🎬 Полнометражка")

    display_title = title if (not orig_title or orig_title == title) else f"{title} ({orig_title})"
    return {
        "id": f"anime:{a['mal_id']}",
        "cat": "anime",
        "title": display_title,
        "meta": " • ".join(meta_parts),
        "desc": desc or "Описание отсутствует.",
        "image": img,
        "url": a.get("url") or f"https://shikimori.one/animes?search={quote_plus(title)}",
        "url_label": "⛩ Открыть на MyAnimeList",
        "trailer_q": f"{title} anime trailer",
    }


# ---------- Клавиатуры ----------

def kb_main():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🎮 Игры", callback_data="cat:game"),
        types.InlineKeyboardButton("🎬 Фильмы", callback_data="cat:movie"),
        types.InlineKeyboardButton("📺 Сериалы", callback_data="cat:series"),
        types.InlineKeyboardButton("⛩ Аниме", callback_data="cat:anime"),
    )
    kb.add(types.InlineKeyboardButton("🎲 Полный рандом", callback_data="rnd"))
    kb.add(types.InlineKeyboardButton("⭐ Избранное", callback_data="favs"))
    return kb


def kb_game_mode():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("👤 Одиночная", callback_data="gm:solo"),
        types.InlineKeyboardButton("👥 Кооп / Онлайн", callback_data="gm:coop"),
    )
    kb.add(types.InlineKeyboardButton("🎲 Неважно", callback_data="gm:any"))
    kb.add(types.InlineKeyboardButton("🔙 Меню", callback_data="menu"))
    return kb


def kb_game_genre():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("⚡ Экшен", callback_data="gg:Action"),
        types.InlineKeyboardButton("🗺 RPG / Приключения", callback_data="gg:RPG"),
        types.InlineKeyboardButton("🧠 Стратегия", callback_data="gg:Strategy"),
        types.InlineKeyboardButton("👻 Хоррор", callback_data="gg:Horror"),
        types.InlineKeyboardButton("💎 Инди / Чилл", callback_data="gg:Indie"),
    )
    kb.add(types.InlineKeyboardButton("🔙 Меню", callback_data="menu"))
    return kb


def kb_game_length():
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(
        types.InlineKeyboardButton("⏱ До 10 часов (на пару вечеров)", callback_data="gl:short"),
        types.InlineKeyboardButton("🔥 10+ часов (залипнуть надолго)", callback_data="gl:long"),
        types.InlineKeyboardButton("🎲 Любая длительность", callback_data="gl:any"),
        types.InlineKeyboardButton("🔙 Меню", callback_data="menu"),
    )
    return kb


def kb_movie_genre():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("⚡ Боевик", callback_data="mg:action"),
        types.InlineKeyboardButton("😂 Комедия", callback_data="mg:comedy"),
        types.InlineKeyboardButton("🕵️ Триллер / Детектив", callback_data="mg:thriller"),
        types.InlineKeyboardButton("🚀 Фантастика", callback_data="mg:scifi"),
        types.InlineKeyboardButton("🎭 Драма", callback_data="mg:drama"),
        types.InlineKeyboardButton("👻 Ужасы", callback_data="mg:horror"),
    )
    kb.add(types.InlineKeyboardButton("🔙 Меню", callback_data="menu"))
    return kb


def kb_movie_length():
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(
        types.InlineKeyboardButton("⏱ Короткий (до 1 ч 45 мин)", callback_data="ml:short"),
        types.InlineKeyboardButton("🌙 Любой хронометраж", callback_data="ml:any"),
        types.InlineKeyboardButton("🔙 Меню", callback_data="menu"),
    )
    return kb


def kb_series_genre():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🕵️ Триллер / Детектив", callback_data="sg:thriller"),
        types.InlineKeyboardButton("🚀 Фантастика / Фэнтези", callback_data="sg:scifi"),
        types.InlineKeyboardButton("😂 Комедия", callback_data="sg:comedy"),
        types.InlineKeyboardButton("🎭 Драма", callback_data="sg:drama"),
        types.InlineKeyboardButton("⚡ Боевик / Приключения", callback_data="sg:action"),
    )
    kb.add(types.InlineKeyboardButton("🔙 Меню", callback_data="menu"))
    return kb


def kb_series_status():
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(
        types.InlineKeyboardButton("✅ Завершён (можно глянуть целиком)", callback_data="ss:ended"),
        types.InlineKeyboardButton("📺 Любой статус", callback_data="ss:any"),
        types.InlineKeyboardButton("🔙 Меню", callback_data="menu"),
    )
    return kb


def kb_anime_genre():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("⚡ Экшен", callback_data="ag:action"),
        types.InlineKeyboardButton("🧙 Фэнтези", callback_data="ag:fantasy"),
        types.InlineKeyboardButton("🚀 Фантастика", callback_data="ag:scifi"),
        types.InlineKeyboardButton("🕵️ Детектив / Триллер", callback_data="ag:thriller"),
        types.InlineKeyboardButton("😂 Комедия", callback_data="ag:comedy"),
        types.InlineKeyboardButton("🎭 Драма", callback_data="ag:drama"),
    )
    kb.add(types.InlineKeyboardButton("🔙 Меню", callback_data="menu"))
    return kb


def kb_anime_fmt():
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(
        types.InlineKeyboardButton("🎬 Полнометражка на один вечер", callback_data="af:movie"),
        types.InlineKeyboardButton("⏱ Короткий сериал (до 26 серий)", callback_data="af:short"),
        types.InlineKeyboardButton("🎲 Любой формат", callback_data="af:any"),
        types.InlineKeyboardButton("🔙 Меню", callback_data="menu"),
    )
    return kb


def kb_card(item, is_fav):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🔄 Ещё вариант", callback_data="roll"),
        types.InlineKeyboardButton(
            "⭐ Убрать из избранного" if is_fav else "⭐ В избранное",
            callback_data="fav_toggle",
        ),
    )
    kb.add(
        types.InlineKeyboardButton("🚫 Больше не показывать", callback_data="ban"),
        types.InlineKeyboardButton("🔙 Сменить фильтры", callback_data="menu"),
    )
    yt_url = f"https://www.youtube.com/results?search_query={quote_plus(item['trailer_q'])}"
    kb.add(
        types.InlineKeyboardButton("▶️ Трейлер", url=yt_url),
        types.InlineKeyboardButton(item["url_label"], url=item["url"]),
    )
    return kb


# ---------- Отправка карточки ----------

def run_roulette(chat_id, uid, status_msg_id=None):
    st = USER_STATE.get(uid)
    if not st:
        bot.send_message(chat_id, "Выбери категорию:", reply_markup=kb_main())
        return

    wait_msg = None
    if status_msg_id:
        try:
            bot.edit_message_text("🎲 Кручу рулетку и отсеиваю мусор...", chat_id, status_msg_id)
            wait_msg = status_msg_id
        except Exception:
            pass
    if not wait_msg:
        m = bot.send_message(chat_id, "🎲 Кручу рулетку и отсеиваю мусор...")
        wait_msg = m.message_id

    db = get_user_db(uid)
    seen = set(db["seen"])
    cat = st["cat"]
    filters = st.get("filters", {})

    item = None
    try:
        if cat == "game":
            item = pick_game(filters, seen)
        elif cat == "movie":
            item = pick_movie(filters, seen)
        elif cat == "series":
            item = pick_series(filters, seen)
        elif cat == "anime":
            item = pick_anime(filters, seen)
    except Exception:
        item = None

    try:
        bot.delete_message(chat_id, wait_msg)
    except Exception:
        pass

    if not item:
        bot.send_message(
            chat_id,
            "😔 По таким фильтрам варианты закончились или база временно не ответила. Попробуй ослабить фильтр или крутануть другую категорию.",
            reply_markup=kb_main(),
        )
        return

    st["last_item"] = item
    is_fav = any(f["id"] == item["id"] for f in db["favs"])

    caption = f"<b>{esc(item['title'])}</b>\n<i>{esc(item['meta'])}</i>\n\n{esc(item['desc'])}"
    if len(caption) > 1000:
        caption = caption[:997] + "..."

    markup = kb_card(item, is_fav)
    if item.get("image"):
        try:
            bot.send_photo(chat_id, item["image"], caption=caption, reply_markup=markup)
            return
        except Exception:
            pass
    bot.send_message(chat_id, caption, reply_markup=markup, disable_web_page_preview=False)


# ---------- Обработчики команд и кнопок ----------

@bot.message_handler(commands=["start", "menu"])
def cmd_start(msg):
    bot.send_message(
        msg.chat.id,
        "🎲 <b>Вечерняя рулетка</b>\n\nВыбирай, во что залипнуть сегодня — я подтяну живые варианты из баз Steam, кино, сериалов и аниме с высоким рейтингом.",
        reply_markup=kb_main(),
    )


@bot.message_handler(commands=["fav"])
def cmd_fav(msg):
    show_favs(msg.chat.id, msg.from_user.id)


def show_favs(chat_id, uid):
    db = get_user_db(uid)
    favs = db["favs"]
    if not favs:
        bot.send_message(chat_id, "⭐ Избранное пока пустое. Нажми «В избранное» на любой карточке, чтобы сохранить её на потом.", reply_markup=kb_main())
        return
    lines = ["⭐ <b>Твоё избранное:</b>\n"]
    kb = types.InlineKeyboardMarkup(row_width=1)
    for i, f in enumerate(favs, 1):
        lines.append(f"{i}. <a href=\"{esc(f['url'])}\">{esc(f['title'])}</a>")
    kb.add(
        types.InlineKeyboardButton("🗑 Очистить избранное", callback_data="favs_clear"),
        types.InlineKeyboardButton("🔙 В меню", callback_data="menu"),
    )
    bot.send_message(chat_id, "\n".join(lines), reply_markup=kb, disable_web_page_preview=True)


@bot.callback_query_handler(func=lambda c: True)
def on_callback(call):
    uid = call.from_user.id
    chat_id = call.message.chat.id
    msg_id = call.message.message_id
    data = call.data

    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass

    if data == "menu":
        try:
            bot.edit_message_text("🎲 Выбери категорию на вечер:", chat_id, msg_id, reply_markup=kb_main())
        except Exception:
            bot.send_message(chat_id, "🎲 Выбери категорию на вечер:", reply_markup=kb_main())
        return

    if data == "favs":
        show_favs(chat_id, uid)
        return

    if data == "favs_clear":
        db = get_user_db(uid)
        db["favs"] = []
        save_storage(STORAGE)
        bot.send_message(chat_id, "🗑 Избранное очищено.", reply_markup=kb_main())
        return

    if data == "rnd":
        cat = random.choice(["game", "movie", "series", "anime"])
        if cat == "game":
            flt = {"mode": "any", "genre": random.choice(["Action", "RPG", "Strategy", "Horror", "Indie"]), "length": "any"}
        elif cat == "movie":
            flt = {"genre": random.choice(list(MOVIE_GENRE_TERMS.keys())), "length": "any"}
        elif cat == "series":
            flt = {"genre": random.choice(list(SERIES_GENRE_MAP.keys())), "status": "any"}
        else:
            flt = {"genre": random.choice(list(ANIME_GENRE_IDS.keys())), "fmt": "any"}
        USER_STATE[uid] = {"cat": cat, "filters": flt}
        run_roulette(chat_id, uid, msg_id)
        return

    if data.startswith("cat:"):
        cat = data.split(":", 1)[1]
        USER_STATE[uid] = {"cat": cat, "filters": {}}
        if cat == "game":
            bot.edit_message_text("🎮 Выбери режим игры:", chat_id, msg_id, reply_markup=kb_game_mode())
        elif cat == "movie":
            bot.edit_message_text("🎬 Какой жанр фильма хочется?", chat_id, msg_id, reply_markup=kb_movie_genre())
        elif cat == "series":
            bot.edit_message_text("📺 Какой жанр сериала ищем?", chat_id, msg_id, reply_markup=kb_series_genre())
        elif cat == "anime":
            bot.edit_message_text("⛩ Какой жанр аниме ищем?", chat_id, msg_id, reply_markup=kb_anime_genre())
        return

    st = USER_STATE.setdefault(uid, {"cat": "movie", "filters": {}})

    # Фильтры игр
    if data.startswith("gm:"):
        st["filters"]["mode"] = data.split(":", 1)[1]
        bot.edit_message_text("🎮 Выбери жанр:", chat_id, msg_id, reply_markup=kb_game_genre())
    elif data.startswith("gg:"):
        st["filters"]["genre"] = data.split(":", 1)[1]
        bot.edit_message_text("⏱ Сколько времени готов заложить?", chat_id, msg_id, reply_markup=kb_game_length())
    elif data.startswith("gl:"):
        st["filters"]["length"] = data.split(":", 1)[1]
        run_roulette(chat_id, uid, msg_id)

    # Фильтры фильмов
    elif data.startswith("mg:"):
        st["filters"]["genre"] = data.split(":", 1)[1]
        bot.edit_message_text("⏱ Ограничим хронометраж?", chat_id, msg_id, reply_markup=kb_movie_length())
    elif data.startswith("ml:"):
        st["filters"]["length"] = data.split(":", 1)[1]
        run_roulette(chat_id, uid, msg_id)

    # Фильтры сериалов
    elif data.startswith("sg:"):
        st["filters"]["genre"] = data.split(":", 1)[1]
        bot.edit_message_text("📺 Только завершённые или любые?", chat_id, msg_id, reply_markup=kb_series_status())
    elif data.startswith("ss:"):
        st["filters"]["status"] = data.split(":", 1)[1]
        run_roulette(chat_id, uid, msg_id)

    # Фильтры аниме
    elif data.startswith("ag:"):
        st["filters"]["genre"] = data.split(":", 1)[1]
        bot.edit_message_text("🎞 Какой формат аниме?", chat_id, msg_id, reply_markup=kb_anime_fmt())
    elif data.startswith("af:"):
        st["filters"]["fmt"] = data.split(":", 1)[1]
        run_roulette(chat_id, uid, msg_id)

    # Действия с карточкой
    elif data == "roll":
        run_roulette(chat_id, uid)

    elif data == "ban":
        item = st.get("last_item")
        if item:
            db = get_user_db(uid)
            if item["id"] not in db["seen"]:
                db["seen"].append(item["id"])
                save_storage(STORAGE)
        run_roulette(chat_id, uid)

    elif data == "fav_toggle":
        item = st.get("last_item")
        if not item:
            return
        db = get_user_db(uid)
        exists = next((f for f in db["favs"] if f["id"] == item["id"]), None)
        if exists:
            db["favs"] = [f for f in db["favs"] if f["id"] != item["id"]]
            is_fav = False
        else:
            db["favs"].append({"id": item["id"], "title": item["title"], "url": item["url"]})
            is_fav = True
        save_storage(STORAGE)
        try:
            bot.edit_message_reply_markup(chat_id, msg_id, reply_markup=kb_card(item, is_fav))
        except Exception:
            pass


if __name__ == "__main__":
    print("Evening Roulette Bot started!")
    bot.infinity_polling(timeout=20, long_polling_timeout=15)
