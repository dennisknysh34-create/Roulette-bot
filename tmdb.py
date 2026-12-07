import time
from urllib.parse import quote_plus

from core import (
    CACHE,
    HEADERS,
    TMDB_API_KEY,
    TMDB_BASE,
    current_year,
    era_bounds,
    get_session,
    log_error,
    today_str,
    translate_text,
    trim,
)

TMDB_IMG = "https://image.tmdb.org/t/p/w500"

TMDB_THEMES = [
    ("heist", "💰 Ограбление", "heist"),
    ("time_loop", "🔁 Петля времени", "time loop"),
    ("time_travel", "⏳ Путешествия во времени", "time travel"),
    ("cyberpunk", "🌆 Киберпанк", "cyberpunk"),
    ("dystopia", "🏚 Антиутопия", "dystopia"),
    ("postapoc", "☢️ Постапокалипсис", "post-apocalyptic"),
    ("survival", "🏕 Выживание", "survival"),
    ("serial_killer", "🔪 Серийный убийца", "serial killer"),
    ("murder", "🔍 Загадочное убийство", "murder mystery"),
    ("space", "🌌 Космос", "space"),
    ("ai", "🤖 Искусственный интеллект", "artificial intelligence"),
    ("zombie", "🧟 Зомби", "zombie"),
    ("revenge", "🔥 Месть", "revenge"),
    ("spy", "🕶 Шпионы", "spy"),
    ("mafia", "🎩 Мафия / Картели", "mafia"),
    ("prison", "⛓ Тюрьма / Побег", "prison"),
    ("true_story", "📖 На реальных событиях", "based on true story"),
    ("superhero", "🦸 Супергерои", "superhero"),
    ("vampire", "🧛 Вампиры", "vampire"),
    ("conspiracy", "🕵️ Заговор", "conspiracy"),
    ("psych", "🧠 Психологический", "psychological thriller"),
    ("dark_com", "🖤 Чёрная комедия", "dark comedy"),
]

TMDB_THEME_MAP = {code: (label, query) for code, label, query in TMDB_THEMES}

COUNTRY_ISO = {
    "ru": "RU",
    "us": "US",
    "kr": "KR",
    "gb": "GB",
    "jp": "JP",
    "fr": "FR",
}

TV_STATUS_RU = {
    "Ended": "Завершён",
    "Canceled": "Закрыт",
    "Returning Series": "Выходит",
    "In Production": "В производстве",
    "Planned": "Запланирован",
}


