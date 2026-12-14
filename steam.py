from concurrent.futures import ThreadPoolExecutor
import html
import json
import random
import re

from core import (
    CACHE,
    HEADERS,
    clean_html,
    current_year,
    get_session,
    log_error,
    translate_text,
)

_H = "https" + "://"
_STEAM_HOST = ".".join(("store", "steampowered", "com"))
_GS_HOST = ".".join(("gamestatus", "info"))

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

_UNRELEASED_MARKERS = (
    "скоро",
    "coming soon",
    "to be announced",
    "tba",
    "анонс",
    "объяв",
    "квартал",
    "q1 ",
    "q2 ",
    "q3 ",
    "q4 ",
)

_NSFW_TAG_MARKERS = (
    "хентай",
    "нагота",
    "сексуальн",
    "nsfw",
    "эротик",
    "эроге",
    "порно",
    "только для взрослых",
    "hentai",
    "nudity",
    "sexual",
    "eroge",
    "adult only",
)

_NSFW_TITLE_MARKERS = (
    "hentai",
    "хентай",
    "nsfw",
    "porn",
    "порно",
    "eroge",
    "эроге",
    "xxx",
)


def _is_nsfw_tag_name(name):
    low = (name or "").lower()
    return any(m in low for m in _NSFW_TAG_MARKERS)


def _is_nsfw_title(title):
    low = (title or "").lower()
    return any(m in low for m in _NSFW_TITLE_MARKERS)


def get_steam_all_tags():
    ck = "steam_all_tags_ru"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached
    try:
        r = get_session().get(
            f"{_H}{_STEAM_HOST}/tagdata/populartags/russian",
            headers=HEADERS,
            timeout=10,
        )
        if r.status_code == 200:
            raw = r.json()
            tags = [(str(t["tagid"]), t["name"]) for t in raw if t.get("tagid") and t.get("name")]
            if tags:
                CACHE.set(ck, tags, ttl=24 * 3600)
                return tags
    except Exception as e:
        log_error("SteamTags", e)
    return CURATED_STEAM_TAGS


def get_steam_nsfw_tag_ids():
    return {tid for tid, name in get_steam_all_tags() if _is_nsfw_tag_name(name)}


def steam_tag_name(tid):
    tid = str(tid)
    for k, v in CURATED_STEAM_TAGS:
        if k == tid:
            return v
    for k, v in get_steam_all_tags():
        if k == tid:
            return v
    return f"Тег #{tid}"


def parse_price_num(price_str):
    if not price_str:
        return None
    low = price_str.lower()
    if "бесплат" in low or "free" in low:
        return 0.0
    compact = re.sub(r"[\s\u00a0]+", "", price_str)
    m = re.search(r"(\d+(?:[.,]\d+)*)", compact)
    if not m:
        return None
    num = m.group(1)
    if re.search(r"[.,]\d{2}$", num):
        int_part, dec_part = num[:-3], num[-2:]
        int_part = re.sub(r"[.,]", "", int_part)
        num = f"{int_part}.{dec_part}"
    else:
        num = re.sub(r"[.,]", "", num)
    try:
        return float(num)
    except ValueError:
        return None


def is_unreleased_date(date_str):
    if not date_str:
        return False
    low = date_str.lower()
    if any(m in low for m in _UNRELEASED_MARKERS):
        return True
    cy = current_year()
    for ym in re.findall(r"\b(20\d{2})\b", date_str):
        if int(ym) > cy:
            return True
    return False


