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

bot = telebot.TeleBot(TOKEN, parse_mode="HTML")

DATA_DIR = os.environ.get("DATA_DIR", ".")
os.makedirs(DATA_DIR, exist_ok=True)
STORAGE_FILE = os.path.join(DATA_DIR, "user_data.json")

CACHE = {}
CACHE_TTL = 6 * 3600
USER_STATE = {}
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) RouletteBot/2.0"}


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


def trim(text, limit=430):
    text = clean_html(text)
    if len(text) <= limit:
        return text
    return text[: limit - 3].rsplit(" ", 1)[0] + "..."


def esc(text):
    return html.escape(str(text or ""))


def translate_ru(text):
    text = trim(text, 550)
    if not text:
        return ""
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


# ---------- Справочники жанров и фильтров ----------

GAME_GENRES = {
    "idle": ("📈 Инкременталки / Кликеры", ["Idler", "Clicker"]),
    "jobsim": ("🏭 Симуляторы работы / Авто", ["Automation", "Management", "Life Sim"]),
    "roguelike": ("🎲 Рогалики", ["Roguelike", "Roguelite"]),
    "survival": ("🏕 Выживание / Крафт", ["Survival", "Crafting"]),
    "story": ("📖 Сюжетные / RPG", ["Story Rich", "RPG"]),
    "action": ("⚡ Экшен / Шутеры", ["Action", "Shooter"]),
    "strategy": ("🧠 Стратегии / Песочница", ["Strategy", "Sandbox"]),
    "horror": ("👻 Хоррор", ["Horror"]),
    "chill": ("💎 Инди / Чилл", ["Relaxing", "Cozy", "Indie"]),
    "puzzle": ("🧩 Головоломки", ["Puzzle"]),
}

MOVIE_GENRES = {
    "thriller": ("🕵️ Триллер / Детектив", ["thriller", "mystery", "detective", "crime"], {"Thriller", "Drama", "Action & Adventure"}),
    "comedy": ("😂 Комедия", ["comedy", "funny", "hilarious"], {"Comedy"}),
    "action": ("⚡ Боевик", ["action", "heist", "spy", "assassin"], {"Action & Adventure"}),
    "scifi": ("🚀 Фантастика", ["sci-fi", "space", "future", "alien"], {"Sci-Fi & Fantasy"}),
    "fantasy": ("🧙 Фэнтези / Приключения", ["fantasy", "adventure", "magic"], {"Sci-Fi & Fantasy", "Action & Adventure"}),
    "drama": ("🎭 Драма", ["drama", "biography", "true story"], {"Drama"}),
    "horror": ("👻 Ужасы", ["horror", "haunted", "slasher", "monster"], {"Horror"}),
    "anim": ("🎨 Мультфильмы", ["pixar", "dreamworks", "animated", "animation"], {"Kids & Family", "Animation", "Comedy"}),
}

SERIES_GENRES = {
    "thriller": ("🕵️ Триллер / Детектив", {"Thriller", "Mystery", "Crime"}),
    "scifi": ("🚀 Фантастика / Фэнтези", {"Science-Fiction", "Fantasy", "Supernatural"}),
    "comedy": ("😂 Комедия", {"Comedy"}),
    "drama": ("🎭 Драма", {"Drama"}),
    "action": ("⚡ Боевик / Приключения", {"Action", "Adventure"}),
    "horror": ("👻 Хоррор", {"Horror"}),
}

ANIME_GENRES = {
    "Action": ("⚡ Экшен", "Action"),
    "Fantasy": ("🧙 Фэнтези", "Fantasy"),
    "Sci-Fi": ("🚀 Фантастика", "Sci-Fi"),
    "Mystery": ("🕵️ Детектив / Триллер", "Mystery"),
    "Comedy": ("😂 Комедия", "Comedy"),
    "Drama": ("🎭 Драма", "Drama"),
    "Slice of Life": ("☕ Повседневность / Чилл", "Slice of Life"),
    "Psychological": ("🧠 Психология", "Psychological"),
}

LABELS = {
    "mode": {"any": "Любой", "solo": "Одиночная", "coop": "Кооп / Онлайн"},
    "g_len": {"any": "Любая", "short": "До 10 ч", "long": "10+ ч"},
    "m_len": {"any": "Любой", "short": "До 1ч 45м"},
    "era": {"any": "Любая", "new": "2020+", "mid": "2010–2019", "old": "Классика (<2010)"},
    "status": {"any": "Любой", "ended": "Завершён целиком"},
    "fmt": {"any": "Любой", "movie": "Полнометражка", "short": "Короткий (≤26 сер.)"},
    "qual": {"hits": "💎 Только хиты", "gems": "🔍 Скрытые жемчужины"},
}

CYCLES = {
    "mode": ["any", "solo", "coop"],
    "g_len": ["any", "short", "long"],
    "m_len": ["any", "short"],
    "era": ["any", "new", "mid", "old"],
    "status": ["any", "ended"],
    "fmt": ["any", "movie", "short"],
    "qual": ["hits", "gems"],
}