def _tmdb_get(path, params=None, timeout=10):
    if not TMDB_API_KEY:
        return None
    sess = get_session()
    req_params = dict(params or {})
    headers = dict(HEADERS)
    # Авто-поддержка и 32-символьного API Key, и длинного Bearer-токена
    if len(TMDB_API_KEY) > 45 or "." in TMDB_API_KEY:
        headers["Authorization"] = f"Bearer {TMDB_API_KEY}"
    else:
        req_params["api_key"] = TMDB_API_KEY

    url = f"{TMDB_BASE}{path}"
    for attempt in range(2):
        try:
            r = sess.get(url, params=req_params, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429 and attempt == 0:
                time.sleep(0.6)
                continue
            log_error("TMDB", f"{path} -> HTTP {r.status_code}")
            return None
        except Exception as e:
            if attempt == 0:
                time.sleep(0.3)
                continue
            log_error("TMDB", e)
    return None


def get_tmdb_genres(cat):
    media = "movie" if cat == "movie" else "tv"
    ck = f"tmdb_genres:{media}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached
    d = _tmdb_get(f"/genre/{media}/list", {"language": "ru-RU"})
    if not d:
        return []
    skip_ids = {10763, 10764, 10767}  # Новости, Реалити, Ток-шоу
    genres = []
    for g in d.get("genres", []):
        gid = g.get("id")
        name = (g.get("name") or "").strip()
        if gid and name and gid not in skip_ids:
            genres.append((str(gid), name[0].upper() + name[1:]))
    genres.sort(key=lambda x: x[1])
    if genres:
        CACHE.set(ck, genres, ttl=24 * 3600)
    return genres


def tmdb_genre_name(cat, gid):
    gid = str(gid)
    for k, v in get_tmdb_genres(cat):
        if k == gid:
            return v
    return f"#{gid}"


def tmdb_theme_name(code):
    entry = TMDB_THEME_MAP.get(code)
    return entry[0] if entry else code


def resolve_keyword_id(code):
    entry = TMDB_THEME_MAP.get(code)
    if not entry:
        return None
    query = entry[1]
    ck = f"tmdb_kw:{code}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached or None

    d = _tmdb_get("/search/keyword", {"query": query})
    results = (d or {}).get("results") or []
    kid = None
    for res in results:
        if (res.get("name") or "").strip().lower() == query.lower():
            kid = str(res["id"])
            break
    if not kid and results:
        kid = str(results[0]["id"])
    CACHE.set(ck, kid or "", ttl=24 * 3600)
    return kid


def _genre_names_by_ids(cat, gids):
    gmap = dict(get_tmdb_genres(cat))
    return [gmap[str(gid)].lower() for gid in (gids or []) if str(gid) in gmap]


def make_tmdb_item(m, cat):
    mid = m["id"]
    is_m = cat == "movie"
    ru = (m.get("title") if is_m else m.get("name")) or ""
    orig = (m.get("original_title") if is_m else m.get("original_name")) or ""
    ru = ru.strip() or orig.strip() or "Без названия"
    orig = orig.strip()
    if orig.lower() == ru.lower():
        orig = ""
    title = f"{ru} ({orig})" if orig else ru

    date_s = (m.get("release_date") if is_m else m.get("first_air_date")) or ""
    year = date_s[:4] if len(date_s) >= 4 else ""
    rating = round(float(m["vote_average"]), 1) if m.get("vote_average") else None
    g_names = _genre_names_by_ids(cat, m.get("genre_ids"))[:2]

    short_parts = []
    if rating:
        short_parts.append(f"⭐ {rating}")
    if year:
        short_parts.append(year)
    if g_names:
        short_parts.append(", ".join(g_names))

    poster_p = m.get("poster_path")
    poster = f"{TMDB_IMG}{poster_p}" if poster_p else None
    kp_q = f"{ru} {year}".strip() if is_m else f"{ru} сериал"
    kp_search_url = f"https://www.kinopoisk.ru/index.php?kp_query={quote_plus(kp_q)}"

    return {
        "id": f"{'tm' if is_m else 'ts'}:{mid}",
        "source": "tmdb",
        "cat": cat,
        "tmdb_id": mid,
        "title": title,
        "ru_title": ru,
        "orig_title": orig,
        "year": year,
        "short_meta": " • ".join(short_parts) or "TMDB",
        "image": poster,
        "url": kp_search_url,
        "url_label": "🔍 Найти на Кинопоиске",
        "trailer_q": f"{ru} {year} {'трейлер' if is_m else 'сериал трейлер'} русский".strip(),
    }


def _fetch_trending(cat, flt):
    media = "movie" if cat == "movie" else "tv"
    sel_g = {int(g) for g in (flt.get("genres") or []) if str(g).isdigit()}
    country_iso = COUNTRY_ISO.get(flt.get("kp_country", "any"))

    ck = f"tmdb_trend:{media}"
    raw_all = CACHE.get(ck)
    if raw_all is None:
        raw_all = []
        seen = set()
        today = today_str()
        for page in (1, 2):
            d = _tmdb_get(f"/trending/{media}/week", {"language": "ru-RU", "page": page})
            for m in (d or {}).get("results") or []:
                mid = m.get("id")
                date_s = (m.get("release_date") if media == "movie" else m.get("first_air_date")) or ""
                if not mid or mid in seen or not m.get("poster_path"):
                    continue
                if date_s and date_s > today:
                    continue
                if (m.get("vote_count") or 0) < 15:
                    continue
                seen.add(mid)
                raw_all.append(m)
        if raw_all:
            CACHE.set(ck, raw_all, ttl=3 * 3600)

    filtered = []
    for m in raw_all:
        if sel_g and not (sel_g & set(m.get("genre_ids") or [])):
            continue
        if country_iso and media == "tv":
            if country_iso not in (m.get("origin_country") or []):
                continue
        filtered.append(m)

    chosen = filtered if len(filtered) >= 3 else raw_all
    return [make_tmdb_item(m, cat) for m in chosen]


def _query_discover(cat, params, max_pages=2):
    media = "movie" if cat == "movie" else "tv"
    today = today_str()
    items = []
    seen = set()
    for page in range(1, max_pages + 1):
        p = dict(params, page=page)
        d = _tmdb_get(f"/discover/{media}", p)
        if not d:
            break
        results = d.get("results") or []
        for m in results:
            mid = m.get("id")
            if not mid or mid in seen or not m.get("poster_path"):
                continue
            date_s = (m.get("release_date") if media == "movie" else m.get("first_air_date")) or ""
            if not date_s or date_s > today:
                continue
            if not m.get("vote_average"):
                continue
            seen.add(mid)
            items.append(make_tmdb_item(m, cat))
        if page >= (d.get("total_pages") or 1) or len(items) >= 35:
            break
    return items


def fetch_tmdb_pool(cat, flt):
    if not TMDB_API_KEY:
        return []

    sort_key = flt.get("kp_sort", "hits")
    if sort_key == "trend":
        return _fetch_trending(cat, flt)

    genres = sorted(flt.get("genres") or [])
    themes = sorted(flt.get("themes") or [])
    country_key = flt.get("kp_country", "any")
    era = flt.get("era", "any")
    m_rel = flt.get("m_rel", "digital")
    s_type = flt.get("s_type", "TV_SERIES")
    s_status = flt.get("s_status", "any")

    ck = f"tmdb_v6:{cat}:{','.join(genres)}:{','.join(themes)}:{country_key}:{era}:{m_rel}:{s_type}:{s_status}:{sort_key}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached

    is_m = cat == "movie"
    cy = current_year()
    today = today_str()
    y_from, y_to = era_bounds(era)
    if sort_key == "new" and era == "any":
        y_from, y_to = cy - 1, cy

    date_gte = f"{y_from}-01-01"
    date_lte = today if y_to >= cy else f"{y_to}-12-31"

    params = {
        "language": "ru-RU",
        "include_adult": "false",
    }
    if is_m:
        params["include_video"] = "false"
        params["primary_release_date.gte"] = date_gte
        params["primary_release_date.lte"] = date_lte
        if m_rel == "digital":
            params["with_release_type"] = "4|5|6"
            params["release_date.lte"] = today
    else:
        params["without_genres"] = "10763,10764,10767"
        params["first_air_date.gte"] = date_gte
        params["first_air_date.lte"] = date_lte
        if s_type == "MINI_SERIES":
            params["with_type"] = "2"
        if s_status == "ended":
            params["with_status"] = "3"
        elif s_status == "ongoing":
            params["with_status"] = "0"

    if genres:
        params["with_genres"] = ",".join(genres)

    kw_ids = [kid for code in themes for kid in [resolve_keyword_id(code)] if kid]
    if kw_ids:
        params["with_keywords"] = ",".join(kw_ids)

    iso = COUNTRY_ISO.get(country_key)
    if iso:
        params["with_origin_country"] = iso

    # Пороги голосов мягче для сериалов, тем и отдельных стран
    narrow = bool(kw_ids or iso or (not is_m and s_type == "MINI_SERIES"))
    if sort_key == "top":
        params["sort_by"] = "vote_average.desc"
        params["vote_average.gte"] = 7.6 if is_m else 7.7
        params["vote_count.gte"] = 120 if narrow else (450 if is_m else 200)
    elif sort_key == "new":
        params["sort_by"] = "popularity.desc"
        params["vote_average.gte"] = 6.4
        params["vote_count.gte"] = 20 if narrow else (45 if is_m else 25)
    elif sort_key == "gems":
        params["sort_by"] = "vote_average.desc"
        params["vote_average.gte"] = 7.0
        params["vote_count.gte"] = 35 if narrow else 60
        params["vote_count.lte"] = 1200 if is_m else 600
    else:  # hits
        params["sort_by"] = "vote_count.desc"
        params["vote_average.gte"] = 7.0 if is_m else 7.2
        params["vote_count.gte"] = 70 if narrow else (250 if is_m else 120)

    items = _query_discover(cat, params, max_pages=2)

    # Мягкий запасной проход, если комбинация жанров/тем слишком строгая
    if len(items) < 5:
        relaxed = dict(params)
        relaxed["vote_count.gte"] = 12
        relaxed["vote_average.gte"] = max(5.8, float(relaxed.get("vote_average.gte", 6.5)) - 0.8)
        relaxed.pop("vote_count.lte", None)
        if len(kw_ids) > 1:
            relaxed["with_keywords"] = "|".join(kw_ids)
        extra = _query_discover(cat, relaxed, max_pages=1)
        seen_ids = {x["id"] for x in items}
        for it in extra:
            if it["id"] not in seen_ids:
                items.append(it)
                seen_ids.add(it["id"])

    if items:
        CACHE.set(ck, items)
    return items


def hydrate_tmdb(item):
    out = dict(item)
    tid = out["tmdb_id"]
    is_m = out["cat"] == "movie"
    media = "movie" if is_m else "tv"
    ck = f"detail:tmdb:{media}:{tid}"
    cached = CACHE.get(ck)
    if cached is not None:
        out.update(cached)
        return out

    d = _tmdb_get(f"/{media}/{tid}", {"language": "ru-RU"}, timeout=8)
    if not d:
        out["meta"] = out.get("short_meta", "TMDB")
        out["desc"] = "Описание временно недоступно — попробуй найти тайтл на Кинопоиске."
        return out

    ru = ((d.get("title") if is_m else d.get("name")) or out.get("ru_title") or out["title"]).strip()
    orig = ((d.get("original_title") if is_m else d.get("original_name")) or "").strip()
    if orig.lower() == ru.lower():
        orig = ""
    title = f"{ru} ({orig})" if orig else ru

    date_s = (d.get("release_date") if is_m else d.get("first_air_date")) or ""
    year = date_s[:4] if len(date_s) >= 4 else out.get("year", "")
    rating = round(float(d["vote_average"]), 1) if d.get("vote_average") else None

    parts = ["🎬 Фильм" if is_m else "📺 Сериал"]
    if rating:
        parts.append(f"⭐ TMDB {rating}")
    if year:
        parts.append(f"📅 {year}")

    if is_m:
        if d.get("runtime"):
            parts.append(f"⏱ {d['runtime']} мин")
    else:
        seasons = d.get("number_of_seasons")
        eps = d.get("number_of_episodes")
        if seasons:
            ep_part = f" / {eps} сер." if eps else ""
            parts.append(f"🎞 {seasons} сез.{ep_part}")
        st_ru = TV_STATUS_RU.get(d.get("status", ""))
        if st_ru:
            parts.append(st_ru)

    genres = ", ".join(g["name"].lower() for g in (d.get("genres") or [])[:4] if g.get("name"))
    countries = ", ".join(
        c.get("name") or c.get("iso_3166_1", "")
        for c in (d.get("production_countries") or [])[:2]
        if c.get("name") or c.get("iso_3166_1")
    )
    extra_parts = []
    if genres:
        extra_parts.append(f"🏷 {genres}")
    if countries:
        extra_parts.append(f"🌍 {countries}")

    overview = (d.get("overview") or "").strip()
    if not overview:
        en_d = _tmdb_get(f"/{media}/{tid}", {"language": "en-US"}, timeout=5)
        en_ov = ((en_d or {}).get("overview") or "").strip()
        if en_ov:
            overview = translate_text(en_ov, "en", "ru", limit=500)

    poster_p = d.get("poster_path")
    kp_q = f"{ru} {year}".strip() if is_m else f"{ru} сериал"
    detail = {
        "title": title,
        "ru_title": ru,
        "orig_title": orig,
        "meta": " • ".join(parts),
        "extra": "\n".join(extra_parts),
        "desc": trim(overview or "Описание отсутствует.", 460),
        "url": f"https://www.kinopoisk.ru/index.php?kp_query={quote_plus(kp_q)}",
        "url_label": "🔍 Найти на Кинопоиске",
        "trailer_q": f"{ru} {year} {'трейлер' if is_m else 'сериал трейлер'} русский".strip(),
    }
    if poster_p:
        detail["image"] = f"{TMDB_IMG}{poster_p}"

    CACHE.set(ck, detail)
    out.update(detail)
    return out


def search_tmdb_first(query, cat):
    if not TMDB_API_KEY:
        return None
    media = "movie" if cat == "movie" else "tv"
    d = _tmdb_get(f"/search/{media}", {"query": query, "language": "ru-RU", "include_adult": "false"})
    results = (d or {}).get("results") or []
    return results[0] if results else None


def find_similar_tmdb(query, cat, banned, limit=5, src=None):
    if not TMDB_API_KEY:
        return None, []
    media = "movie" if cat == "movie" else "tv"
    if src is None:
        src = search_tmdb_first(query, cat)
    if not src:
        return None, []

    mid = src["id"]
    src_name = (src.get("title") if media == "movie" else src.get("name")) or query
    today = today_str()

    collected = []
    seen_ids = {mid}

    for endpoint in ("recommendations", "similar"):
        d = _tmdb_get(f"/{media}/{mid}/{endpoint}", {"language": "ru-RU", "page": 1})
        for m in (d or {}).get("results") or []:
            rid = m.get("id")
            if not rid or rid in seen_ids or not m.get("poster_path"):
                continue
            item_id = f"{'tm' if media == 'movie' else 'ts'}:{rid}"
            if item_id in banned:
                continue
            date_s = (m.get("release_date") if media == "movie" else m.get("first_air_date")) or ""
            if date_s and date_s > today:
                continue
            if (m.get("vote_count") or 0) < 10:
                continue
            seen_ids.add(rid)
            collected.append(make_tmdb_item(m, cat))
            if len(collected) >= limit:
                return src_name, collected

    return src_name, collected[:limit]