def parse_steam_search_html(raw_html):
    games = []
    tag_map = dict(get_steam_all_tags())
    chunks = raw_html.split(f'<a href="{_H}{_STEAM_HOST}/app/')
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
        if is_unreleased_date(rel_date):
            continue

        review_pct = None
        m_tip = re.search(r'data-tooltip-html="([^"]+)"', chunk)
        if m_tip:
            m_pct = re.search(r"(\d+)%", html.unescape(m_tip.group(1)))
            if m_pct:
                review_pct = int(m_pct.group(1))

        price_str = ""
        m_price = re.search(r'<div class="discount_final_price[^"]*"[^>]*>(.*?)</div>', chunk, re.S)
        if m_price:
            price_str = clean_html(m_price.group(1))

        discount_str = ""
        m_disc = re.search(r'<div class="discount_pct"[^>]*>(.*?)</div>', chunk, re.S)
        if m_disc:
            discount_str = clean_html(m_disc.group(1))

        if not price_str and review_pct is None:
            continue

        tag_ids = []
        tag_names = []
        m_tags = re.search(r'data-ds-tagids="\[([\d,\s]+)\]"', chunk[:2000])
        if m_tags:
            for raw_tid in m_tags.group(1).split(","):
                tid = raw_tid.strip()
                if not tid:
                    continue
                if tid not in tag_ids:
                    tag_ids.append(tid)
                tname = tag_map.get(tid)
                if tname and tname not in tag_names and len(tag_names) < 4:
                    tag_names.append(tname)

        price_num = parse_price_num(price_str)
        is_free = price_num == 0.0

        short_parts = []
        if review_pct is not None:
            short_parts.append(f"⭐ {review_pct}%")
        if price_str:
            p_lbl = f"{price_str} ({discount_str})" if discount_str else price_str
            short_parts.append(p_lbl)
        if rel_date:
            short_parts.append(rel_date)

        games.append({
            "id": f"game:{appid}",
            "cat": "game",
            "appid": appid,
            "title": title,
            "ru_title": title,
            "orig_title": "",
            "review_pct": review_pct,
            "price_num": price_num,
            "is_free": is_free,
            "has_discount": bool(discount_str),
            "tag_ids": tag_ids,
            "short_meta": " • ".join(short_parts) or "Steam",
            "short_tags": ", ".join(tag_names),
            "url": f"{_H}{_STEAM_HOST}/app/{appid}/",
            "url_label": "🎮 Открыть в Steam",
            "trailer_q": f"{title} gameplay trailer",
        })
    return games


def fetch_steam_search(tags, g_region, g_price, g_mode, g_sort, ex_tags=None, hide_nsfw=True):
    tags_str = ",".join(sorted(str(t) for t in (tags or []) if str(t)))
    ex_clean = sorted({str(t) for t in (ex_tags or []) if str(t)})
    nsfw_flag = 1 if hide_nsfw else 0
    ck = f"steam_v10:{g_region}:{tags_str}:{','.join(ex_clean)}:{nsfw_flag}:{g_price}:{g_mode}:{g_sort}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached

    blocked_ids = set(ex_clean)
    if hide_nsfw:
        blocked_ids |= get_steam_nsfw_tag_ids()

    params = {
        "query": "",
        "count": 50,
        "infinite": 1,
        "category1": 998,
        "cc": g_region,
        "l": "russian",
        "ignore_preferences": 1,
    }
    if tags_str:
        params["tags"] = tags_str
    if g_price == "free":
        params["maxprice"] = "free"
    elif g_price in ("paid", "u500", "u1500", "sale"):
        params["hidef2p"] = 1
    if g_price == "sale":
        params["specials"] = 1

    if g_mode == "solo":
        params["category3"] = 2
    elif g_mode == "coop":
        params["category3"] = 9
    elif g_mode == "multi":
        params["category3"] = 1

    if g_sort == "new":
        params["sort_by"] = "Released_DESC"
    elif g_sort == "rev":
        params["sort_by"] = "Reviews_DESC"

    pages = (0, 50, 100, 150) if (blocked_ids or g_price in ("u500", "u1500")) else (0, 50)
    filtered = []
    seen_app = set()
    sess = get_session()

    cap_500 = 500.0 if g_region == "ru" else 3000.0
    cap_1500 = 1500.0 if g_region == "ru" else 9000.0

    for start in pages:
        params["start"] = start
        try:
            r = sess.get(
                f"{_H}{_STEAM_HOST}/search/results/",
                params=params,
                headers=HEADERS,
                timeout=12,
            )
            if r.status_code != 200:
                log_error("SteamSearch", f"HTTP {r.status_code}")
                break
            raw_html = r.json().get("results_html", "")
            parsed = parse_steam_search_html(raw_html)
            for g in parsed:
                if g["appid"] in seen_app:
                    continue
                seen_app.add(g["appid"])
                if blocked_ids and (set(g.get("tag_ids") or ()) & blocked_ids):
                    continue
                if hide_nsfw and _is_nsfw_title(g.get("title", "")):
                    continue
                if g_price == "free" and not g["is_free"]:
                    continue
                if g_price in ("paid", "u500", "u1500", "sale") and (g["is_free"] or g["price_num"] is None):
                    continue
                if g_price == "sale" and not g["has_discount"]:
                    continue
                if g_price == "u500" and g["price_num"] > cap_500:
                    continue
                if g_price == "u1500" and g["price_num"] > cap_1500:
                    continue
                filtered.append(g)
            if len(parsed) < 30 or len(filtered) >= 45:
                break
        except Exception as e:
            log_error("SteamSearch", e)
            break

    min_pct = 68 if g_sort == "new" else 75
    good = [g for g in filtered if g["review_pct"] is not None and g["review_pct"] >= min_pct]
    if len(good) >= 8:
        filtered = good
    else:
        relaxed = [g for g in filtered if g["review_pct"] is None or g["review_pct"] >= min_pct]
        if relaxed:
            filtered = relaxed

    if filtered:
        CACHE.set(ck, filtered)
    return filtered