def default_filters(cat):
    if cat == "game":
        return {"genre": "idle", "mode": "any", "g_len": "any", "qual": "hits"}
    if cat == "movie":
        return {"genre": "thriller", "era": "any", "m_len": "any"}
    if cat == "series":
        return {"genre": "thriller", "era": "any", "status": "any", "qual": "hits"}
    return {"genre": "Action", "era": "any", "fmt": "any", "qual": "hits"}


# ---------- ИСТОЧНИК 1: ИГРЫ (SteamSpy + Steam Store) ----------

GENERIC_STEAM_TAGS = {
    "Singleplayer", "Multiplayer", "Indie", "2D", "3D", "Great Soundtrack",
    "Atmospheric", "Colorful", "Stylized", "Cute", "Controller",
    "Steam Achievements", "Early Access", "Free to Play", "Casual", "Adventure",
}


def fetch_steam_tag(tag):
    ck = f"steam_tag:{tag}"
    cached = cache_get(ck)
    if cached is not None:
        return cached
    try:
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
    except Exception as e:
        print(f"SteamSpy error ({tag}): {e}", flush=True)
    return {}


def get_game_batch(flt, seen, limit=5):
    tags = GAME_GENRES.get(flt["genre"], GAME_GENRES["idle"])[1]
    pool = {}
    for t in tags:
        pool.update(fetch_steam_tag(t))

    mode = flt.get("mode", "any")
    if mode == "solo":
        mp = fetch_steam_tag("Singleplayer")
        sub = {k: v for k, v in pool.items() if k in mp}
        if len(sub) >= 12:
            pool = sub
    elif mode == "coop":
        mp = fetch_steam_tag("Co-op")
        sub = {k: v for k, v in pool.items() if k in mp}
        if len(sub) >= 10:
            pool = sub

    qual = flt.get("qual", "hits")
    g_len = flt.get("g_len", "any")
    is_niche = flt["genre"] in ("idle", "jobsim", "puzzle", "chill")

    cands = []
    for appid, info in pool.items():
        if f"game:{appid}" in seen:
            continue
        pos = info.get("positive", 0) or 0
        neg = info.get("negative", 0) or 0
        total = pos + neg
        if total < 40:
            continue
        ratio = pos / total

        if qual == "hits":
            min_total = 180 if is_niche else 450
            min_ratio = 0.85 if is_niche else 0.87
            if total < min_total or ratio < min_ratio:
                continue
        else:
            if not (40 <= total <= 6000) or ratio < 0.78:
                continue

        mins = info.get("median_forever", 0) or info.get("average_forever", 0) or 0
        if g_len == "short" and not (25 <= mins <= 660):
            continue
        if g_len == "long" and mins <= 660:
            continue

        cands.append((appid, info.get("name", "Игра"), ratio, mins))

    if len(cands) < limit:
        for appid, info in pool.items():
            if f"game:{appid}" in seen or any(c[0] == appid for c in cands):
                continue
            pos = info.get("positive", 0) or 0
            neg = info.get("negative", 0) or 0
            total = pos + neg
            if total >= 60 and (pos / total) >= 0.75:
                mins = info.get("median_forever", 0) or 0
                cands.append((appid, info.get("name", "Игра"), pos / total, mins))

    random.shuffle(cands)
    items = []
    for appid, name, ratio, mins in cands[:limit]:
        hrs = round(mins / 60, 1) if mins > 0 else None
        pct = int(round(ratio * 100))
        short_meta = f"⭐ {pct}%" + (f" • ~{hrs} ч" if hrs else "")
        items.append({
            "id": f"game:{appid}",
            "cat": "game",
            "appid": str(appid),
            "title": name,
            "short_meta": short_meta,
            "pct": pct,
            "hrs": hrs,
            "url": f"https://store.steampowered.com/app/{appid}/",
            "url_label": "🎮 Открыть в Steam",
            "trailer_q": f"{name} game trailer",
            "hydrated": False,
        })
    return items


def hydrate_game(item):
    if item.get("hydrated"):
        return item
    appid = item["appid"]
    try:
        r = requests.get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": appid, "l": "russian"},
            headers=HEADERS,
            timeout=8,
        )
        res = r.json().get(appid, {})
        if res.get("success"):
            d = res["data"]
            item["title"] = d.get("name") or item["title"]
            item["desc"] = trim(d.get("short_description", ""), 430) or "Описание отсутствует."
            item["image"] = d.get("header_image")
            date_str = d.get("release_date", {}).get("date", "")
            hrs = item.get("hrs")
            time_lbl = f"~{hrs} ч в среднем" if hrs else "время не указано"
            item["meta"] = f"🎮 Игра • ⭐ {item['pct']}% в Steam • ⏱ {time_lbl}" + (f" • 📅 {date_str}" if date_str else "")
            item["hydrated"] = True
            return item
    except Exception as e:
        print(f"Steam store error ({appid}): {e}", flush=True)

    item["desc"] = "Не удалось загрузить подробное описание, но страницу игры можно открыть напрямую в Steam."
    item["meta"] = f"🎮 Игра • {item['short_meta']}"
    item["hydrated"] = True
    return item


