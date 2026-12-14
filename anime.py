from concurrent.futures import ThreadPoolExecutor
import threading
import time

from core import (
    ANILIST_URL,
    CACHE,
    SHIKI_BASE,
    SHIKI_HEADERS,
    clean_bbcode,
    current_year,
    era_bounds,
    get_session,
    is_mostly_russian,
    log_error,
    translate_batch,
    translate_text,
    trim,
)

_H = "https" + "://"
_ANILIST_HOST = ".".join(("anilist", "co"))

ANIME_GENRES = [
    ("g:Action", "⚡ Экшен"),
    ("g:Fantasy", "🧙 Фэнтези"),
    ("g:Sci-Fi", "🚀 Фантастика"),
    ("g:Adventure", "🗺 Приключения"),
    ("g:Comedy", "😂 Комедия"),
    ("g:Drama", "🎭 Драма"),
    ("g:Mystery", "🕵️ Детектив"),
    ("g:Thriller", "🔪 Триллер"),
    ("g:Psychological", "🧠 Психология"),
    ("g:Romance", "❤️ Романтика"),
    ("g:Supernatural", "👁 Сверхъестественное"),
    ("g:Horror", "👻 Ужасы"),
    ("g:Slice of Life", "☕ Повседневность"),
    ("g:Ecchi", "🌶 Этти"),
    ("g:Mecha", "🤖 Меха"),
    ("g:Sports", "🏆 Спорт"),
    ("g:Music", "🎵 Музыка"),
    ("g:Mahou Shoujo", "✨ Махо-сёдзё"),
]

ANIME_THEMES = [
    ("t:Isekai", "🌀 Исэкай"),
    ("t:Reincarnation", "♻️ Перерождение"),
    ("t:Female Harem", "💘 Гарем"),
    ("t:Male Harem", "💐 Обратный гарем"),
    ("t:Seinen", "🩸 Сэйнэн"),
    ("t:Shounen", "🔥 Сёнен"),
    ("t:Shoujo", "🌸 Сёдзё"),
    ("t:Josei", "🍷 Дзёсэй"),
    ("t:Cyberpunk", "🌆 Киберпанк"),
    ("t:Post-Apocalyptic", "☢️ Постапокалипсис"),
    ("t:Time Manipulation", "⏳ Петли времени"),
    ("t:Survival", "🏕 Выживание"),
    ("t:Video Games", "🎮 Игры / LitRPG"),
    ("t:Virtual World", "🕶 Виртуальный мир"),
    ("t:Dungeon", "🏰 Подземелья"),
    ("t:Magic", "🪄 Магия"),
    ("t:Demons", "😈 Демоны"),
    ("t:Vampire", "🧛 Вампиры"),
    ("t:Martial Arts", "🥋 Боевые искусства"),
    ("t:Super Power", "⚡ Суперсилы"),
    ("t:Anti-Hero", "🖤 Антигерой"),
    ("t:Detective", "🔍 Расследования"),
    ("t:Crime", "🔫 Криминал"),
    ("t:Gambling", "🎰 Азартные игры"),
    ("t:School", "🏫 Школа"),
    ("t:Work", "💼 Работа / Карьера"),
    ("t:Military", "🎖 Военное"),
    ("t:Historical", "📜 Историческое"),
    ("t:Space", "🌌 Космос"),
    ("t:Parody", "🤡 Пародия"),
    ("t:Iyashikei", "🍵 Чилл / Иясикэй"),
    ("t:Gore", "💀 Жесть / Gore"),
    ("t:Tragedy", "💔 Трагедия"),
    ("t:Food", "🍜 Кулинария"),
]

ANIME_TAG_MAP = dict(ANIME_GENRES + ANIME_THEMES)

_LEGACY_ANIME_TAGS = {
    "t:Harem": "t:Female Harem",
    "t:Reverse Harem": "t:Male Harem",
}


def _plain_label(lbl):
    parts = lbl.split(" ", 1)
    return parts[1].strip() if len(parts) == 2 else lbl.strip()