def _fetch_appdetails(appid, cc):
    try:
        r = get_session().get(
            f"{_H}{_STEAM_HOST}/api/appdetails",
            params={"appids": appid, "cc": cc, "l": "russian"},
            headers=HEADERS,
            timeout=6.5,
        )
        if r.status_code == 200:
            j = r.json().get(str(appid), {})
            if j.get("success") and isinstance(j.get("data"), dict):
                return True, j["data"]
    except Exception as e:
        log_error(f"SteamDetails:{cc}", e)
    return False, {}


def _fetch_game_tags(appid):
    """Забирает пользовательские теги со страницы игры в Steam на русском."""
    try:
        r = get_session().get(
            f"{_H}{_STEAM_HOST}/app/{appid}/",
            params={"l": "russian"},
            headers=HEADERS,
            cookies={"birthtime": "568022401", "mature_content": "1", "wants_mature_content": "1"},
            timeout=5.5,
        )
        if r.status_code != 200:
            return []
        tags = []
        m = re.search(r"InitAppTagModal\(\s*\d+,\s*(\[\{.*?\}\])", r.text)
        if m:
            raw = json.loads(m.group(1))
            for t in raw:
                name = clean_html(t.get("name", ""))
                if name and name not in tags:
                    tags.append(name)
                if len(tags) >= 15:
                    break
        if not tags:
            for raw_tag in re.findall(r'<a[^>]+class="app_tag"[^>]*>(.*?)</a>', r.text, re.S):
                name = clean_html(raw_tag)
                if name and name != "+" and name not in tags:
                    tags.append(name)
                if len(tags) >= 15:
                    break
        return tags
    except Exception as e:
        log_error("SteamPageTags", e)
        return []


def _fetch_gamestatus_raw(title):
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if not slug:
        return ""
    ck = f"gs:{slug}"
    cached = CACHE.get(ck)
    if cached is not None:
        return cached
    gs_res = ""
    try:
        r = get_session().get(
            f"{_H}{_GS_HOST}/back/api/gameinfo/game/{slug}/",
            headers=HEADERS,
            timeout=2.5,
        )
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
        CACHE.set(ck, gs_res, ttl=12 * 3600)
    except Exception:
        pass
    return gs_res


def _resolve_crack_status(gs_res, is_free, drm_notice, categories):
    if is_free:
        return "🆓 Бесплатная (взлом не нужен)"
    if gs_res:
        return gs_res
    if "denuvo" in (drm_notice or "").lower():
        return "🔒 Есть Denuvo (статус уточняй на трекерах)"
    cat_ids = {c.get("id") for c in (categories or [])}
    if 2 not in cat_ids and (cat_ids & {1, 20, 36, 49}):
        return "🌐 Онлайн-привязка (обычно без кряка)"
    return "🔓 Без Denuvo (стандартная защита Steam — обычно есть на торрентах)"