def find_similar_games(query, seen, limit=5):
    try:
        items_found = []
        for lang in ("russian", "english"):
            r = requests.get(
                "https://store.steampowered.com/api/storesearch/",
                params={"term": query, "l": lang, "cc": "us"},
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

        r2 = requests.get(
            "https://steamspy.com/api.php",
            params={"request": "appdetails", "appid": src_id},
            headers=HEADERS,
            timeout=10,
        )
        tags_dict = r2.json().get("tags", {})
        if not isinstance(tags_dict, dict) or not tags_dict:
            return src_name, []

        sorted_tags = sorted(tags_dict.keys(), key=lambda t: tags_dict[t], reverse=True)
        specific = [t for t in sorted_tags if t not in GENERIC_STEAM_TAGS][:3]
        if not specific:
            specific = sorted_tags[:2]

        scores = {}
        meta_map = {}
        for idx, t in enumerate(specific[:2]):
            weight = 3 if idx == 0 else 2
            pool = fetch_steam_tag(t)
            for appid, info in pool.items():
                if str(appid) == src_id or f"game:{appid}" in seen:
                    continue
                pos = info.get("positive", 0) or 0
                neg = info.get("negative", 0) or 0
                total = pos + neg
                if total < 80:
                    continue
                ratio = pos / total
                if ratio < 0.78:
                    continue
                scores[appid] = scores.get(appid, 0) + weight + ratio
                meta_map[appid] = (info.get("name", "Игра"), ratio, info.get("median_forever", 0) or 0)

        ranked = sorted(scores.keys(), key=lambda k: scores[k], reverse=True)[:25]
        random.shuffle(ranked[:12])
        res = []
        for appid in ranked[:limit]:
            name, ratio, mins = meta_map[appid]
            hrs = round(mins / 60, 1) if mins > 0 else None
            pct = int(round(ratio * 100))
            res.append({
                "id": f"game:{appid}",
                "cat": "game",
                "appid": str(appid),
                "title": name,
                "short_meta": f"⭐ {pct}%" + (f" • ~{hrs} ч" if hrs else ""),
                "pct": pct,
                "hrs": hrs,
                "url": f"https://store.steampowered.com/app/{appid}/",
                "url_label": "🎮 Открыть в Steam",
                "trailer_q": f"{name} game trailer",
                "hydrated": False,
            })
        return src_name, res
    except Exception as e:
        print(f"Similar game error: {e}", flush=True)
        return None, []


# ---------- ИСТОЧНИК 2: ФИЛЬМЫ (iTunes Global + автоперевод) ----------

def fetch_movies_us(genre_key):
    ck = f"movies_us:{genre_key}"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    _, terms, allowed_genres = MOVIE_GENRES.get(genre_key, MOVIE_GENRES["thriller"])
    by_id = {}
    for term in terms:
        try:
            r = requests.get(
                "https://itunes.apple.com/search",
                params={"term": term, "country": "us", "media": "movie", "entity": "movie", "limit": 60},
                headers=HEADERS,
                timeout=10,
            )
            for m in r.json().get("results", []):
                tid = m.get("trackId")
                if tid and m.get("trackName") and (m.get("longDescription") or m.get("shortDescription")):
                    by_id[tid] = m
        except Exception as e:
            print(f"iTunes error ({term}): {e}", flush=True)

    all_movies = list(by_id.values())
    filtered = [m for m in all_movies if m.get("primaryGenreName") in allowed_genres]
    res = filtered if len(filtered) >= 15 else all_movies
    if res:
        cache_set(ck, res)
    return res


def match_era(year_int, era):
    if not year_int or era == "any":
        return True
    if era == "new":
        return year_int >= 2020
    if era == "mid":
        return 2010 <= year_int <= 2019
    if era == "old":
        return year_int < 2010
    return True


def make_movie_item(m):
    title = m.get("trackName", "Без названия")
    year_s = (m.get("releaseDate") or "")[:4]
    mins = (m.get("trackTimeMillis", 0) or 0) // 60000
    poster = (m.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
    short_parts = []
    if year_s:
        short_parts.append(year_s)
    if mins:
        short_parts.append(f"{mins} мин")
    kp_url = f"https://www.kinopoisk.ru/index.php?kp_query={quote_plus(title + ' ' + year_s)}"
    return {
        "id": f"movie:{m['trackId']}",
        "cat": "movie",
        "title": f"{title}" + (f" ({year_s})" if year_s else ""),
        "short_meta": " • ".join(short_parts) or "Фильм",
        "raw_desc": m.get("longDescription") or m.get("shortDescription") or "",
        "meta": f"🎬 {m.get('primaryGenreName', 'Кино')}" + (f" • 📅 {year_s}" if year_s else "") + (f" • ⏱ {mins} мин" if mins else ""),
        "image": poster or None,
        "url": kp_url,
        "url_label": "🔍 Найти на Кинопоиске",
        "trailer_q": f"{title} {year_s} трейлер русский",
        "hydrated": False,
    }


def get_movie_batch(flt, seen, limit=5):
    movies = fetch_movies_us(flt["genre"])
    era = flt.get("era", "any")
    m_len = flt.get("m_len", "any")

    cands = []
    for m in movies:
        if f"movie:{m['trackId']}" in seen:
            continue
        mins = (m.get("trackTimeMillis", 0) or 0) // 60000
        if mins and mins < 65:
            continue
        if m_len == "short" and mins and mins > 108:
            continue
        yr = int(m["releaseDate"][:4]) if (m.get("releaseDate") or "")[:4].isdigit() else 0
        if not match_era(yr, era):
            continue
        cands.append(m)

    if len(cands) < limit:
        cands = [m for m in movies if f"movie:{m['trackId']}" not in seen]

    random.shuffle(cands)
    return [make_movie_item(m) for m in cands[:limit]]


def find_similar_movies(query, seen, limit=5):
    try:
        r = requests.get(
            "https://itunes.apple.com/search",
            params={"term": query, "country": "us", "media": "movie", "entity": "movie", "limit": 5},
            headers=HEADERS,
            timeout=8,
        )
        res = r.json().get("results", [])
        if not res:
            return None, []
        src = res[0]
        src_name = src.get("trackName", query)
        src_id = src.get("trackId")
        genre = src.get("primaryGenreName", "Action")
        director = src.get("artistName", "")

        pool = {}
        for term in (director, genre):
            if not term:
                continue
            r2 = requests.get(
                "https://itunes.apple.com/search",
                params={"term": term, "country": "us", "media": "movie", "entity": "movie", "limit": 40},
                headers=HEADERS,
                timeout=8,
            )
            for m in r2.json().get("results", []):
                tid = m.get("trackId")
                if tid and tid != src_id and f"movie:{tid}" not in seen and m.get("longDescription"):
                    pool[tid] = m

        vals = list(pool.values())
        random.shuffle(vals)
        return src_name, [make_movie_item(m) for m in vals[:limit]]
    except Exception as e:
        print(f"Similar movie error: {e}", flush=True)
        return None, []


# ---------- ИСТОЧНИК 3: СЕРИАЛЫ (TVMaze) ----------

def fetch_series_catalog():
    ck = "tvmaze_v2"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    shows = []
    for page in (0, 1, 2, 160, 200):
        try:
            r = requests.get(f"https://api.tvmaze.com/shows?page={page}", headers=HEADERS, timeout=10)
            if r.status_code == 200:
                shows.extend(r.json())
        except Exception:
            continue
    if shows:
        cache_set(ck, shows)
    return shows


def make_series_item(s):
    title = s.get("name", "Без названия")
    year_s = (s.get("premiered") or "")[:4]
    rating = (s.get("rating") or {}).get("average")
    runtime = s.get("averageRuntime") or s.get("runtime")
    st_lbl = "Завершён" if s.get("status") == "Ended" else "Выходит"
    img = (s.get("image") or {}).get("original") or (s.get("image") or {}).get("medium")
    meta = ["📺 Сериал"]
    if rating:
        meta.append(f"⭐ {rating}")
    if year_s:
        meta.append(f"📅 {year_s}")
    if runtime:
        meta.append(f"⏱ ~{runtime} мин")
    meta.append(st_lbl)
    kp_url = f"https://www.kinopoisk.ru/index.php?kp_query={quote_plus(title + ' сериал')}"
    return {
        "id": f"series:{s['id']}",
        "cat": "series",
        "title": title,
        "short_meta": (f"⭐ {rating} • " if rating else "") + (year_s or "") + f" • {st_lbl}",
        "raw_desc": s.get("summary") or "",
        "meta": " • ".join(meta),
        "image": img,
        "url": kp_url,
        "url_label": "🔍 Найти на Кинопоиске",
        "trailer_q": f"{title} сериал трейлер русский",
        "hydrated": False,
    }


def get_series_batch(flt, seen, limit=5):
    shows = fetch_series_catalog()
    target = SERIES_GENRES.get(flt["genre"], SERIES_GENRES["thriller"])[1]
    era = flt.get("era", "any")
    status = flt.get("status", "any")
    min_r = 8.0 if flt.get("qual", "hits") == "hits" else 7.2

    cands = []
    for s in shows:
        if f"series:{s.get('id')}" in seen:
            continue
        rating = (s.get("rating") or {}).get("average") or 0
        if rating < min_r:
            continue
        if target and not (set(s.get("genres") or []) & target):
            continue
        if status == "ended" and s.get("status") != "Ended":
            continue
        yr = int(s["premiered"][:4]) if (s.get("premiered") or "")[:4].isdigit() else 0
        if not match_era(yr, era):
            continue
        cands.append(s)

    if len(cands) < limit:
        for s in shows:
            if f"series:{s.get('id')}" in seen or s in cands:
                continue
            rating = (s.get("rating") or {}).get("average") or 0
            if rating >= 7.2 and (not target or (set(s.get("genres") or []) & target)):
                cands.append(s)

    random.shuffle(cands)
    return [make_series_item(s) for s in cands[:limit]]


def find_similar_series(query, seen, limit=5):
    try:
        r = requests.get("https://api.tvmaze.com/singlesearch/shows", params={"q": query}, headers=HEADERS, timeout=8)
        if r.status_code != 200:
            return None, []
        src = r.json()
        src_id = src.get("id")
        src_name = src.get("name", query)
        src_genres = set(src.get("genres") or [])
        shows = fetch_series_catalog()

        scored = []
        for s in shows:
            if s.get("id") == src_id or f"series:{s.get('id')}" in seen:
                continue
            rating = (s.get("rating") or {}).get("average") or 0
            if rating < 7.4:
                continue
            overlap = len(src_genres & set(s.get("genres") or []))
            if overlap > 0:
                scored.append((overlap * 2 + rating / 5.0, s))

        scored.sort(key=lambda x: x[0], reverse=True)
        top = [s for _, s in scored[:20]]
        random.shuffle(top)
        return src_name, [make_series_item(s) for s in top[:limit]]
    except Exception as e:
        print(f"Similar series error: {e}", flush=True)
        return None, []


# ---------- ИСТОЧНИК 4: АНИМЕ (AniList GraphQL API) ----------

ANILIST_URL = "https://graphql.anilist.co"

ANILIST_QUERY = """
query ($page: Int, $genre: String, $minScore: Int, $formats: [MediaFormat], $yearGreater: Int, $yearLesser: Int, $epLesser: Int) {
  Page(page: $page, perPage: 35) {
    media(
      type: ANIME,
      isAdult: false,
      sort: POPULARITY_DESC,
      genre: $genre,
      averageScore_greater: $minScore,
      format_in: $formats,
      seasonYear_greater: $yearGreater,
      seasonYear_lesser: $yearLesser,
      episodes_lesser: $epLesser
    ) {
      id
      title { romaji english }
      averageScore
      seasonYear
      episodes
      format
      coverImage { large }
      description(asHtml: false)
      siteUrl
    }
  }
}
"""

ANILIST_SIMILAR_QUERY = """
query ($search: String) {
  Media(search: $search, type: ANIME) {
    title { romaji english }
    recommendations(sort: RATING_DESC, perPage: 12) {
      nodes {
        mediaRecommendation {
          id
          title { romaji english }
          averageScore
          seasonYear
          episodes
          format
          coverImage { large }
          description(asHtml: false)
          siteUrl
        }
      }
    }
  }
}
"""


def make_anime_item(a):
    t_en = (a.get("title") or {}).get("english")
    t_ro = (a.get("title") or {}).get("romaji")
    title = t_en or t_ro or "Без названия"
    display = title if (not t_ro or t_ro == title) else f"{title} ({t_ro})"
    score = round(a["averageScore"] / 10, 1) if a.get("averageScore") else None
    year = a.get("seasonYear")
    eps = a.get("episodes")
    fmt_lbl = "Полнометражка" if a.get("format") == "MOVIE" else (f"{eps} сер." if eps else "Онгоинг")

    meta = ["⛩ Аниме"]
    if score:
        meta.append(f"⭐ {score}")
    if year:
        meta.append(f"📅 {year}")
    meta.append(f"🎞 {fmt_lbl}")

    return {
        "id": f"anime:{a['id']}",
        "cat": "anime",
        "title": display,
        "short_meta": (f"⭐ {score} • " if score else "") + (f"{year} • " if year else "") + fmt_lbl,
        "raw_desc": a.get("description") or "",
        "meta": " • ".join(meta),
        "image": (a.get("coverImage") or {}).get("large"),
        "url": a.get("siteUrl") or f"https://shikimori.one/animes?search={quote_plus(title)}",
        "url_label": "⛩ Открыть на AniList",
        "trailer_q": f"{title} anime trailer",
        "hydrated": False,
    }


def get_anime_batch(flt, seen, limit=5):
    genre = flt.get("genre", "Action")
    era = flt.get("era", "any")
    fmt = flt.get("fmt", "any")
    qual = flt.get("qual", "hits")

    ck = f"anilist:{genre}:{era}:{fmt}:{qual}"
    cached = cache_get(ck)
    if cached is None:
        vars_dict = {
            "page": 1,
            "genre": genre,
            "minScore": 78 if qual == "hits" else 70,
        }
        if fmt == "movie":
            vars_dict["formats"] = ["MOVIE"]
        elif fmt == "short":
            vars_dict["formats"] = ["TV", "ONA"]
            vars_dict["epLesser"] = 27

        if era == "new":
            vars_dict["yearGreater"] = 2019
        elif era == "mid":
            vars_dict["yearGreater"] = 2009
            vars_dict["yearLesser"] = 2020
        elif era == "old":
            vars_dict["yearLesser"] = 2010

        cached = []
        for p in (1, 2):
            vars_dict["page"] = p
            try:
                r = requests.post(
                    ANILIST_URL,
                    json={"query": ANILIST_QUERY, "variables": vars_dict},
                    headers=HEADERS,
                    timeout=10,
                )
                if r.status_code == 200:
                    chunk = (((r.json().get("data") or {}).get("Page") or {}).get("media")) or []
                    cached.extend(chunk)
                    if len(chunk) < 35:
                        break
            except Exception as e:
                print(f"AniList error: {e}", flush=True)
                break
        if cached:
            cache_set(ck, cached)

    cands = [a for a in cached if f"anime:{a['id']}" not in seen]
    random.shuffle(cands)
    return [make_anime_item(a) for a in cands[:limit]]


def find_similar_anime(query, seen, limit=5):
    try:
        r = requests.post(
            ANILIST_URL,
            json={"query": ANILIST_SIMILAR_QUERY, "variables": {"search": query}},
            headers=HEADERS,
            timeout=10,
        )
        media = (r.json().get("data") or {}).get("Media")
        if not media:
            return None, []
        src_name = (media.get("title") or {}).get("english") or (media.get("title") or {}).get("romaji") or query
        nodes = ((media.get("recommendations") or {}).get("nodes")) or []
        res = []
        for n in nodes:
            rec = n.get("mediaRecommendation")
            if rec and f"anime:{rec['id']}" not in seen:
                res.append(make_anime_item(rec))
            if len(res) >= limit:
                break
        return src_name, res
    except Exception as e:
        print(f"AniList similar error: {e}", flush=True)
        return None, []


# ---------- Догрузка описания перед показом карточки ----------

def hydrate_item(item):
    if item["cat"] == "game":
        return hydrate_game(item)
    if not item.get("hydrated"):
        item["desc"] = translate_ru(item.get("raw_desc", "")) or "Описание отсутствует."
        item["hydrated"] = True
    return item


# ---------- Клавиатуры и панель-конструктор ----------

def kb_main():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🎮 Игры", callback_data="cat:game"),
        types.InlineKeyboardButton("🎬 Фильмы", callback_data="cat:movie"),
        types.InlineKeyboardButton("📺 Сериалы", callback_data="cat:series"),
        types.InlineKeyboardButton("⛩ Аниме", callback_data="cat:anime"),
    )
    kb.add(types.InlineKeyboardButton("🔎 Похожее по названию", callback_data="sim_menu"))
    kb.add(
        types.InlineKeyboardButton("🎲 Полный рандом", callback_data="rnd"),
        types.InlineKeyboardButton("⭐ Избранное", callback_data="favs"),
    )
    return kb


def render_constructor(cat, flt):
    if cat == "game":
        g_lbl = GAME_GENRES[flt["genre"]][0]
        text = (
            f"🎮 <b>Конструктор: Игры (Steam)</b>\n\n"
            f"• Поджанр: <b>{g_lbl}</b>\n"
            f"• Режим: <b>{LABELS['mode'][flt['mode']]}</b>\n"
            f"• Длина: <b>{LABELS['g_len'][flt['g_len']]}</b>\n"
            f"• Порог: <b>{LABELS['qual'][flt['qual']]}</b>\n\n"
            f"<i>Нажимай на кнопки, чтобы переключить фильтр, затем жми подбор:</i>"
        )
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(types.InlineKeyboardButton(f"🏷 Поджанр: {g_lbl}", callback_data="open_g"))
        kb.add(
            types.InlineKeyboardButton(f"👤 {LABELS['mode'][flt['mode']]}", callback_data="cyc:mode"),
            types.InlineKeyboardButton(f"⏱ {LABELS['g_len'][flt['g_len']]}", callback_data="cyc:g_len"),
        )
        kb.add(types.InlineKeyboardButton(f"⭐ {LABELS['qual'][flt['qual']]}", callback_data="cyc:qual"))

    elif cat == "movie":
        g_lbl = MOVIE_GENRES[flt["genre"]][0]
        text = (
            f"🎬 <b>Конструктор: Фильмы</b>\n\n"
            f"• Жанр: <b>{g_lbl}</b>\n"
            f"• Эпоха: <b>{LABELS['era'][flt['era']]}</b>\n"
            f"• Хронометраж: <b>{LABELS['m_len'][flt['m_len']]}</b>"
        )
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(types.InlineKeyboardButton(f"🏷 Жанр: {g_lbl}", callback_data="open_g"))
        kb.add(
            types.InlineKeyboardButton(f"📅 {LABELS['era'][flt['era']]}", callback_data="cyc:era"),
            types.InlineKeyboardButton(f"⏱ {LABELS['m_len'][flt['m_len']]}", callback_data="cyc:m_len"),
        )

    elif cat == "series":
        g_lbl = SERIES_GENRES[flt["genre"]][0]
        text = (
            f"📺 <b>Конструктор: Сериалы</b>\n\n"
            f"• Жанр: <b>{g_lbl}</b>\n"
            f"• Эпоха: <b>{LABELS['era'][flt['era']]}</b>\n"
            f"• Статус: <b>{LABELS['status'][flt['status']]}</b>\n"
            f"• Порог: <b>{LABELS['qual'][flt['qual']]}</b>"
        )
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(types.InlineKeyboardButton(f"🏷 Жанр: {g_lbl}", callback_data="open_g"))
        kb.add(
            types.InlineKeyboardButton(f"📅 {LABELS['era'][flt['era']]}", callback_data="cyc:era"),
            types.InlineKeyboardButton(f"✅ {LABELS['status'][flt['status']]}", callback_data="cyc:status"),
        )
        kb.add(types.InlineKeyboardButton(f"⭐ {LABELS['qual'][flt['qual']]}", callback_data="cyc:qual"))

    else:
        g_lbl = ANIME_GENRES[flt["genre"]][0]
        text = (
            f"⛩ <b>Конструктор: Аниме</b>\n\n"
            f"• Жанр: <b>{g_lbl}</b>\n"
            f"• Эпоха: <b>{LABELS['era'][flt['era']]}</b>\n"
            f"• Формат: <b>{LABELS['fmt'][flt['fmt']]}</b>\n"
            f"• Порог: <b>{LABELS['qual'][flt['qual']]}</b>"
        )
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(types.InlineKeyboardButton(f"🏷 Жанр: {g_lbl}", callback_data="open_g"))
        kb.add(
            types.InlineKeyboardButton(f"📅 {LABELS['era'][flt['era']]}", callback_data="cyc:era"),
            types.InlineKeyboardButton(f"🎞 {LABELS['fmt'][flt['fmt']]}", callback_data="cyc:fmt"),
        )
        kb.add(types.InlineKeyboardButton(f"⭐ {LABELS['qual'][flt['qual']]}", callback_data="cyc:qual"))

    kb.add(
        types.InlineKeyboardButton("🎯 Подобрать 1", callback_data="go:one"),
        types.InlineKeyboardButton("📋 Список (5 шт)", callback_data="go:list"),
    )
    kb.add(types.InlineKeyboardButton("🔙 Главное меню", callback_data="menu"))
    return text, kb


def kb_genres(cat):
    src = {"game": GAME_GENRES, "movie": MOVIE_GENRES, "series": SERIES_GENRES, "anime": ANIME_GENRES}[cat]
    kb = types.InlineKeyboardMarkup(row_width=2)
    btns = [types.InlineKeyboardButton(v[0], callback_data=f"set_g:{k}") for k, v in src.items()]
    kb.add(*btns)
    kb.add(types.InlineKeyboardButton("🔙 Назад к фильтрам", callback_data=f"cat:{cat}"))
    return kb


def kb_card(item, is_fav, has_batch=False):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🔄 Ещё вариант", callback_data="roll"),
        types.InlineKeyboardButton("⭐ Убрать" if is_fav else "⭐ В избранное", callback_data="fav_t"),
    )
    row2 = [types.InlineKeyboardButton("🚫 Скрыть", callback_data="ban")]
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