_ANIME_GENRE_RU = {k[2:]: _plain_label(v) for k, v in ANIME_GENRES}
_ANIME_THEME_RU = {k[2:]: _plain_label(v) for k, v in ANIME_THEMES}
_ANIME_THEME_RU.update({
    "Harem": "Гарем",
    "Reverse Harem": "Обратный гарем",
    "Swordplay": "Мечи",
    "Revenge": "Месть",
    "Conspiracy": "Заговор",
    "Mythology": "Мифология",
    "Urban Fantasy": "Городское фэнтези",
    "Dark Fantasy": "Тёмное фэнтези",
    "Cultivation": "Культивация",
    "Monsters": "Монстры",
    "Youkai": "Ёкаи",
    "Aliens": "Пришельцы",
    "Dystopian": "Антиутопия",
    "Politics": "Политика",
    "War": "Война",
    "Assassins": "Убийцы",
    "Yakuza": "Якудза",
    "Mafia": "Мафия",
    "Battle Royale": "Королевская битва",
    "Coming of Age": "Взросление",
    "Philosophy": "Философия",
    "Samurai": "Самураи",
    "Ninja": "Ниндзя",
    "Pirates": "Пираты",
    "Steampunk": "Стимпанк",
    "Robots": "Роботы",
    "Dragons": "Драконы",
    "Elves": "Эльфы",
    "Time Skip": "Таймскип",
    "Memory Manipulation": "Манипуляции памятью",
    "Espionage": "Шпионаж",
    "Economics": "Экономика",
    "Family Life": "Семья",
})

_ANIME_NOISE_TAGS = {
    "Male Protagonist",
    "Female Protagonist",
    "Primarily Male Cast",
    "Primarily Female Cast",
    "Primarily Teen Cast",
    "Primarily Adult Cast",
    "Primarily Child Cast",
    "Ensemble Cast",
    "Foreign",
    "Full CGI",
    "CGI",
    "3D",
    "4-koma",
    "Flash",
    "Full Color",
    "Meta",
    "Episodic",
    "Achronological Order",
}

ANILIST_QUERY = """
query (
  $page: Int,
  $genres: [String],
  $tags: [String],
  $exGenres: [String],
  $exTags: [String],
  $minScore: Int,
  $formats: [MediaFormat],
  $statuses: [MediaStatus],
  $startGreater: FuzzyDateInt,
  $startLesser: FuzzyDateInt,
  $sort: [MediaSort]
) {
  Page(page: $page, perPage: 40) {
    media(
      type: ANIME,
      isAdult: false,
      sort: $sort,
      genre_in: $genres,
      tag_in: $tags,
      genre_not_in: $exGenres,
      tag_not_in: $exTags,
      averageScore_greater: $minScore,
      format_in: $formats,
      status_in: $statuses,
      startDate_greater: $startGreater,
      startDate_lesser: $startLesser
    ) {
      id
      idMal
      title { romaji english }
      averageScore
      seasonYear
      episodes
      format
      status
      genres
      tags { name rank isMediaSpoiler }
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
    recommendations(sort: RATING_DESC, perPage: 20) {
      nodes {
        mediaRecommendation {
          id
          idMal
          title { romaji english }
          averageScore
          seasonYear
          episodes
          format
          status
          genres
          tags { name rank isMediaSpoiler }
          coverImage { large }
          description(asHtml: false)
          siteUrl
        }
      }
    }
  }
}
"""

# ---------- Circuit Breaker для Shikimori ----------

_SHIKI_LOCK = threading.Lock()
_SHIKI_FAILS = 0
_SHIKI_BLOCKED_UNTIL = 0.0


def _shiki_allowed():
    with _SHIKI_LOCK:
        return time.time() >= _SHIKI_BLOCKED_UNTIL


def _shiki_ok():
    global _SHIKI_FAILS, _SHIKI_BLOCKED_UNTIL
    with _SHIKI_LOCK:
        _SHIKI_FAILS = 0
        _SHIKI_BLOCKED_UNTIL = 0.0


def _shiki_fail(reason):
    global _SHIKI_FAILS, _SHIKI_BLOCKED_UNTIL
    with _SHIKI_LOCK:
        _SHIKI_FAILS += 1
        if _SHIKI_FAILS >= 3:
            _SHIKI_BLOCKED_UNTIL = time.time() + 600
            log_error("Shikimori", f"Пауза 10 мин после 3 сбоев ({reason})")


def shiki_breaker_status():
    with _SHIKI_LOCK:
        rem = int(_SHIKI_BLOCKED_UNTIL - time.time())
        if rem > 0:
            return f"пауза ({rem} сек)"
        return "активен"


