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
    translate_batch,
    translate_text,
    trim,
)

_H = "https" + "://"
_TMDB_IMG_HOST = ".".join(("image", "tmdb", "org"))
_KP_WEB_HOST = ".".join(("www", "kinopoisk", "ru"))
TMDB_IMG = f"{_H}{_TMDB_IMG_HOST}/t/p/w500"
ANIMATION_GENRE_ID = 16
ANIME_KEYWORD_ID = "210024"

TMDB_THEMES = [
    ("heist", "💰 Ограбление", "heist"),
    ("time_loop", "🔁 Петля времени", "time loop"),
    ("time_travel", "⏳ Путешествия во времени", "time travel"),
    ("cyberpunk", "🌆 Киберпанк", "cyberpunk"),
    ("dystopia", "🏚 Антиутопия", "dystopia"),
    ("postapoc", "☢️ Постапокалипсис", "post-apocalyptic future"),
    ("survival", "🏕 Выживание", "survival"),
    ("serial_killer", "🔪 Серийный убийца", "serial killer"),
    ("murder", "🔍 Загадочное убийство", "murder mystery"),
    ("space", "🌌 Космос", "space"),
    ("ai", "🤖 Искусственный интеллект", "artificial intelligence (a.i.)"),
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

# Точно подтверждённые ID ключевых слов в базе TMDB
_VERIFIED_TMDB_KW_IDS = {
    "ai": "310",
    "postapoc": "4458",
    "dystopia": "4565",
    "survival": "10349",
    "space": "9882",
    "revenge": "9748",
    "true_story": "9672",
    "superhero": "9715",
    "dark_com": "10123",
}

_TMDB_KW_RU = {
    "heist": "ограбление",
    "time loop": "петля времени",
    "time travel": "путешествия во времени",
    "cyberpunk": "киберпанк",
    "dystopia": "антиутопия",
    "post-apocalyptic": "постапокалипсис",
    "post-apocalyptic future": "постапокалипсис",
    "survival": "выживание",
    "serial killer": "серийный убийца",
    "murder": "убийство",
    "murder mystery": "загадочное убийство",
    "investigation": "расследование",
    "detective": "детектив",
    "police": "полиция",
    "space": "космос",
    "artificial intelligence": "искусственный интеллект",
    "artificial intelligence (a.i.)": "искусственный интеллект",
    "zombie": "зомби",
    "revenge": "месть",
    "spy": "шпионы",
    "espionage": "шпионаж",
    "mafia": "мафия",
    "organized crime": "мафия",
    "prison": "тюрьма",
    "prison escape": "побег из тюрьмы",
    "superhero": "супергерои",
    "vampire": "вампиры",
    "conspiracy": "заговор",
    "psychological thriller": "психологический триллер",
    "dark comedy": "чёрная комедия",
    "black comedy": "чёрная комедия",
    "magic": "магия",
    "friendship": "дружба",
    "family": "семья",
    "love": "любовь",
    "betrayal": "предательство",
    "corrupt cop": "коррупция",
    "alien": "пришельцы",
    "monster": "монстры",
    "ghost": "призраки",
    "supernatural": "мистика",
    "high school": "школа",
    "lawyer": "юристы",
    "hospital": "медицина",
    "doctor": "медицина",
    "martial arts": "боевые искусства",
}

_TMDB_NOISE_KW = {
    "based on novel or book",
    "based on comic",
    "based on manga",
    "based on video game",
    "based on young adult novel",
    "based on tv series",
    "woman director",
    "aftercreditsstinger",
    "duringcreditsstinger",
    "sequel",
    "remake",
    "reboot",
    "spin off",
    "anthology",
    "miniseries",
    "tv mini-series",
    "anime",
    "live action and animation",
    "3d",
    "imax",
    "short film",
    "independent film",
    "musical",
}

COUNTRY_ISO = {
    "ru": "RU",
    "us": "US",
    "tr": "TR",
    "kr": "KR",
    "gb": "GB",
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


def _norm_media(cat_or_media, flt=None):
    if cat_or_media in ("movie", "tv"):
        return cat_or_media
    if cat_or_media == "series":
        return "tv"
    if cat_or_media == "cartoon":
        return (flt or {}).get("c_type", "movie")
    return "movie"


def _is_animation(m):
    if ANIMATION_GENRE_ID in (m.get("genre_ids") or []):
        return True
    return any(g.get("id") == ANIMATION_GENRE_ID for g in (m.get("genres") or []))


def _is_japanese_anime(m):
    if (m.get("original_language") or "").lower() == "ja":
        return True
    if "JP" in (m.get("origin_country") or []):
        return True
    return False


def get_tmdb_genres(cat_or_media):
    media = "movie" if cat_or_media == "movie" else "tv"
    ck = f"tmdb_genres_v7:{media}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached
    d = _tmdb_get(f"/genre/{media}/list", {"language": "ru-RU"})
    if not d:
        return []
    skip_ids = {ANIMATION_GENRE_ID, 10763, 10764, 10767}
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


def tmdb_genre_name(cat_or_media, gid):
    gid = str(gid)
    for k, v in get_tmdb_genres(cat_or_media):
        if k == gid:
            return v
    return f"#{gid}"


def tmdb_theme_name(code):
    entry = TMDB_THEME_MAP.get(code)
    return entry[0] if entry else code


def resolve_keyword_id(code):
    verified = _VERIFIED_TMDB_KW_IDS.get(code)
    if verified:
        return verified

    entry = TMDB_THEME_MAP.get(code)
    if not entry:
        return None
    query = entry[1]
    ck = f"tmdb_kw_v3:{code}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached or None

    q_low = query.lower()
    fallback_id = None
    kid = None
    for page in (1, 2):
        d = _tmdb_get("/search/keyword", {"query": query, "page": page})
        results = (d or {}).get("results") or []
        if not results:
            break
        if fallback_id is None:
            fallback_id = str(results[0]["id"])
        for res in results:
            if (res.get("name") or "").strip().lower() == q_low:
                kid = str(res["id"])
                break
        if kid or page >= (d.get("total_pages") or 1):
            break

    kid = kid or fallback_id
    CACHE.set(ck, kid or "", ttl=24 * 3600)
    return kid


def _genre_names_by_ids(media, gids):
    gmap = dict(get_tmdb_genres(media))
    return [gmap[str(gid)].lower() for gid in (gids or []) if str(gid) in gmap]


def make_tmdb_item(m, cat, media):
    mid = m["id"]
    is_m = media == "movie"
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
    g_names = _genre_names_by_ids(media, m.get("genre_ids"))[:3]

    short_parts = []
    if rating:
        short_parts.append(f"⭐ TMDB {rating}")
    if year:
        short_parts.append(year)

    poster_p = m.get("poster_path")
    poster = f"{TMDB_IMG}{poster_p}" if poster_p else None
    if cat == "cartoon":
        kp_q = f"{ru} мультфильм" if is_m else f"{ru} мультсериал"
        trailer_q = f"{ru} {year} {'мультфильм' if is_m else 'мультсериал'} трейлер русский".strip()
        item_id = f"{'tcm' if is_m else 'tct'}:{mid}"
    else:
        kp_q = f"{ru} {year}".strip() if is_m else f"{ru} сериал"
        trailer_q = f"{ru} {year} {'трейлер' if is_m else 'сериал трейлер'} русский".strip()
        item_id = f"{'tm' if is_m else 'ts'}:{mid}"

    kp_search_url = f"{_H}{_KP_WEB_HOST}/index.php?kp_query={quote_plus(kp_q)}"

    return {
        "id": item_id,
        "source": "tmdb",
        "cat": cat,
        "media": media,
        "tmdb_id": mid,
        "title": title,
        "ru_title": ru,
        "orig_title": orig,
        "year": year,
        "short_meta": " • ".join(short_parts) or "TMDB",
        "short_tags": ", ".join(g_names),
        "image": poster,
        "url": kp_search_url,
        "url_label": "🔍 Найти на Кинопоиске",
        "trailer_q": trailer_q,
    }


def _can_use_global_trending(cat, media, flt):
    """Глобальный /trending подходит только без узких фильтров (страна, темы, годы, статус)."""
    if flt.get("kp_country", "any") != "any":
        return False
    if flt.get("themes"):
        return False
    if flt.get("era", "any") != "any":
        return False
    if media == "tv":
        if flt.get("s_status", "any") != "any":
            return False
        if cat == "series" and flt.get("s_type") == "MINI_SERIES":
            return False
    return True


def _fetch_global_trending(cat, media, flt):
    sel_g = {int(g) for g in (flt.get("genres") or []) if str(g).isdigit()}
    ex_g = {int(g) for g in (flt.get("ex_genres") or []) if str(g).isdigit()}
    ck = f"tmdb_trend_v9:{media}"
    raw_all = CACHE.get(ck)
    if raw_all is None:
        raw_all = []
        seen = set()
        today = today_str()
        for page in (1, 2, 3):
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
        anim = _is_animation(m)
        if cat == "cartoon":
            if not anim or _is_japanese_anime(m):
                continue
        else:
            if anim:
                continue
        m_gids = set(m.get("genre_ids") or ())
        if sel_g and not (sel_g.issubset(m_gids)):
            continue
        if ex_g and (ex_g & m_gids):
            continue
        filtered.append(m)

    if len(filtered) >= 5:
        return [make_tmdb_item(m, cat, media) for m in filtered]
    return []


def _query_discover(cat, media, params, max_pages=2, exclude_jp=False, ex_gids=None):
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
            anim = _is_animation(m)
            if cat == "cartoon":
                if not anim:
                    continue
                if exclude_jp and _is_japanese_anime(m):
                    continue
            else:
                if anim:
                    continue
            if ex_gids and (ex_gids & set(m.get("genre_ids") or ())):
                continue

            seen.add(mid)
            items.append(make_tmdb_item(m, cat, media))
        if page >= (d.get("total_pages") or 1) or len(items) >= 35:
            break
    return items


def fetch_tmdb_pool(cat, flt):
    if not TMDB_API_KEY:
        return []

    media = _norm_media(cat, flt)
    sort_key = flt.get("kp_sort", "hits")

    if sort_key == "trend" and _can_use_global_trending(cat, media, flt):
        global_res = _fetch_global_trending(cat, media, flt)
        if global_res:
            return global_res

    genres = sorted(flt.get("genres") or [])
    ex_genres = sorted(flt.get("ex_genres") or [])
    themes = sorted(flt.get("themes") or [])
    country_key = flt.get("kp_country", "any")
    era = flt.get("era", "any")
    m_rel = flt.get("m_rel", "digital")
    s_type = flt.get("s_type", "TV_SERIES")
    s_status = flt.get("s_status", "any")

    ck = f"tmdb_v11:{cat}:{media}:{','.join(genres)}:{','.join(ex_genres)}:{','.join(themes)}:{country_key}:{era}:{m_rel}:{s_type}:{s_status}:{sort_key}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached

    is_m = media == "movie"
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
        params["first_air_date.gte"] = date_gte
        params["first_air_date.lte"] = date_lte
        if cat == "series" and s_type == "MINI_SERIES":
            params["with_type"] = "2"
        if s_status == "ended":
            params["with_status"] = "3"
        elif s_status == "ongoing":
            params["with_status"] = "0"

    without_g = []
    if cat == "cartoon":
        g_list = [str(ANIMATION_GENRE_ID)] + [g for g in genres if g != str(ANIMATION_GENRE_ID)]
        params["with_genres"] = ",".join(g_list)
        params["without_keywords"] = ANIME_KEYWORD_ID
        if not is_m:
            without_g.extend(["10763", "10764", "10767"])
    else:
        without_g.append(str(ANIMATION_GENRE_ID))
        if not is_m:
            without_g.extend(["10763", "10764", "10767"])
        if genres:
            params["with_genres"] = ",".join(genres)

    for eg in ex_genres:
        if eg not in without_g:
            without_g.append(eg)
    if without_g:
        params["without_genres"] = ",".join(without_g)

    kw_ids = [kid for code in themes for kid in [resolve_keyword_id(code)] if kid]
    if kw_ids:
        params["with_keywords"] = ",".join(kw_ids)

    iso = COUNTRY_ISO.get(country_key)
    if iso:
        params["with_origin_country"] = iso

    narrow = bool(kw_ids or iso or cat == "cartoon" or (cat == "series" and s_type == "MINI_SERIES"))
    if sort_key == "trend":
        params["sort_by"] = "popularity.desc"
        params["vote_average.gte"] = 6.2
        params["vote_count.gte"] = 15 if narrow else 40
    elif sort_key == "top":
        params["sort_by"] = "vote_average.desc"
        params["vote_average.gte"] = 7.5 if cat == "cartoon" else (7.6 if is_m else 7.7)
        params["vote_count.gte"] = 100 if narrow else (450 if is_m else 200)
    elif sort_key == "new":
        params["sort_by"] = "popularity.desc"
        params["vote_average.gte"] = 6.4
        params["vote_count.gte"] = 20 if narrow else (45 if is_m else 25)
    elif sort_key == "gems":
        params["sort_by"] = "vote_average.desc"
        params["vote_average.gte"] = 7.0
        params["vote_count.gte"] = 30 if narrow else 60
        params["vote_count.lte"] = 1200 if is_m else 600
    else:  # hits
        params["sort_by"] = "vote_count.desc"
        params["vote_average.gte"] = 7.0 if is_m else 7.2
        params["vote_count.gte"] = 60 if narrow else (250 if is_m else 120)

    exclude_jp = cat == "cartoon"
    max_pages = 3 if cat == "cartoon" else 2
    ex_gids = {int(g) for g in ex_genres if str(g).isdigit()}
    items = _query_discover(cat, media, params, max_pages=max_pages, exclude_jp=exclude_jp, ex_gids=ex_gids)

    if len(items) < 5:
        relaxed = dict(params)
        relaxed["vote_count.gte"] = 5 if narrow else 12
        relaxed["vote_average.gte"] = max(5.5, float(relaxed.get("vote_average.gte", 6.5)) - 0.8)
        relaxed.pop("vote_count.lte", None)
        if len(kw_ids) > 1:
            relaxed["with_keywords"] = "|".join(kw_ids)
        extra = _query_discover(cat, media, relaxed, max_pages=2, exclude_jp=exclude_jp, ex_gids=ex_gids)
        seen_ids = {x["id"] for x in items}
        for it in extra:
            if it["id"] not in seen_ids:
                items.append(it)
                seen_ids.add(it["id"])

    if items:
        CACHE.set(ck, items)
    return items


def _extract_watch_lines(d, is_m):
    lines = []
    ru_provs = []
    seen_low = set()

    wp_ru = (((d.get("watch/providers") or {}).get("results") or {}).get("RU")) or {}
    for bucket in ("flatrate", "free", "ads", "rent", "buy"):
        for p in wp_ru.get(bucket) or []:
            name = (p.get("provider_name") or "").strip()
            if name and name.lower() not in seen_low:
                seen_low.add(name.lower())
                ru_provs.append(name)
            if len(ru_provs) >= 4:
                break
        if len(ru_provs) >= 4:
            break

    networks = []
    if not is_m:
        net_seen = set()
        for n in d.get("networks") or []:
            name = (n.get("name") or "").strip()
            low = name.lower()
            if name and low not in net_seen and low not in seen_low:
                net_seen.add(low)
                networks.append(name)
            if len(networks) >= 3:
                break

    if ru_provs:
        lines.append(f"▶️ Смотреть (РФ): {', '.join(ru_provs)}")
    if networks:
        lines.append(f"📡 Площадка: {', '.join(networks)}")
    return lines


def _extract_keywords_ru(d, is_m, existing_genres_low):
    kw_block = d.get("keywords") or {}
    raw_list = (kw_block.get("keywords") if is_m else kw_block.get("results")) or []

    mapped = []
    to_translate = []
    seen = set(existing_genres_low)

    for kw in raw_list:
        name = (kw.get("name") or "").strip()
        low = name.lower()
        if not name or low in _TMDB_NOISE_KW or len(name) > 32:
            continue
        ru = _TMDB_KW_RU.get(low)
        if ru:
            if ru.lower() not in seen:
                seen.add(ru.lower())
                mapped.append(ru)
        elif len(to_translate) < 4:
            to_translate.append(name)
        if len(mapped) >= 5:
            break

    need = max(0, 5 - len(mapped))
    if need > 0 and to_translate:
        tr_list = translate_batch(to_translate[:need], "en", "ru")
        for w in tr_list:
            low = w.lower()
            if w and low not in seen:
                seen.add(low)
                mapped.append(low)
            if len(mapped) >= 5:
                break

    return mapped[:5]


def hydrate_tmdb(item):
    out = dict(item)
    tid = out["tmdb_id"]
    media = out.get("media")
    if not media:
        if out["id"].startswith(("tm:", "tcm:")):
            media = "movie"
        elif out["id"].startswith(("ts:", "tct:")):
            media = "tv"
        else:
            media = "movie" if out["cat"] == "movie" else "tv"

    is_m = media == "movie"
    cat = out["cat"]
    ck = f"detail:tmdb_v8:{cat}:{media}:{tid}"
    cached = CACHE.get(ck)
    if cached is not None:
        out.update(cached)
        return out

    d = _tmdb_get(
        f"/{media}/{tid}",
        {"language": "ru-RU", "append_to_response": "watch/providers,keywords"},
        timeout=8,
    )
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

    if cat == "cartoon":
        badge = "🎨 Мультфильм" if is_m else "🎨 Мультсериал"
    else:
        badge = "🎬 Фильм" if is_m else "📺 Сериал"

    parts = [badge]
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

    g_list = [g["name"].lower() for g in (d.get("genres") or [])[:5] if g.get("name")]
    kw_list = _extract_keywords_ru(d, is_m, g_list)
    countries = ", ".join(
        c.get("name") or c.get("iso_3166_1", "")
        for c in (d.get("production_countries") or [])[:2]
        if c.get("name") or c.get("iso_3166_1")
    )

    extra_parts = []
    if g_list:
        extra_parts.append(f"🏷 Жанры: {', '.join(g_list)}")
    if kw_list:
        extra_parts.append(f"🔖 Теги: {', '.join(kw_list)}")
    if countries:
        extra_parts.append(f"🌍 {countries}")
    extra_parts.extend(_extract_watch_lines(d, is_m))

    overview = (d.get("overview") or "").strip()
    if not overview:
        en_d = _tmdb_get(f"/{media}/{tid}", {"language": "en-US"}, timeout=5)
        en_ov = ((en_d or {}).get("overview") or "").strip()
        if en_ov:
            overview = translate_text(en_ov, "en", "ru", limit=500)

    poster_p = d.get("poster_path")
    if cat == "cartoon":
        kp_q = f"{ru} мультфильм" if is_m else f"{ru} мультсериал"
        trailer_q = f"{ru} {year} {'мультфильм' if is_m else 'мультсериал'} трейлер русский".strip()
    else:
        kp_q = f"{ru} {year}".strip() if is_m else f"{ru} сериал"
        trailer_q = f"{ru} {year} {'трейлер' if is_m else 'сериал трейлер'} русский".strip()

    detail = {
        "title": title,
        "ru_title": ru,
        "orig_title": orig,
        "media": media,
        "meta": " • ".join(parts),
        "extra": "\n".join(extra_parts),
        "desc": trim(overview or "Описание отсутствует.", 440),
        "url": f"{_H}{_KP_WEB_HOST}/index.php?kp_query={quote_plus(kp_q)}",
        "url_label": "🔍 Найти на Кинопоиске",
        "trailer_q": trailer_q,
    }
    if poster_p:
        detail["image"] = f"{TMDB_IMG}{poster_p}"

    CACHE.set(ck, detail)
    out.update(detail)
    return out


def search_tmdb_first(query, cat):
    if not TMDB_API_KEY:
        return None, None

    if cat == "cartoon":
        best = None
        best_media = None
        best_pop = -1.0
        for media in ("movie", "tv"):
            d = _tmdb_get(f"/search/{media}", {"query": query, "language": "ru-RU", "include_adult": "false"})
            for m in (d or {}).get("results") or []:
                if _is_animation(m):
                    pop = float(m.get("popularity") or 0)
                    if pop > best_pop:
                        best_pop = pop
                        best = m
                        best_media = media
                    break
        return best, best_media

    media = "movie" if cat == "movie" else "tv"
    d = _tmdb_get(f"/search/{media}", {"query": query, "language": "ru-RU", "include_adult": "false"})
    results = (d or {}).get("results") or []
    for m in results:
        if not _is_animation(m):
            return m, media
    return (results[0], media) if results else (None, None)


def find_similar_tmdb(query, cat, banned, limit=5, src=None, media=None, ex_genres=None):
    if not TMDB_API_KEY:
        return None, []
    if src is None or media is None:
        src, media = search_tmdb_first(query, cat)
    if not src or not media:
        return None, []

    mid = src["id"]
    src_name = (src.get("title") if media == "movie" else src.get("name")) or query
    today = today_str()
    exclude_jp = (cat == "cartoon") and (not _is_japanese_anime(src))
    ex_gids = {int(g) for g in (ex_genres or []) if str(g).isdigit()}

    collected = []
    seen_ids = {mid}

    for endpoint in ("recommendations", "similar"):
        d = _tmdb_get(f"/{media}/{mid}/{endpoint}", {"language": "ru-RU", "page": 1})
        for m in (d or {}).get("results") or []:
            rid = m.get("id")
            if not rid or rid in seen_ids or not m.get("poster_path"):
                continue
            anim = _is_animation(m)
            if cat == "cartoon":
                if not anim:
                    continue
                if exclude_jp and _is_japanese_anime(m):
                    continue
                prefix = "tcm" if media == "movie" else "tct"
            else:
                if anim:
                    continue
                prefix = "tm" if media == "movie" else "ts"

            if f"{prefix}:{rid}" in banned:
                continue
            if ex_gids and (ex_gids & set(m.get("genre_ids") or ())):
                continue
            date_s = (m.get("release_date") if media == "movie" else m.get("first_air_date")) or ""
            if date_s and date_s > today:
                continue
            if (m.get("vote_count") or 0) < 10:
                continue
            seen_ids.add(rid)
            collected.append(make_tmdb_item(m, cat, media))
            if len(collected) >= limit:
                return src_name, collected

    return src_name, collected[:limit]