# ---------- Отправка карточек и списков ----------

def safe_edit_or_send(chat_id, msg, text, markup):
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
    has_batch = bool(st.get("batch"))

    caption = f"<b>{esc(item['title'])}</b>\n<i>{esc(item['meta'])}</i>\n\n{esc(item['desc'])}"
    if len(caption) > 1000:
        caption = caption[:997] + "..."

    markup = kb_card(item, is_fav, has_batch)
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
    num_btns = []
    for i, it in enumerate(items, 1):
        lines.append(f"<b>{i}.</b> {esc(it['title'])}\n    <i>{esc(it['short_meta'])}</i>")
        num_btns.append(types.InlineKeyboardButton(f"{i}", callback_data=f"pick:{i - 1}"))

    lines.append("\n<i>Нажми на номер, чтобы открыть подробную карточку с обложкой и трейлером:</i>")
    kb.add(*num_btns)
    cat = st.get("cat")
    if cat:
        kb.add(
            types.InlineKeyboardButton("🔄 Другая пятёрка", callback_data="go:list"),
            types.InlineKeyboardButton("⚙️ Изменить фильтры", callback_data=f"cat:{cat}"),
        )
    kb.add(types.InlineKeyboardButton("🏠 Главное меню", callback_data="menu"))
    bot.send_message(chat_id, "\n".join(lines), reply_markup=kb)