def fetch_shiki_brief(mal_id):
    if not mal_id:
        return None
    ck = f"shiki_brief_v8:{mal_id}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached
    if not _shiki_allowed():
        return None
    try:
        r = get_session().get(
            f"{SHIKI_BASE}/api/animes/{mal_id}",
            headers=SHIKI_HEADERS,
            timeout=1.6,
        )
        if r.status_code == 200:
            _shiki_ok()
            sd = r.json()
            url_path = sd.get("url") or ""
            shiki_genres = [
                (g.get("russian") or g.get("name") or "").strip()
                for g in (sd.get("genres") or [])
                if (g.get("russian") or g.get("name"))
            ]
            brief = {
                "ru": (sd.get("russian") or "").strip(),
                "orig": (sd.get("name") or "").strip(),
                "desc": clean_bbcode(sd.get("description") or ""),
                "url": (SHIKI_BASE + url_path) if url_path.startswith("/") else url_path,
                "genres": shiki_genres,
            }
            CACHE.set(ck, brief, ttl=12 * 3600)
            return brief
        if r.status_code in (403, 429, 502, 503):
            _shiki_fail(f"HTTP {r.status_code}")
    except Exception as e:
        _shiki_fail(e)
    return None


def anime_tag_name(code):
    code = _LEGACY_ANIME_TAGS.get(code, code)
    return ANIME_TAG_MAP.get(code, code)


def _clean_anilist_tags(raw_tags):
    ordered = sorted(raw_tags or [], key=lambda t: t.get("rank") or 0, reverse=True)
    res = []
    for t in ordered:
        if t.get("isMediaSpoiler"):
            continue
        if (t.get("rank") or 0) < 60:
            continue
        name = (t.get("name") or "").strip()
        if not name or name in _ANIME_NOISE_TAGS:
            continue
        if name not in res:
            res.append(name)
        if len(res) >= 8:
            break
    return res


def _build_short_tags(genres_en, tags_en):
    out = []
    seen = set()
    for g in (genres_en or [])[:3]:
        lbl = _ANIME_GENRE_RU.get(g, g)
        if lbl.lower() not in seen:
            seen.add(lbl.lower())
            out.append(lbl)
    for t in tags_en or []:
        lbl = _ANIME_THEME_RU.get(t)
        if lbl and lbl.lower() not in seen:
            seen.add(lbl.lower())
            out.append(lbl)
        if len(out) >= 4:
            break
    return ", ".join(out[:4])


def make_anilist_item(a):
    t_en = (a.get("title") or {}).get("english") or ""
    t_ro = (a.get("title") or {}).get("romaji") or ""
    base = (t_en or t_ro or "Без названия").strip()
    orig = t_ro.strip() if (t_ro and t_ro.lower() != base.lower()) else ""
    display = f"{base} ({orig})" if orig else base

    score = round(a["averageScore"] / 10, 1) if a.get("averageScore") else None
    year = a.get("seasonYear")
    eps = a.get("episodes")
    fmt = a.get("format")
    if fmt == "MOVIE":
        fmt_lbl = "Полнометражка"
    elif eps:
        fmt_lbl = f"{eps} сер."
    else:
        fmt_lbl = "Онгоинг" if a.get("status") == "RELEASING" else (fmt or "TV")

    st_lbl = "Онгоинг" if a.get("status") == "RELEASING" else "Вышло"
    short_parts = []
    if score:
        short_parts.append(f"⭐ {score}")
    if year:
        short_parts.append(str(year))
    short_parts.append(fmt_lbl)

    meta_parts = ["⛩ Аниме"]
    if score:
        meta_parts.append(f"⭐ {score}")
    if year:
        meta_parts.append(f"📅 {year}")
    meta_parts.append(f"🎞 {fmt_lbl}")
    meta_parts.append(st_lbl)

    genres_en = a.get("genres") or []
    tags_en = _clean_anilist_tags(a.get("tags"))

    return {
        "id": f"anime:{a['id']}",
        "cat": "anime",
        "mal_id": a.get("idMal"),
        "title": display,
        "ru_title": base,
        "orig_title": orig or base,
        "base_title": base,
        "short_meta": " • ".join(short_parts),
        "short_tags": _build_short_tags(genres_en, tags_en),
        "meta": " • ".join(meta_parts),
        "genres_en": genres_en,
        "tags_en": tags_en,
        "raw_desc": a.get("description") or "",
        "image": (a.get("coverImage") or {}).get("large"),
        "url": a.get("siteUrl") or f"{_H}{_ANILIST_HOST}/anime/{a['id']}",
        "url_label": "⛩ Открыть на AniList",
        "trailer_q": f"{base} anime trailer",
    }