def hydrate_game(item):
    out = dict(item)
    appid = str(out["appid"])
    ck = f"detail:game_v10:{appid}"
    cached = CACHE.get(ck)
    if cached is not None:
        out.update(cached)
        return out

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_ru = pool.submit(_fetch_appdetails, appid, "ru")
        f_kz = pool.submit(_fetch_appdetails, appid, "kz")
        f_tags = pool.submit(_fetch_game_tags, appid)
        f_gs = pool.submit(_fetch_gamestatus_raw, out["title"]) if not out.get("is_free") else None

        ru_ok, ru_d = f_ru.result()
        kz_ok, kz_d = f_kz.result()
        page_tags = f_tags.result()
        gs_res = f_gs.result() if f_gs else ""

    d = ru_d if ru_ok else kz_d
    if not d:
        out["meta"] = f"🎮 Steam • {out.get('short_meta', '')}"
        out["desc"] = "Не удалось загрузить описание прямо сейчас — попробуй открыть страницу в Steam."
        return out

    title = d.get("name") or out["title"]
    is_free = bool(ru_d.get("is_free") or kz_d.get("is_free"))
    ru_p = ru_d.get("price_overview") if ru_ok else None
    kz_p = kz_d.get("price_overview") if kz_ok else None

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

    is_nsfw = _is_nsfw_title(title) or any(_is_nsfw_tag_name(t) for t in page_tags)

    if not page_tags:
        page_tags = [g.get("description", "").strip() for g in (d.get("genres") or []) if g.get("description")][:6]
    if not page_tags and out.get("short_tags"):
        page_tags = [t.strip() for t in out["short_tags"].split(",") if t.strip()]

    crack_line = _resolve_crack_status(gs_res, is_free, d.get("drm_notice", ""), d.get("categories"))
    raw_desc = d.get("short_description", "")
    desc = translate_text(raw_desc, "en", "ru") if raw_desc else "Описание отсутствует."

    rel_obj = d.get("release_date") or {}
    rel = rel_obj.get("date", "")
    meta_parts = ["🎮 Steam"]
    if out.get("review_pct") is not None:
        meta_parts.append(f"⭐ {out['review_pct']}%")
    if rel_obj.get("coming_soon"):
        meta_parts.append("⏳ Скоро выйдет")
    elif rel:
        meta_parts.append(f"📅 {rel}")

    extra_lines = []
    if page_tags:
        extra_lines.append(f"🏷 Теги: {', '.join(page_tags[:7])}")
    extra_lines.append(ru_line)
    if kz_line:
        extra_lines.append(kz_line)
    extra_lines.append(f"🏴‍☠️ {crack_line}")

    screenshots = []
    screenshots_thumb = []
    for sc in (d.get("screenshots") or []):
        if not isinstance(sc, dict):
            continue
        full_u = (sc.get("path_full") or "").strip()
        thumb_u = (sc.get("path_thumbnail") or "").strip()
        if full_u or thumb_u:
            screenshots.append(full_u or thumb_u)
            screenshots_thumb.append(thumb_u or full_u)
        if len(screenshots) >= 3:
            break

    detail = {
        "title": title,
        "ru_title": title,
        "orig_title": "",
        "meta": " • ".join(meta_parts),
        "extra": "\n".join(extra_lines),
        "desc": desc,
        "image": d.get("header_image"),
        "screenshots": screenshots,
        "screenshots_thumb": screenshots_thumb,
        "is_nsfw": is_nsfw,
    }
    CACHE.set(ck, detail)
    out.update(detail)
    return out


def find_similar_games(query, banned, limit=5, region="ru", ex_tags=None, hide_nsfw=True):
    try:
        sess = get_session()
        items_found = []
        for cc in (region, "kz" if region == "ru" else "ru"):
            r = sess.get(
                f"{_H}{_STEAM_HOST}/api/storesearch/",
                params={"term": query, "l": "russian", "cc": cc},
                headers=HEADERS,
                timeout=8,
            )
            if r.status_code == 200:
                items_found = r.json().get("items", [])
                if items_found:
                    break
        if not items_found:
            return None, []

        src = items_found[0]
        src_id = str(src["id"])
        src_name = src["name"]

        r_page = sess.get(
            f"{_H}{_STEAM_HOST}/app/{src_id}/",
            params={"l": "english"},
            headers=HEADERS,
            cookies={"birthtime": "568022401", "mature_content": "1"},
            timeout=10,
        )
        m = re.search(r"InitAppTagModal\(\s*\d+,\s*(\[\{.*?\}\])", r_page.text)
        tag_ids = []
        generic_ids = {
            "4182", "3859", "492", "3871", "4191", "1756", "4166", "4305",
            "4085", "4726", "597", "21", "113", "493", "7481",
        }
        if m:
            raw_tags = json.loads(m.group(1))
            specific = [str(t["tagid"]) for t in raw_tags if str(t["tagid"]) not in generic_ids]
            tag_ids = specific[:2] if len(specific) >= 2 else [str(t["tagid"]) for t in raw_tags[:2]]

        if not tag_ids:
            return src_name, []

        pool = fetch_steam_search(tag_ids[:2], region, "any", "any", "pop", ex_tags=ex_tags, hide_nsfw=hide_nsfw)
        if len(pool) < 8:
            pool = fetch_steam_search(tag_ids[:1], region, "any", "any", "pop", ex_tags=ex_tags, hide_nsfw=hide_nsfw)

        cands = [dict(g) for g in pool if g["appid"] != src_id and g["id"] not in banned]
        top_slice = cands[:25]
        random.shuffle(top_slice)
        return src_name, top_slice[:limit]
    except Exception as e:
        log_error("SteamSimilar", e)
        return None, []