def fetch_batch_for_state(uid, limit):
    st = USER_STATE.get(uid)
    if not st or "cat" not in st:
        return []
    seen = set(get_db(uid)["seen"])
    cat, flt = st["cat"], st["filters"]
    if cat == "game":
        return get_game_batch(flt, seen, limit)
    if cat == "movie":
        return get_movie_batch(flt, seen, limit)
    if cat == "series":
        return get_series_batch(flt, seen, limit)
    return get_anime_batch(flt, seen, limit)


def execute_pick(chat_id, uid, mode="one"):
    wait = bot.send_message(chat_id, "🎲 Ищу лучшие варианты...")
    limit = 1 if mode == "one" else 5
    items = fetch_batch_for_state(uid, limit)
    try:
        bot.delete_message(chat_id, wait.message_id)
    except Exception:
        pass

    if not items:
        cat = USER_STATE.get(uid, {}).get("cat")
        kb = types.InlineKeyboardMarkup()
        if cat:
            kb.add(types.InlineKeyboardButton("⚙️ Ослабить фильтры", callback_data=f"cat:{cat}"))
        kb.add(types.InlineKeyboardButton("🏠 В меню", callback_data="menu"))
        bot.send_message(chat_id, "😔 По такой строгой комбинации вариантов не нашлось. Попробуй переключить эпоху или порог качества.", reply_markup=kb)
        return

    if mode == "one":
        USER_STATE[uid]["batch"] = None
        send_item_card(chat_id, uid, items[0])
    else:
        send_batch_list(chat_id, uid, items)