def _apply_shiki_title(item, brief):
    out = dict(item)
    if brief:
        if brief.get("ru"):
            ru = brief["ru"]
            orig = brief.get("orig") or out.get("base_title") or ""
            if orig.lower() == ru.lower():
                orig = ""
            out["title"] = f"{ru} ({orig})" if orig else ru
            out["ru_title"] = ru
            out["orig_title"] = orig
            out["trailer_q"] = f"{ru} аниме трейлер"
            if brief.get("url"):
                out["url"] = brief["url"]
                out["url_label"] = "⛩ Открыть на Shikimori"
        if brief.get("genres") and not out.get("short_tags"):
            out["short_tags"] = ", ".join(brief["genres"][:4])
    return out


def enrich_anime_batch(items):
    """Параллельно русифицирует названия аниме в списке Топ-5 через Shikimori."""
    if not items or not _shiki_allowed():
        return [dict(x) for x in items]
    with ThreadPoolExecutor(max_workers=min(5, len(items))) as pool:
        briefs = list(pool.map(lambda it: fetch_shiki_brief(it.get("mal_id")), items))
    return [_apply_shiki_title(it, br) for it, br in zip(items, briefs)]


def _query_anilist(vars_dict):
    results = []
    seen = set()
    sess = get_session()
    for p in (1, 2):
        v = dict(vars_dict)
        v["page"] = p
        try:
            r = sess.post(
                ANILIST_URL,
                json={"query": ANILIST_QUERY, "variables": v},
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                timeout=10,
            )
            if r.status_code != 200:
                log_error("AniList", f"HTTP {r.status_code}: {r.text[:140]}")
                break
            chunk = (((r.json().get("data") or {}).get("Page") or {}).get("media")) or []
            for a in chunk:
                aid = a.get("id")
                if aid and aid not in seen:
                    seen.add(aid)
                    results.append(make_anilist_item(a))
            if len(chunk) < 35:
                break
        except Exception as e:
            log_error("AniList", e)
            break
    return results


def fetch_anime_pool(flt):
    sel = sorted({_LEGACY_ANIME_TAGS.get(t, t) for t in (flt.get("tags") or [])})
    ex_sel = sorted({_LEGACY_ANIME_TAGS.get(t, t) for t in (flt.get("ex_tags") or [])})
    a_kind = flt.get("a_kind", "any")
    a_status = flt.get("a_status", "any")
    era = flt.get("era", "any")
    a_sort = flt.get("a_sort", "pop")

    ck = f"anilist_v10:{','.join(sel)}:{','.join(ex_sel)}:{a_kind}:{a_status}:{era}:{a_sort}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached

    genres = [t[2:] for t in sel if t.startswith("g:")]
    tags = [t[2:] for t in sel if t.startswith("t:")]
    ex_genres = [t[2:] for t in ex_sel if t.startswith("g:")]
    ex_tags = [t[2:] for t in ex_sel if t.startswith("t:")]

    cy = current_year()
    y_from, y_to = era_bounds(era)

    if a_sort == "top":
        sort_val, min_score = ["SCORE_DESC"], 79
    elif a_sort == "new":
        sort_val, min_score = ["POPULARITY_DESC"], 69
        if era == "any":
            y_from, y_to = cy - 1, cy
    else:
        sort_val, min_score = ["POPULARITY_DESC"], 74

    vars_dict = {
        "sort": sort_val,
        "minScore": min_score,
        "startLesser": (y_to + 1) * 10000 + 101,
    }
    if era != "any" or a_sort == "new":
        vars_dict["startGreater"] = (y_from - 1) * 10000 + 1231
    if genres:
        vars_dict["genres"] = genres
    if tags:
        vars_dict["tags"] = tags
    if ex_genres:
        vars_dict["exGenres"] = ex_genres
    if ex_tags:
        vars_dict["exTags"] = ex_tags

    if a_kind == "tv":
        vars_dict["formats"] = ["TV"]
    elif a_kind == "movie":
        vars_dict["formats"] = ["MOVIE"]
    elif a_kind == "ova":
        vars_dict["formats"] = ["OVA", "ONA"]

    if a_status == "released":
        vars_dict["statuses"] = ["FINISHED"]
    elif a_status == "ongoing":
        vars_dict["statuses"] = ["RELEASING"]
    else:
        vars_dict["statuses"] = ["FINISHED", "RELEASING"]

    items = _query_anilist(vars_dict)

    if len(items) < 5 and min_score > 60:
        vars_dict["minScore"] = 60
        extra = _query_anilist(vars_dict)
        seen_ids = {x["id"] for x in items}
        for it in extra:
            if it["id"] not in seen_ids:
                items.append(it)
                seen_ids.add(it["id"])

    if items:
        CACHE.set(ck, items)
    return items


