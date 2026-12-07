from concurrent.futures import ThreadPoolExecutor
import time

from core import (
    CACHE,
    KP_API_KEY,
    KP_BASE,
    current_year,
    era_bounds,
    get_session,
    kp_quota_inc,
    log_error,
    trim,
)

_TMDB_TO_KP_GENRE = {
    "боевик и приключения": "боевик",
    "нф и фэнтези": "фантастика",
    "война и политика": "военный",
    "телевизионный фильм": "драма",
    "детский": "детский",
}


def _kp_headers():
    return {"X-API-KEY": KP_API_KEY, "Content-Type": "application/json"}


def _kp_get(path, params=None, timeout=10):
    if not KP_API_KEY:
        return None
    sess = get_session()
    url = f"{KP_BASE}{path}"
    for attempt in range(2):
        try:
            kp_quota_inc()
            r = sess.get(url, params=params, headers=_kp_headers(), timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429 and attempt == 0:
                time.sleep(0.8)
                continue
            log_error("Kinopoisk", f"{path} -> HTTP {r.status_code}")
            return None
        except Exception as e:
            if attempt == 0:
                time.sleep(0.4)
                continue
            log_error("Kinopoisk", e)
    return None


def get_kp_filters():
    ck = "kp_filters_v7"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached
    d = _kp_get("/api/v2.2/films/filters")
    if not d:
        return {"genres": [], "countries_map": {}, "cartoon_id": None}

    skip = {
        "для взрослых", "церемония", "реальное тв", "ток-шоу",
        "новости", "игра", "концерт", "мультфильм", "аниме", "",
    }
    genres = []
    cartoon_id = None
    for g in d.get("genres", []):
        name = (g.get("genre") or "").strip()
        low = name.lower()
        if low == "мультфильм":
            cartoon_id = str(g["id"])
        if name and low not in skip:
            genres.append((str(g["id"]), name.capitalize()))
    genres.sort(key=lambda x: x[1])

    c_map = {}
    wanted = {
        "Россия": "ru",
        "США": "us",
        "Корея Южная": "kr",
        "Великобритания": "gb",
        "Япония": "jp",
        "Франция": "fr",
    }
    for c in d.get("countries", []):
        cname = (c.get("country") or "").strip()
        if cname in wanted:
            c_map[wanted[cname]] = c["id"]

    res = {"genres": genres, "countries_map": c_map, "cartoon_id": cartoon_id}
    CACHE.set(ck, res, ttl=24 * 3600)
    return res


def kp_genre_name(gid):
    if not gid:
        return "Любой"
    for k, v in get_kp_filters()["genres"]:
        if k == str(gid):
            return v
    return "Выбран"


def kp_genre_id_by_name(name):
    if not name:
        return None
    low = name.strip().lower()
    low = _TMDB_TO_KP_GENRE.get(low, low)
    for k, v in get_kp_filters()["genres"]:
        if v.lower() == low:
            return k
    return None


def is_valid_kp_poster(url):
    if not url:
        return False
    low = url.lower()
    return ("no-poster" not in low) and ("no_poster" not in low)


def _kp_genres_lower(m):
    return {(g.get("genre") or "").strip().lower() for g in (m.get("genres") or [])}


def make_kp_item(m, cat):
    fid = m.get("kinopoiskId") or m.get("filmId")
    ru = (m.get("nameRu") or m.get("nameEn") or m.get("nameOriginal") or "Без названия").strip()
    orig = (m.get("nameOriginal") or m.get("nameEn") or "").strip()
    if orig.lower() == ru.lower():
        orig = ""
    title = f"{ru} ({orig})" if orig else ru

    rating = m.get("ratingKinopoisk") or m.get("rating")
    if str(rating).lower() in ("none", "null", ""):
        rating = None
    year = m.get("year")
    if str(year).lower() in ("none", "null", ""):
        year = None

    short_parts = []
    if rating:
        short_parts.append(f"⭐ КП {rating}")
    if year:
        short_parts.append(str(year))
    g_list = [g.get("genre") for g in (m.get("genres") or [])[:2] if g.get("genre")]
    if g_list:
        short_parts.append(", ".join(g_list))

    poster = m.get("posterUrlPreview") or m.get("posterUrl")
    if not is_valid_kp_poster(poster):
        poster = None

    return {
        "id": f"kp:{fid}",
        "source": "kp",
        "cat": cat,
        "kp_id": fid,
        "title": title,
        "ru_title": ru,
        "orig_title": orig,
        "short_meta": " • ".join(short_parts) or "Кинопоиск",
        "image": poster,
        "url": f"https://www.kinopoisk.ru/film/{fid}/",
        "url_label": "🎬 Открыть на Кинопоиске",
        "trailer_q": f"{ru} {year or ''} трейлер русский".strip(),
    }


def _query_kp_pages(cat, params, r_from, y_from, y_to, max_pages=2):
    cy = current_year()
    items = []
    seen_ids = set()
    for page in range(1, max_pages + 1):
        params["page"] = page
        data = _kp_get("/api/v2.2/films", params=params)
        if not data:
            break
        chunk = data.get("items", [])
        for m in chunk:
            fid = m.get("kinopoiskId")
            if not fid or fid in seen_ids:
                continue
            name_ru = (m.get("nameRu") or "").strip()
            if len(name_ru) < 2:
                continue

            # Разделение категорий: в фильмах/сериалах нет мультиков и аниме, в мультиках нет аниме
            gset = _kp_genres_lower(m)
            if cat in ("movie", "series") and (gset & {"мультфильм", "аниме"}):
                continue
            if cat == "cartoon" and ("аниме" in gset):
                continue

            rk = m.get("ratingKinopoisk")
            yr = m.get("year")
            poster = m.get("posterUrlPreview") or m.get("posterUrl")
            if rk is None or yr is None or not is_valid_kp_poster(poster):
                continue
            try:
                rk_f = float(rk)
                yr_i = int(yr)
            except (ValueError, TypeError):
                continue
            if rk_f < r_from or yr_i > cy or yr_i < y_from or yr_i > y_to:
                continue

            seen_ids.add(fid)
            items.append(make_kp_item(m, cat))

        total_pages = data.get("totalPages", 1) or 1
        if page >= total_pages or len(items) >= 35:
            break
    return items


def fetch_kp_pool(cat, flt, genre_override=None):
    if not KP_API_KEY:
        return []

    if cat == "movie":
        f_type = "FILM"
    elif cat == "series":
        f_type = flt.get("s_type", "TV_SERIES")
    else:
        f_type = "FILM" if flt.get("c_type", "movie") == "movie" else "TV_SERIES"

    if cat == "cartoon":
        genre = get_kp_filters().get("cartoon_id")
        if not genre:
            return []
    else:
        genre = genre_override if genre_override is not None else flt.get("kp_genre")

    country_key = flt.get("kp_country", "any")
    era = flt.get("era", "any")
    sort_key = flt.get("kp_sort", "hits")

    ck = f"kp_v7:{cat}:{f_type}:{genre}:{country_key}:{era}:{sort_key}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached

    cy = current_year()
    y_from, y_to = era_bounds(era)
    r_from, r_to = 7.4, 10.0

    if sort_key == "top":
        r_from = 7.9
    elif sort_key == "new":
        r_from = 6.7
        if era == "any":
            y_from, y_to = cy - 1, cy
    elif sort_key == "gems":
        r_from, r_to = 7.0, 7.6

    params = {
        "type": f_type,
        "order": "NUM_VOTE",
        "ratingFrom": r_from,
        "ratingTo": r_to,
        "yearFrom": y_from,
        "yearTo": y_to,
    }
    if genre:
        params["genres"] = int(genre)
    if country_key != "any":
        cid = get_kp_filters()["countries_map"].get(country_key)
        if cid:
            params["countries"] = cid

    items = _query_kp_pages(cat, dict(params), r_from, y_from, y_to, max_pages=2)
    if len(items) < 5 and r_from >= 7.4:
        params["ratingFrom"] = 6.8
        extra = _query_kp_pages(cat, dict(params), 6.8, y_from, y_to, max_pages=1)
        seen_ids = {x["id"] for x in items}
        for it in extra:
            if it["id"] not in seen_ids:
                items.append(it)
                seen_ids.add(it["id"])

    if items:
        CACHE.set(ck, items)
    return items


def fetch_kp_sources(fid):
    ck = f"kp_src:{fid}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached
    d = _kp_get(f"/api/v2.2/films/{fid}/external_sources", params={"page": 1}, timeout=6)
    platforms = []
    seen = set()
    for it in (d or {}).get("items") or []:
        name = (it.get("platform") or "").strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            platforms.append(name)
        if len(platforms) >= 4:
            break
    if d is not None:
        CACHE.set(ck, platforms, ttl=12 * 3600)
    return platforms


def hydrate_kp(item, with_sources=True):
    out = dict(item)
    fid = out["kp_id"]
    ck = f"detail:kp_v7:{out['cat']}:{fid}"
    cached_detail = CACHE.get(ck)
    cached_src = CACHE.get(f"kp_src:{fid}") if with_sources else []

    if cached_detail is None and with_sources and cached_src is None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_det = pool.submit(_kp_get, f"/api/v2.2/films/{fid}", None, 8)
            f_src = pool.submit(fetch_kp_sources, fid)
            d = f_det.result()
            sources = f_src.result()
    else:
        d = None if cached_detail is not None else _kp_get(f"/api/v2.2/films/{fid}", timeout=8)
        sources = (cached_src if cached_src is not None else fetch_kp_sources(fid)) if with_sources else []

    if cached_detail is not None:
        detail = dict(cached_detail)
    elif d:
        ru = (d.get("nameRu") or out.get("ru_title") or out["title"]).strip()
        orig = (d.get("nameOriginal") or "").strip()
        if orig.lower() == ru.lower():
            orig = ""
        title = f"{ru} ({orig})" if orig else ru

        if out["cat"] == "cartoon":
            badge = "🎨 Мультсериал" if d.get("serial") else "🎨 Мультфильм"
        else:
            badge = "🎬 Фильм" if out["cat"] == "movie" else "📺 Сериал"

        parts = [badge]
        short_parts = []
        if d.get("ratingKinopoisk"):
            parts.append(f"⭐ КП {d['ratingKinopoisk']}")
            short_parts.append(f"⭐ КП {d['ratingKinopoisk']}")
        if d.get("ratingImdb"):
            parts.append(f"IMDb {d['ratingImdb']}")
        if d.get("year"):
            parts.append(f"📅 {d['year']}")
            short_parts.append(str(d["year"]))
        if d.get("filmLength"):
            parts.append(f"⏱ {d['filmLength']} мин")

        g_list = [g["genre"] for g in (d.get("genres") or [])[:3] if g.get("genre")]
        c_list = [c["country"] for c in (d.get("countries") or [])[:2] if c.get("country")]
        if c_list:
            short_parts.append(c_list[0])
        if g_list:
            short_parts.append(g_list[0])

        extra_parts = []
        if g_list:
            extra_parts.append(f"🏷 {', '.join(g_list)}")
        if c_list:
            extra_parts.append(f"🌍 {', '.join(c_list)}")

        poster = d.get("posterUrlPreview") or d.get("posterUrl")
        detail = {
            "title": title,
            "ru_title": ru,
            "orig_title": orig,
            "short_meta": " • ".join(short_parts) or out.get("short_meta", "Кинопоиск"),
            "meta": " • ".join(parts),
            "extra_base": "\n".join(extra_parts),
            "desc": trim(d.get("description") or d.get("shortDescription") or "Описание отсутствует.", 440),
            "url": d.get("webUrl") or out["url"],
            "trailer_q": f"{ru} {d.get('year') or ''} трейлер русский".strip(),
            "_genres_low": [g.lower() for g in g_list],
        }
        if is_valid_kp_poster(poster):
            detail["image"] = poster
        CACHE.set(ck, detail)
    else:
        out["meta"] = out.get("short_meta", "Кинопоиск")
        out["desc"] = "Описание временно недоступно — открой страницу на Кинопоиске."
        return out

    extra_lines = [detail["extra_base"]] if detail.get("extra_base") else []
    if sources:
        extra_lines.append(f"▶️ Смотреть: {', '.join(sources)}")
    detail["extra"] = "\n".join(extra_lines)

    out.update(detail)
    return out


def find_similar_kp(query, cat, banned, limit=5):
    if not KP_API_KEY:
        return None, []
    res = _kp_get("/api/v2.1/films/search-by-keyword", params={"keyword": query, "page": 1})
    films = (res or {}).get("films", [])
    if not films:
        return None, []

    if cat == "cartoon":
        src = next((f for f in films if "мультфильм" in _kp_genres_lower(f)), films[0])
    else:
        wanted_types = {"FILM"} if cat == "movie" else {"TV_SERIES", "MINI_SERIES"}
        src = next(
            (f for f in films if f.get("type") in wanted_types and not (_kp_genres_lower(f) & {"мультфильм", "аниме"})),
            films[0],
        )

    fid = src.get("filmId")
    src_name = src.get("nameRu") or src.get("nameEn") or query

    sim_res = _kp_get(f"/api/v2.2/films/{fid}/similars")
    sims = (sim_res or {}).get("items", [])
    raw_cands = [
        make_kp_item(m, cat)
        for m in sims
        if f"kp:{m.get('filmId')}" not in banned and is_valid_kp_poster(m.get("posterUrlPreview") or m.get("posterUrl"))
    ][: limit + 2]

    if raw_cands:
        with ThreadPoolExecutor(max_workers=min(5, len(raw_cands))) as pool:
            hydrated = list(pool.map(lambda it: hydrate_kp(it, with_sources=False), raw_cands))
        cands = []
        for it in hydrated:
            gset = set(it.get("_genres_low") or [])
            if cat in ("movie", "series") and (gset & {"мультфильм", "аниме"}):
                continue
            if cat == "cartoon" and ("аниме" in gset):
                continue
            cands.append(it)
            if len(cands) >= limit:
                break
        return src_name, cands

    return src_name, []