# ---------- Обработчики ----------

@bot.message_handler(commands=["start", "menu"])
def cmd_start(msg):
    USER_STATE.setdefault(msg.from_user.id, {})["await_sim"] = None
    bot.send_message(
        msg.chat.id,
        "🎲 <b>Вечерний подборщик</b>\n\nВыбери категорию, чтобы настроить фильтры на одном экране, или найди что-то похожее на любимый тайтл:",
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

    if data == "menu":
        safe_edit_or_send(chat_id, call.message, "🎲 <b>Главное меню</b> — что подбираем?", kb_main())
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
        cat = random.choice(["game", "movie", "series", "anime"])
        flt = default_filters(cat)
        if cat == "game":
            flt["genre"] = random.choice(list(GAME_GENRES.keys()))
        elif cat == "movie":
            flt["genre"] = random.choice(list(MOVIE_GENRES.keys()))
        elif cat == "series":
            flt["genre"] = random.choice(list(SERIES_GENRES.keys()))
        else:
            flt["genre"] = random.choice(list(ANIME_GENRES.keys()))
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
        safe_edit_or_send(chat_id, call.message, text, kb)
        return

    if data == "open_g":
        cat = st.get("cat", "game")
        safe_edit_or_send(chat_id, call.message, "🏷 Выбери жанр / поджанр:", kb_genres(cat))
        return

    if data.startswith("set_g:"):
        g = data.split(":", 1)[1]
        cat = st.get("cat", "game")
        st.setdefault("filters", default_filters(cat))["genre"] = g
        text, kb = render_constructor(cat, st["filters"])
        safe_edit_or_send(chat_id, call.message, text, kb)
        return

    if data.startswith("cyc:"):
        field = data.split(":", 1)[1]
        cat = st.get("cat", "game")
        flt = st.setdefault("filters", default_filters(cat))
        opts = CYCLES[field]
        cur = flt.get(field, opts[0])
        flt[field] = opts[(opts.index(cur) + 1) % len(opts)]
        text, kb = render_constructor(cat, flt)
        safe_edit_or_send(chat_id, call.message, text, kb)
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
            wait = bot.send_message(chat_id, "⏳ Открываю карточку...")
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

    # --- Поиск похожего ---
    if data == "sim_menu":
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(
            types.InlineKeyboardButton("🎮 Похожая игра", callback_data="sim_ask:game"),
            types.InlineKeyboardButton("⛩ Похожее аниме", callback_data="sim_ask:anime"),
            types.InlineKeyboardButton("📺 Похожий сериал", callback_data="sim_ask:series"),
            types.InlineKeyboardButton("🎬 Похожий фильм", callback_data="sim_ask:movie"),
        )
        kb.add(types.InlineKeyboardButton("🔙 В меню", callback_data="menu"))
        safe_edit_or_send(chat_id, call.message, "🔎 <b>Похожее по названию</b>\n\nВ какой категории ищем аналоги?", kb)
        return

    if data.startswith("sim_ask:"):
        cat = data.split(":", 1)[1]
        st["await_sim"] = cat
        examples = {
            "game": "например: <code>Factorio</code>, <code>Cookie Clicker</code> или <code>Supermarket Simulator</code>",
            "anime": "например: <code>Death Note</code> или <code>Attack on Titan</code>",
            "series": "например: <code>Breaking Bad</code> или <code>Dark</code>",
            "movie": "например: <code>Inception</code> или <code>Interstellar</code>",
        }[cat]
        kb = types.InlineKeyboardMarkup().add(types.InlineKeyboardButton("❌ Отмена", callback_data="menu"))
        safe_edit_or_send(chat_id, call.message, f"✍️ Напиши название в чат ({examples}):", kb)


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
    seen = set(get_db(uid)["seen"])

    src_name, items = None, []
    if sim_cat == "game":
        src_name, items = find_similar_games(query, seen, 5)
    elif sim_cat == "anime":
        src_name, items = find_similar_anime(query, seen, 5)
    elif sim_cat == "series":
        src_name, items = find_similar_series(query, seen, 5)
    else:
        src_name, items = find_similar_movies(query, seen, 5)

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
        bot.send_message(msg.chat.id, f"😔 Не нашёл похожих вариантов для «{esc(query)}». Попробуй написать оригинальное название на английском.", reply_markup=kb)
        return

    st["cat"] = None
    send_batch_list(msg.chat.id, uid, items, f"🔎 <b>Похожее на «{esc(src_name or query)}»:</b>")


if __name__ == "__main__":
    print("Evening Picker Bot v2 started!", flush=True)
    bot.infinity_polling(timeout=20, long_polling_timeout=15)