def _resolve_anime_themes_ru(tags_en, shiki_genres, genres_ru):
    seen = {g.lower() for g in genres_ru}
    themes = []
    to_translate = []

    for t in tags_en or []:
        ru = _ANIME_THEME_RU.get(t)
        if ru:
            if ru.lower() not in seen:
                seen.add(ru.lower())
                themes.append(ru)
        elif len(to_translate) < 3:
            to_translate.append(t)
        if len(themes) >= 6:
            break

    for sg in shiki_genres or []:
        if sg.lower() not in seen:
            seen.add(sg.lower())
            themes.append(sg)
        if len(themes) >= 6:
            break

    need = max(0, 6 - len(themes))
    if need > 0 and to_translate:
        for w in translate_batch(to_translate[:need], "en", "ru"):
            if w and w.lower() not in seen:
                seen.add(w.lower())
                themes.append(w)
            if len(themes) >= 6:
                break

    return themes[:6]


def hydrate_anime(item):
    out = dict(item)
    ck = f"detail_v8:{out['id']}"
    cached = CACHE.get(ck)
    if cached is not None:
        out.update(cached)
        return out

    brief = fetch_shiki_brief(out.get("mal_id"))
    out = _apply_shiki_title(out, brief)

    desc = ""
    if brief and brief.get("desc"):
        desc = trim(brief["desc"], 460)
    elif out.get("raw_desc"):
        desc = translate_text(out["raw_desc"], "en", "ru")

    genres_ru = [_ANIME_GENRE_RU.get(g, g) for g in (out.get("genres_en") or [])[:5]]
    themes_ru = _resolve_anime_themes_ru(
        out.get("tags_en"),
        (brief or {}).get("genres"),
        genres_ru,
    )

    extra_parts = []
    if genres_ru:
        extra_parts.append(f"🏷 Жанры: {', '.join(genres_ru)}")
    if themes_ru:
        extra_parts.append(f"🔖 Теги: {', '.join(themes_ru)}")

    detail = {
        "title": out["title"],
        "ru_title": out["ru_title"],
        "orig_title": out.get("orig_title", ""),
        "url": out["url"],
        "url_label": out["url_label"],
        "trailer_q": out["trailer_q"],
        "extra": "\n".join(extra_parts),
        "desc": desc or "Описание отсутствует.",
    }
    if desc:
        CACHE.set(ck, detail)
    out.update(detail)
    return out


def find_similar_anime(query, banned, limit=5, ex_tags=None):
    ex_norm = {_LEGACY_ANIME_TAGS.get(t, t) for t in (ex_tags or [])}
    ex_g_set = {t[2:] for t in ex_norm if t.startswith("g:")}
    ex_t_set = {t[2:] for t in ex_norm if t.startswith("t:")}

    search_q = query
    if is_mostly_russian(query):
        resolved = None
        if _shiki_allowed():
            try:
                rs = get_session().get(
                    f"{SHIKI_BASE}/api/animes",
                    params={"search": query, "limit": 1},
                    headers=SHIKI_HEADERS,
                    timeout=1.8,
                )
                if rs.status_code == 200 and rs.json():
                    _shiki_ok()
                    resolved = rs.json()[0].get("name")
            except Exception as e:
                _shiki_fail(e)
        search_q = resolved or translate_text(query, "ru", "en", 120)

    try:
        r = get_session().post(
            ANILIST_URL,
            json={"query": ANILIST_SIMILAR_QUERY, "variables": {"search": search_q}},
            headers={"Content-Type": "application/json", "Accept": "application/json"},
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
            if not rec or f"anime:{rec['id']}" in banned:
                continue
            if ex_g_set and (set(rec.get("genres") or ()) & ex_g_set):
                continue
            if ex_t_set:
                rec_tags = {
                    (t.get("name") or "").strip()
                    for t in (rec.get("tags") or ())
                    if (t.get("rank") or 0) >= 50
                }
                if rec_tags & ex_t_set:
                    continue
            res.append(make_anilist_item(rec))
            if len(res) >= limit:
                break
        return src_name, enrich_anime_batch(res)
    except Exception as e:
        log_error("AniListSimilar", e)
        return None, []
