from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import random
import time
from urllib.parse import quote_plus

import telebot
from telebot import types

from anime import (
    ANIME_GENRES,
    ANIME_THEMES,
    anime_tag_name,
    enrich_anime_batch,
    fetch_anime_pool,
    find_similar_anime,
    hydrate_anime,
    shiki_breaker_status,
)
from core import (
    ANILIST_URL,
    CACHE,
    CYCLES,
    HEADERS,
    KP_API_KEY,
    KP_BASE,
    LABELS,
    SHIKI_BASE,
    SHIKI_HEADERS,
    TMDB_API_KEY,
    TMDB_BASE,
    TOKEN,
    ban_item,
    clear_bans,
    clear_favs,
    default_filters,
    era_label,
    esc,
    filter_signature,
    get_banned_ids,
    get_banned_items,
    get_favs,
    get_recent_errors,
    get_session,
    is_fav,
    kp_quota_get,
    load_user_filters,
    log_error,
    remove_fav,
    save_user_filters,
    toggle_fav,
    trim,
    unban_item,
)
from gigachat_search import (
    active_model_name,
    active_provider_label,
    check_ai_status,
    guess_titles,
    has_gigachat_key,
    resolve_candidates,
    validate_query,
)
from kinopoisk import (
    fetch_kp_pool,
    find_similar_kp,
    get_kp_filters,
    hydrate_kp,
    kp_genre_id_by_name,
    kp_genre_name,
)
from steam import (
    CURATED_STEAM_TAGS,
    fetch_steam_search,
    find_similar_games,
    get_steam_all_tags,
    get_steam_nsfw_tag_ids,
    hydrate_game,
    steam_tag_name,
)
from tmdb import (
    TMDB_THEMES,
    fetch_tmdb_pool,
    find_similar_tmdb,
    get_tmdb_genres,
    hydrate_tmdb,
    search_tmdb_first,
    tmdb_genre_name,
    tmdb_theme_name,
)

_H = "https" + "://"
_STEAM_HOST = ".".join(("store", "steampowered", "com"))
_YT_HOST = ".".join(("www", "youtube", "com"))

bot = telebot.TeleBot(TOKEN, parse_mode="HTML")
USER_STATE = {}

CAT_ICONS = {"game": "🎮", "movie": "🎬", "series": "📺", "cartoon": "🎨", "anime": "⛩"}
FAV_TABS = [
    ("all", "Все"),
    ("game", "🎮"),
    ("movie", "🎬"),
    ("series", "📺"),
    ("cartoon", "🎨"),
    ("anime", "⛩"),
]


# ---------- Состояние сессии, кэш карточек и гибридный выбор движка ----------

def get_state(uid):
    return USER_STATE.setdefault(uid, {})


def remember_card_item(uid, item):
    st = get_state(uid)
    cache = st.setdefault("card_items", OrderedDict())
    iid = item["id"]
    cache[iid] = item
    cache.move_to_end(iid)
    while len(cache) > 50:
        cache.popitem(last=False)


def _infer_cat_from_id(item_id):
    if item_id.startswith("game:"):
        return "game"
    if item_id.startswith("anime:"):
        return "anime"
    if item_id.startswith(("tcm:", "tct:")):
        return "cartoon"
    if item_id.startswith(("series:", "ts:")):
        return "series"
    return "movie"


def resolve_card_item(uid, item_id, msg=None):
    st = get_state(uid)
    if item_id:
        cached = (st.get("card_items") or {}).get(item_id)
        if cached:
            return cached
        last = st.get("last_item")
        if last and last.get("id") == item_id:
            return last
        title = item_id
        url = ""
        if msg:
            raw = (msg.caption or msg.text or "").strip()
            if raw:
                title = raw.splitlines()[0].strip() or item_id
            rm = getattr(msg, "reply_markup", None)
            if rm and getattr(rm, "keyboard", None):
                for row in rm.keyboard:
                    for btn in row:
                        b_url = getattr(btn, "url", None) or ""
                        if b_url and "youtube" not in b_url:
                            url = b_url
                            break
                    if url:
                        break
        return {
            "id": item_id,
            "cat": _infer_cat_from_id(item_id),
            "title": title,
            "url": url,
        }
    return st.get("last_item")


def _update_card_button_label(msg, target_cb, new_text, new_cb=None):
    rm = getattr(msg, "reply_markup", None)
    if not rm or not getattr(rm, "keyboard", None):
        return None
    new_kb = types.InlineKeyboardMarkup()
    changed = False
    for row in rm.keyboard:
        new_row = []
        for btn in row:
            if btn.callback_data == target_cb:
                new_row.append(types.InlineKeyboardButton(new_text, callback_data=new_cb or target_cb))
                changed = True
            elif btn.url:
                new_row.append(types.InlineKeyboardButton(btn.text, url=btn.url))
            else:
                new_row.append(types.InlineKeyboardButton(btn.text, callback_data=btn.callback_data or "noop"))
        new_kb.row(*new_row)
    return new_kb if changed else None


def get_excluded_ids(uid):
    excluded = set(get_banned_ids(uid))
    for f in get_favs(uid, "all"):
        fid = f.get("id")
        if fid:
            excluded.add(fid)
    return excluded


def get_shown_set(uid, scope_key):
    st = get_state(uid)
    scopes = st.setdefault("shown_scopes", OrderedDict())
    if scope_key not in scopes:
        scopes[scope_key] = set()
        if len(scopes) > 25:
            scopes.popitem(last=False)
    else:
        scopes.move_to_end(scope_key)
    return scopes[scope_key]


def tmdb_media_for(cat, flt):
    if cat == "movie":
        return "movie"
    if cat == "series":
        return "tv"
    if cat == "cartoon":
        return flt.get("c_type", "movie")
    return "movie"


def use_kp_engine(cat, flt):
    """Определяет, пойдёт ли запрос кино/сериалов/мультфильмов в Кинопоиск или в TMDB."""
    if not TMDB_API_KEY:
        return True
    if not KP_API_KEY:
        return False
    if flt.get("kp_country") != "ru":
        return False
    if flt.get("themes") or flt.get("ex_genres") or flt.get("kp_sort") == "trend":
        return False
    if cat == "series" and flt.get("s_status", "any") != "any":
        return False
    if cat == "cartoon":
        if flt.get("genres"):
            return False
        if flt.get("c_type") == "tv" and flt.get("s_status", "any") != "any":
            return False
    else:
        genres = flt.get("genres") or []
        if len(genres) > 1:
            return False
        if len(genres) == 1:
            media = tmdb_media_for(cat, flt)
            t_name = tmdb_genre_name(media, genres[0])
            if not kp_genre_id_by_name(t_name):
                return False
    return True


def pick_unseen(uid, scope_key, pool, limit):
    excluded = get_excluded_ids(uid)
    shown = get_shown_set(uid, scope_key)

    fresh = [x for x in pool if x["id"] not in excluded and x["id"] not in shown]
    cycled = False
    if not fresh:
        shown.clear()
        fresh = [x for x in pool if x["id"] not in excluded]
        cycled = True

    if not fresh:
        return [], cycled

    window = fresh[:35] if len(fresh) > 35 else fresh
    chosen = [dict(x) for x in random.sample(window, min(limit, len(window)))]
    for it in chosen:
        shown.add(it["id"])
    return chosen, cycled


def hydrate_item(item):
    if item["cat"] == "game":
        return hydrate_game(item)
    if item["cat"] == "anime":
        return hydrate_anime(item)
    if item.get("source") == "tmdb" or item["id"].startswith(("tm:", "ts:", "tcm:", "tct:")):
        return hydrate_tmdb(item)
    return hydrate_kp(item, with_sources=True)


# ---------- Безопасное редактирование и сборка карточки ----------

def safe_edit(chat_id, msg, text, markup, disable_preview=False):
    if msg and msg.content_type == "text":
        try:
            bot.edit_message_text(
                text,
                chat_id,
                msg.message_id,
                reply_markup=markup,
                disable_web_page_preview=disable_preview,
            )
            return
        except Exception as e:
            if "message is not modified" in str(e).lower():
                return
    bot.send_message(chat_id, text, reply_markup=markup, disable_web_page_preview=disable_preview)


def build_card_caption(item):
    ru = (item.get("ru_title") or item.get("title") or "").strip()
    orig = (item.get("orig_title") or "").strip()
    if orig.lower() == ru.lower():
        orig = ""

    header_lines = [f"<b>{esc(item['title'])}</b>"]
    if ru:
        copy_line = f"📋 <code>{esc(ru)}</code>"
        if orig:
            copy_line += f" / <code>{esc(orig)}</code>"
        header_lines.append(copy_line)
    header_lines.append(f"<i>{esc(item.get('meta') or item.get('short_meta', ''))}</i>")
    if item.get("extra"):
        header_lines.append(esc(item["extra"]))

    header = "\n".join(header_lines)
    budget = max(100, 950 - len(header))
    desc = trim(item.get("desc", ""), budget)
    cap = f"{header}\n\n{esc(desc)}"
    if len(cap) > 1015:
        desc = trim(item.get("desc", ""), max(80, budget - (len(cap) - 1005)))
        cap = f"{header}\n\n{esc(desc)}"
    return cap


# ---------- Клавиатуры ----------

def kb_main():
    kb = types.InlineKeyboardMarkup()
    kb.row(
        types.InlineKeyboardButton("🎮 Игры (Steam)", callback_data="cat:game"),
        types.InlineKeyboardButton("⛩ Аниме", callback_data="cat:anime"),
    )
    kb.row(
        types.InlineKeyboardButton("🎬 Фильмы", callback_data="cat:movie"),
        types.InlineKeyboardButton("📺 Сериалы", callback_data="cat:series"),
    )
    kb.row(types.InlineKeyboardButton("🎨 Мультфильмы", callback_data="cat:cartoon"))
    kb.row(
        types.InlineKeyboardButton("🔎 Похожее", callback_data="sim_menu"),
        types.InlineKeyboardButton("🧠 По описанию", callback_data="ai_menu"),
    )
    kb.row(
        types.InlineKeyboardButton("⭐ Избранное", callback_data="favs:all:0"),
        types.InlineKeyboardButton("🚫 Скрытые тайтлы", callback_data="bans:0"),
    )
    return kb


def render_constructor(cat, flt):
    kb = types.InlineKeyboardMarkup()

    if cat == "game":
        sel = flt.get("tags") or []
        ex_sel = flt.get("ex_tags") or []
        t_lbl = ", ".join(steam_tag_name(t) for t in sel) if sel else "Любые"
        ex_lbl = ", ".join(steam_tag_name(t) for t in ex_sel) if ex_sel else "Нет"
        nsfw_val = flt.get("g_nsfw", "safe")
        reg = flt.get("g_region", "ru")
        price_lbl = LABELS["g_price"][flt["g_price"]]
        if reg == "kz" and flt["g_price"] == "u500":
            price_lbl = "💵 До 3000 ₸"
        elif reg == "kz" and flt["g_price"] == "u1500":
            price_lbl = "💵 До 9000 ₸"

        text = (
            f"🎮 <b>Конструктор: Игры (Steam)</b>\n\n"
            f"• Теги: <b>{esc(t_lbl)}</b>\n"
            f"• Исключить: <b>{esc(ex_lbl)}</b>\n"
            f"• Фильтр 18+: <b>{esc(LABELS['g_nsfw'][nsfw_val])}</b>\n"
            f"• Регион: <b>{esc(LABELS['g_region'][reg])}</b>\n"
            f"• Цена: <b>{esc(price_lbl)}</b>\n"
            f"• Режим: <b>{esc(LABELS['g_mode'][flt['g_mode']])}</b>\n"
            f"• Выборка: <b>{esc(LABELS['g_sort'][flt['g_sort']])}</b>\n\n"
            f"<i>Фильтры сохраняются автоматически. Можно выбрать до 3 тегов и до 5 исключений:</i>"
        )
        kb.row(
            types.InlineKeyboardButton(f"🏷 Теги ({len(sel)}/3)", callback_data="tags:game:top:0"),
            types.InlineKeyboardButton(f"🚫 Исключить ({len(ex_sel)}/5)", callback_data="extags:game:top:0"),
        )
        kb.row(
            types.InlineKeyboardButton(LABELS["g_nsfw"][nsfw_val], callback_data="cyc:g_nsfw"),
            types.InlineKeyboardButton(LABELS["g_region"][reg], callback_data="cyc:g_region"),
        )
        kb.row(
            types.InlineKeyboardButton(price_lbl, callback_data="cyc:g_price"),
            types.InlineKeyboardButton(LABELS["g_mode"][flt["g_mode"]], callback_data="cyc:g_mode"),
        )
        kb.row(types.InlineKeyboardButton(LABELS["g_sort"][flt["g_sort"]], callback_data="cyc:g_sort"))

    elif cat == "anime":
        sel = flt.get("tags") or []
        ex_sel = flt.get("ex_tags") or []
        t_lbl = ", ".join(anime_tag_name(t) for t in sel) if sel else "Любые"
        ex_lbl = ", ".join(anime_tag_name(t) for t in ex_sel) if ex_sel else "Нет"
        e_lbl = era_label(flt["era"])
        text = (
            f"⛩ <b>Конструктор: Аниме</b>\n\n"
            f"• Жанры/Темы: <b>{esc(t_lbl)}</b>\n"
            f"• Исключить: <b>{esc(ex_lbl)}</b>\n"
            f"• Формат: <b>{esc(LABELS['a_kind'][flt['a_kind']])}</b>\n"
            f"• Статус: <b>{esc(LABELS['a_status'][flt['a_status']])}</b>\n"
            f"• Годы: <b>{esc(e_lbl)}</b>\n"
            f"• Выборка: <b>{esc(LABELS['a_sort'][flt['a_sort']])}</b>\n\n"
            f"<i>Можно сочетать жанры и темы (например, Фэнтези + Исэкай) и исключать лишнее:</i>"
        )
        kb.row(
            types.InlineKeyboardButton("📚 Жанры", callback_data="tags:anime:genre:0"),
            types.InlineKeyboardButton("🏷 Темы (Исэкай…)", callback_data="tags:anime:theme:0"),
        )
        kb.row(types.InlineKeyboardButton(f"🚫 Исключить ({len(ex_sel)}/5)", callback_data="extags:anime:theme:0"))
        kb.row(
            types.InlineKeyboardButton(LABELS["a_kind"][flt["a_kind"]], callback_data="cyc:a_kind"),
            types.InlineKeyboardButton(LABELS["a_status"][flt["a_status"]], callback_data="cyc:a_status"),
        )
        kb.row(
            types.InlineKeyboardButton(f"📅 {e_lbl}", callback_data="cyc:era"),
            types.InlineKeyboardButton(LABELS["a_sort"][flt["a_sort"]], callback_data="cyc:a_sort"),
        )

    else:
        has_tmdb = bool(TMDB_API_KEY)
        kp_mode = use_kp_engine(cat, flt)
        src_badge = "Кинопоиск • РФ" if kp_mode else "TMDB"
        e_lbl = era_label(flt["era"])
        titles_map = {
            "movie": f"🎬 <b>Конструктор: Фильмы ({src_badge})</b>",
            "series": f"📺 <b>Конструктор: Сериалы ({src_badge})</b>",
            "cartoon": f"🎨 <b>Конструктор: Мультфильмы ({src_badge})</b>",
        }
        head = titles_map[cat]
        media = tmdb_media_for(cat, flt)

        if has_tmdb:
            sel_g = flt.get("genres") or []
            ex_g = flt.get("ex_genres") or []
            sel_t = flt.get("themes") or []
            g_lbl = ", ".join(tmdb_genre_name(media, g) for g in sel_g) if sel_g else "Любые"
            ex_g_lbl = ", ".join(tmdb_genre_name(media, g) for g in ex_g) if ex_g else "Нет"
            t_lbl = ", ".join(tmdb_theme_name(t) for t in sel_t) if sel_t else "Нет"

            if cat == "movie":
                extra_lines = f"\n• Релиз: <b>{esc(LABELS['m_rel'][flt['m_rel']])}</b>"
            elif cat == "series":
                extra_lines = (
                    f"\n• Формат: <b>{esc(LABELS['s_type'][flt['s_type']])}</b>"
                    f" • Статус: <b>{esc(LABELS['s_status'][flt['s_status']])}</b>"
                )
            else:
                sub = (
                    f"Релиз: <b>{esc(LABELS['m_rel'][flt['m_rel']])}</b>"
                    if flt["c_type"] == "movie"
                    else f"Статус: <b>{esc(LABELS['s_status'][flt['s_status']])}</b>"
                )
                extra_lines = f"\n• Формат: <b>{esc(LABELS['c_type'][flt['c_type']])}</b> • {sub}"

            text = (
                f"{head}\n\n"
                f"• Жанры: <b>{esc(g_lbl)}</b>\n"
                f"• Исключить жанры: <b>{esc(ex_g_lbl)}</b>\n"
                f"• Темы: <b>{esc(t_lbl)}</b>\n"
                f"• Страна: <b>{esc(LABELS['kp_country'][flt['kp_country']])}</b>\n"
                f"• Годы: <b>{esc(e_lbl)}</b>{extra_lines}\n"
                f"• Выборка: <b>{esc(LABELS['kp_sort'][flt['kp_sort']])}</b>"
            )
            kb.row(
                types.InlineKeyboardButton(f"📚 Жанры ({len(sel_g)}/2)", callback_data=f"tags:{cat}:genre:0"),
                types.InlineKeyboardButton(f"🏷 Темы ({len(sel_t)}/2)", callback_data=f"tags:{cat}:theme:0"),
            )
            kb.row(types.InlineKeyboardButton(f"🚫 Исключить жанры ({len(ex_g)}/3)", callback_data=f"extags:{cat}:genre:0"))
            kb.row(
                types.InlineKeyboardButton(LABELS["kp_country"][flt["kp_country"]], callback_data="cyc:kp_country"),
                types.InlineKeyboardButton(f"📅 {e_lbl}", callback_data="cyc:era"),
            )
            if cat == "movie":
                kb.row(
                    types.InlineKeyboardButton(LABELS["m_rel"][flt["m_rel"]], callback_data="cyc:m_rel"),
                    types.InlineKeyboardButton(LABELS["kp_sort"][flt["kp_sort"]], callback_data="cyc:kp_sort"),
                )
            elif cat == "series":
                kb.row(
                    types.InlineKeyboardButton(LABELS["s_type"][flt["s_type"]], callback_data="cyc:s_type"),
                    types.InlineKeyboardButton(LABELS["s_status"][flt["s_status"]], callback_data="cyc:s_status"),
                )
                kb.row(types.InlineKeyboardButton(LABELS["kp_sort"][flt["kp_sort"]], callback_data="cyc:kp_sort"))
            else:
                if flt["c_type"] == "movie":
                    kb.row(
                        types.InlineKeyboardButton(LABELS["c_type"][flt["c_type"]], callback_data="cyc:c_type"),
                        types.InlineKeyboardButton(LABELS["m_rel"][flt["m_rel"]], callback_data="cyc:m_rel"),
                    )
                else:
                    kb.row(
                        types.InlineKeyboardButton(LABELS["c_type"][flt["c_type"]], callback_data="cyc:c_type"),
                        types.InlineKeyboardButton(LABELS["s_status"][flt["s_status"]], callback_data="cyc:s_status"),
                    )
                kb.row(types.InlineKeyboardButton(LABELS["kp_sort"][flt["kp_sort"]], callback_data="cyc:kp_sort"))
        else:
            g_lbl = kp_genre_name(flt.get("kp_genre"))
            extra_s = ""
            if cat == "series":
                extra_s = f"\n• Формат: <b>{esc(LABELS['s_type'][flt['s_type']])}</b>"
            elif cat == "cartoon":
                extra_s = f"\n• Формат: <b>{esc(LABELS['c_type'][flt['c_type']])}</b>"
            text = (
                f"{head}\n\n"
                + ("" if cat == "cartoon" else f"• Жанр: <b>{esc(g_lbl)}</b>\n")
                + f"• Страна: <b>{esc(LABELS['kp_country'][flt['kp_country']])}</b>\n"
                f"• Годы: <b>{esc(e_lbl)}</b>{extra_s}\n"
                f"• Выборка: <b>{esc(LABELS['kp_sort'][flt['kp_sort']])}</b>"
            )
            if cat != "cartoon":
                kb.row(types.InlineKeyboardButton(f"🏷 Жанр: {g_lbl}", callback_data=f"tags:{cat}:kp:0"))
            kb.row(
                types.InlineKeyboardButton(LABELS["kp_country"][flt["kp_country"]], callback_data="cyc:kp_country"),
                types.InlineKeyboardButton(f"📅 {e_lbl}", callback_data="cyc:era"),
            )
            if cat == "series":
                kb.row(
                    types.InlineKeyboardButton(LABELS["s_type"][flt["s_type"]], callback_data="cyc:s_type"),
                    types.InlineKeyboardButton(LABELS["kp_sort"][flt["kp_sort"]], callback_data="cyc:kp_sort"),
                )
            elif cat == "cartoon":
                kb.row(
                    types.InlineKeyboardButton(LABELS["c_type"][flt["c_type"]], callback_data="cyc:c_type"),
                    types.InlineKeyboardButton(LABELS["kp_sort"][flt["kp_sort"]], callback_data="cyc:kp_sort"),
                )
            else:
                kb.row(types.InlineKeyboardButton(LABELS["kp_sort"][flt["kp_sort"]], callback_data="cyc:kp_sort"))

    kb.row(
        types.InlineKeyboardButton("🎯 Подобрать 1", callback_data="go:one"),
        types.InlineKeyboardButton("📋 Список (5 шт)", callback_data="go:list"),
    )
    kb.row(
        types.InlineKeyboardButton("🎲 Случайный", callback_data=f"rnd_cat:{cat}"),
        types.InlineKeyboardButton("🏠 Главное меню", callback_data="menu"),
    )
    return text, kb


def render_tag_picker(cat, tab, page, flt, mode="inc"):
    per_page = 14
    kb = types.InlineKeyboardMarkup(row_width=2)
    is_exc = mode == "exc"
    nav_pref = "extags" if is_exc else "tags"
    item_pref = "etg" if is_exc else "tg"
    clr_cb = "etg_clr" if is_exc else "tg_clr"
    mark = "❌ " if is_exc else "✅ "

    if cat == "game":
        all_items = CURATED_STEAM_TAGS if tab == "top" else get_steam_all_tags()
        selected = set(flt.get("ex_tags" if is_exc else "tags") or [])
        if is_exc:
            title = "🚫 <b>Исключить теги Steam (Топ)</b>" if tab == "top" else "🚫 <b>Исключить теги Steam (Все)</b>"
            hint = "Выбери до 5 тегов, которые НЕ показывать, и нажми «Готово»:"
        else:
            title = "⭐ <b>Популярные теги Steam</b>" if tab == "top" else "🌐 <b>Все теги Steam</b>"
            hint = "Выбери до 3 тегов и нажми «Готово»:"
        kb.row(
            types.InlineKeyboardButton(("• ⭐ Топ •" if tab == "top" else "⭐ Топ"), callback_data=f"{nav_pref}:game:top:0"),
            types.InlineKeyboardButton(("• 🌐 Все 400+ •" if tab == "all" else "🌐 Все 400+"), callback_data=f"{nav_pref}:game:all:0"),
        )
    elif cat == "anime":
        all_items = ANIME_THEMES if tab == "theme" else ANIME_GENRES
        selected = set(flt.get("ex_tags" if is_exc else "tags") or [])
        if is_exc:
            title = "🚫 <b>Исключить темы аниме</b>" if tab == "theme" else "🚫 <b>Исключить жанры аниме</b>"
            hint = "Выбери до 5 жанров/тем, которые НЕ показывать, и нажми «Готово»:"
        else:
            title = "🏷 <b>Темы аниме</b>" if tab == "theme" else "📚 <b>Жанры аниме</b>"
            hint = "Выбери до 3 тегов и нажми «Готово»:"
        kb.row(
            types.InlineKeyboardButton(("• 📚 Жанры •" if tab == "genre" else "📚 Жанры"), callback_data=f"{nav_pref}:anime:genre:0"),
            types.InlineKeyboardButton(("• 🏷 Темы •" if tab == "theme" else "🏷 Темы"), callback_data=f"{nav_pref}:anime:theme:0"),
        )
    elif tab == "kp":
        all_items = get_kp_filters()["genres"]
        selected = {str(flt["kp_genre"])} if flt.get("kp_genre") else set()
        title = "🏷 <b>Жанры Кинопоиска</b>"
        hint = "Выбери жанр:"
    else:
        media = tmdb_media_for(cat, flt)
        if is_exc:
            all_items = get_tmdb_genres(media)
            selected = set(flt.get("ex_genres") or [])
            title = "🚫 <b>Исключить жанры (TMDB)</b>"
            hint = "Выбери до 3 жанров, которые НЕ показывать, и нажми «Готово»:"
        else:
            if tab == "theme":
                all_items = [(code, label) for code, label, _ in TMDB_THEMES]
                selected = set(flt.get("themes") or [])
                title = "🏷 <b>Темы (TMDB)</b>"
            else:
                all_items = get_tmdb_genres(media)
                selected = set(flt.get("genres") or [])
                title = "📚 <b>Жанры (TMDB)</b>"
            kb.row(
                types.InlineKeyboardButton(("• 📚 Жанры •" if tab == "genre" else "📚 Жанры"), callback_data=f"tags:{cat}:genre:0"),
                types.InlineKeyboardButton(("• 🏷 Темы •" if tab == "theme" else "🏷 Темы"), callback_data=f"tags:{cat}:theme:0"),
            )
            hint = "Выбери до 2 пунктов и нажми «Готово»:"

    total_pages = max(1, (len(all_items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = all_items[page * per_page : (page + 1) * per_page]

    btns = [
        types.InlineKeyboardButton(f"{mark if str(tid) in selected else ''}{name}", callback_data=f"{item_pref}:{tid}")
        for tid, name in chunk
    ]
    kb.add(*btns)

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(types.InlineKeyboardButton("◀️ Назад", callback_data=f"{nav_pref}:{cat}:{tab}:{page - 1}"))
        nav.append(types.InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="noop"))
        if page < total_pages - 1:
            nav.append(types.InlineKeyboardButton("Вперёд ▶️", callback_data=f"{nav_pref}:{cat}:{tab}:{page + 1}"))
        kb.row(*nav)

    kb.row(
        types.InlineKeyboardButton("🗑 Сбросить", callback_data=clr_cb),
        types.InlineKeyboardButton("✅ Готово", callback_data=f"cat:{cat}"),
    )
    return f"{title}\n<i>{hint}</i>", kb


def kb_card(item, fav_flag, has_batch=False, has_cat=True):
    iid = item["id"]
    kb = types.InlineKeyboardMarkup()
    row1 = []
    if has_cat:
        row1.append(types.InlineKeyboardButton("🔄 Ещё вариант", callback_data="roll"))
    row1.append(types.InlineKeyboardButton("⭐ Убрать" if fav_flag else "⭐ В избранное", callback_data=f"fav_t:{iid}"))
    kb.row(*row1)

    row2 = [types.InlineKeyboardButton("🚫 Скрыть навсегда", callback_data=f"ban:{iid}")]
    if has_batch:
        row2.append(types.InlineKeyboardButton("📋 Назад к списку", callback_data="show_batch"))
    else:
        row2.append(types.InlineKeyboardButton("⚙️ Фильтры", callback_data=f"cat:{item['cat']}"))
    kb.row(*row2)

    yt_url = f"{_H}{_YT_HOST}/results?search_query={quote_plus(item['trailer_q'])}"
    kb.row(
        types.InlineKeyboardButton("▶️ Трейлер", url=yt_url),
        types.InlineKeyboardButton(item["url_label"], url=item["url"]),
    )
    kb.row(types.InlineKeyboardButton("🏠 Меню", callback_data="menu"))
    return kb


# ---------- Отправка карточек, списков, избранного и скрытого ----------

def _send_game_gallery(chat_id, item):
    cover = item.get("image")
    shots_full = item.get("screenshots") or []
    shots_thumb = item.get("screenshots_thumb") or []
    if not shots_full and not shots_thumb:
        return False

    for shots in (shots_full, shots_thumb):
        photos = []
        if cover:
            photos.append(cover)
        for u in shots[:3]:
            if u and u not in photos:
                photos.append(u)
        if len(photos) < 2:
            continue
        try:
            media = [types.InputMediaPhoto(u) for u in photos]
            bot.send_media_group(chat_id, media)
            return True
        except Exception as e:
            log_error("SteamGallery", e)
    return False


def send_item_card(chat_id, uid, item):
    item = hydrate_item(item)
    st = get_state(uid)
    st["last_item"] = item
    remember_card_item(uid, item)
    fav_flag = is_fav(uid, item["id"])
    caption = build_card_caption(item)
    markup = kb_card(item, fav_flag, bool(st.get("batch")), bool(st.get("cat")))

    if item["cat"] == "game":
        hide_nsfw = load_user_filters(uid, "game").get("g_nsfw", "safe") != "all"
        if hide_nsfw and item.get("is_nsfw"):
            bot.send_message(chat_id, caption, reply_markup=markup, disable_web_page_preview=True)
            return
        if _send_game_gallery(chat_id, item):
            bot.send_message(chat_id, caption, reply_markup=markup, disable_web_page_preview=True)
            return

    if item.get("image"):
        try:
            bot.send_photo(chat_id, item["image"], caption=caption, reply_markup=markup)
            return
        except Exception:
            pass
    bot.send_message(chat_id, caption, reply_markup=markup, disable_web_page_preview=True)


def send_batch_list(chat_id, uid, items, header="📋 <b>Вот 5 вариантов:</b>"):
    st = get_state(uid)
    st["batch"] = items
    st["batch_header"] = header

    lines = [header, ""]
    kb = types.InlineKeyboardMarkup()
    num_btns = []
    for i, it in enumerate(items, 1):
        entry = f"<b>{i}.</b> {esc(it['title'])}\n    <i>{esc(it['short_meta'])}</i>"
        if it.get("short_tags"):
            entry += f"\n    🏷 <i>{esc(it['short_tags'])}</i>"
        lines.append(entry)
        num_btns.append(types.InlineKeyboardButton(str(i), callback_data=f"pick:{i - 1}"))

    lines.append("\n<i>Нажми на номер, чтобы открыть подробную карточку:</i>")
    kb.row(*num_btns)
    cat = st.get("cat")
    if cat:
        kb.row(
            types.InlineKeyboardButton("🔄 Другая пятёрка", callback_data="go:list"),
            types.InlineKeyboardButton("⚙️ Фильтры", callback_data=f"cat:{cat}"),
        )
    kb.row(types.InlineKeyboardButton("🏠 Главное меню", callback_data="menu"))
    bot.send_message(chat_id, "\n".join(lines), reply_markup=kb)


def fetch_cinema_hybrid(cat, flt):
    if use_kp_engine(cat, flt):
        kp_gid = flt.get("kp_genre")
        if cat != "cartoon" and TMDB_API_KEY and flt.get("genres"):
            media = tmdb_media_for(cat, flt)
            t_name = tmdb_genre_name(media, flt["genres"][0])
            kp_gid = kp_genre_id_by_name(t_name)
        pool = fetch_kp_pool(cat, flt, genre_override=kp_gid)
        if pool or not TMDB_API_KEY:
            return pool
    return fetch_tmdb_pool(cat, flt)


def _fetch_pool_for(cat, flt):
    try:
        if cat == "game":
            return fetch_steam_search(
                flt.get("tags") or [],
                flt.get("g_region", "ru"),
                flt["g_price"],
                flt["g_mode"],
                flt["g_sort"],
                ex_tags=flt.get("ex_tags") or [],
                hide_nsfw=(flt.get("g_nsfw", "safe") != "all"),
            )
        if cat in ("movie", "series", "cartoon"):
            return fetch_cinema_hybrid(cat, flt)
        return fetch_anime_pool(flt)
    except Exception as e:
        log_error("FetchPool", f"{cat} -> {e}")
        return []


def build_random_filters(uid, cat):
    """Собирает случайный срез внутри категории, сохраняя пользовательские исключения и фильтр 18+."""
    saved = load_user_filters(uid, cat)
    flt = default_filters(cat)
    if cat == "game":
        flt["g_region"] = saved.get("g_region", "ru")
        flt["g_nsfw"] = saved.get("g_nsfw", "safe")
        flt["ex_tags"] = list(saved.get("ex_tags") or [])
        blocked = set(flt["ex_tags"])
        if flt["g_nsfw"] != "all":
            blocked |= get_steam_nsfw_tag_ids()
        avail = [t[0] for t in CURATED_STEAM_TAGS if t[0] not in blocked]
        flt["tags"] = [random.choice(avail)] if avail else []
        flt["g_sort"] = random.choice(["pop", "rev", "new"])
    elif cat == "anime":
        flt["ex_tags"] = list(saved.get("ex_tags") or [])
        blocked = set(flt["ex_tags"])
        avail = [t[0] for t in ANIME_GENRES if t[0] not in blocked]
        flt["tags"] = [random.choice(avail)] if avail else []
        flt["era"] = random.choice(["any", "y20s", "y10s", "y00s"])
        flt["a_sort"] = random.choice(["pop", "top"])
    elif cat == "cartoon":
        flt["ex_genres"] = list(saved.get("ex_genres") or [])
        flt["c_type"] = random.choice(["movie", "tv"])
        flt["era"] = random.choice(["any", "y20s", "y10s", "y00s"])
        flt["kp_sort"] = random.choice(["hits", "top", "gems"])
    else:  # movie / series
        flt["ex_genres"] = list(saved.get("ex_genres") or [])
        flt["era"] = random.choice(["any", "y20s", "y10s", "y00s"] if cat == "movie" else ["any", "y20s", "y10s"])
        flt["kp_sort"] = random.choice(["hits", "top", "gems"])
        if TMDB_API_KEY:
            media = "movie" if cat == "movie" else "tv"
            blocked = set(flt["ex_genres"])
            g_list = [g[0] for g in get_tmdb_genres(media) if g[0] not in blocked]
            if g_list:
                flt["genres"] = [random.choice(g_list)]
        elif KP_API_KEY:
            g_list = get_kp_filters().get("genres") or []
            if g_list:
                flt["kp_genre"] = random.choice(g_list)[0]
    return flt


def execute_random_pick(chat_id, uid, cat):
    st = get_state(uid)
    if cat in ("movie", "series", "cartoon") and not TMDB_API_KEY and not KP_API_KEY:
        bot.send_message(
            chat_id,
            "⚠️ Добавь <code>TMDB_API_KEY</code> или <code>KP_API_KEY</code> в настройках Bothost → «Переменные» и перезапусти бота.",
            reply_markup=kb_main(),
        )
        return

    wait = bot.send_message(chat_id, "🎲 Кручу рулетку...")
    scope_key = f"rnd:{cat}"
    flt = build_random_filters(uid, cat)
    pool = _fetch_pool_for(cat, flt)
    items, _ = pick_unseen(uid, scope_key, pool, 1)

    if not items:
        saved = load_user_filters(uid, cat)
        fb_flt = default_filters(cat)
        if cat == "game":
            fb_flt["g_region"] = saved.get("g_region", "ru")
            fb_flt["g_nsfw"] = saved.get("g_nsfw", "safe")
            fb_flt["ex_tags"] = list(saved.get("ex_tags") or [])
            fb_flt["tags"] = []
        elif cat == "anime":
            fb_flt["ex_tags"] = list(saved.get("ex_tags") or [])
        else:
            fb_flt["ex_genres"] = list(saved.get("ex_genres") or [])
        pool = _fetch_pool_for(cat, fb_flt)
        items, _ = pick_unseen(uid, scope_key, pool, 1)

    try:
        bot.delete_message(chat_id, wait.message_id)
    except Exception:
        pass

    if not items:
        kb = types.InlineKeyboardMarkup()
        kb.row(types.InlineKeyboardButton("⚙️ Фильтры", callback_data=f"cat:{cat}"))
        kb.row(types.InlineKeyboardButton("🏠 В меню", callback_data="menu"))
        bot.send_message(
            chat_id,
            "😔 Не удалось подобрать случайный вариант прямо сейчас. Попробуй ещё раз.",
            reply_markup=kb,
        )
        return

    st["batch"] = None
    send_item_card(chat_id, uid, items[0])


def execute_pick(chat_id, uid, mode="one"):
    st = get_state(uid)
    cat = st.get("cat")
    if not cat:
        bot.send_message(chat_id, "Выбери категорию:", reply_markup=kb_main())
        return

    flt = st.setdefault("filters", load_user_filters(uid, cat))
    if cat in ("movie", "series", "cartoon") and not TMDB_API_KEY and not KP_API_KEY:
        bot.send_message(
            chat_id,
            "⚠️ Добавь <code>TMDB_API_KEY</code> или <code>KP_API_KEY</code> в настройках Bothost → «Переменные» и перезапусти бота.",
            reply_markup=kb_main(),
        )
        return

    wait = bot.send_message(chat_id, "🎲 Ищу лучшие варианты...")
    pool = _fetch_pool_for(cat, flt)

    limit = 1 if mode == "one" else 5
    scope_key = filter_signature(cat, flt)
    items, cycled = pick_unseen(uid, scope_key, pool, limit)

    if cat == "anime" and mode == "list" and items:
        items = enrich_anime_batch(items)

    try:
        bot.delete_message(chat_id, wait.message_id)
    except Exception:
        pass

    if not items:
        kb = types.InlineKeyboardMarkup()
        kb.row(types.InlineKeyboardButton("⚙️ Ослабить фильтры", callback_data=f"cat:{cat}"))
        kb.row(types.InlineKeyboardButton("🏠 В меню", callback_data="menu"))
        bot.send_message(
            chat_id,
            "😔 По такой строгой комбинации вариантов не нашлось. Попробуй убрать лишний тег, переключить годы или ослабить выборку.",
            reply_markup=kb,
        )
        return

    if mode == "one":
        st["batch"] = None
        send_item_card(chat_id, uid, items[0])
    else:
        hdr = "📋 <b>Вот 5 свежих вариантов:</b>" + (" <i>(подборка пошла по новому кругу)</i>" if cycled else "")
        send_batch_list(chat_id, uid, items, hdr)


def show_favs(chat_id, uid, cat="all", page=0, edit_msg=None):
    per_page = 5
    items = get_favs(uid, cat)
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = items[page * per_page : (page + 1) * per_page]

    kb = types.InlineKeyboardMarkup()
    tab_btns = [
        types.InlineKeyboardButton(f"• {lbl} •" if k == cat else lbl, callback_data=f"favs:{k}:0")
        for k, lbl in FAV_TABS
    ]
    kb.row(*tab_btns)

    if not items:
        text = "⭐ <b>Избранное</b>\n\nВ этой вкладке пока пусто."
    else:
        lines = [f"⭐ <b>Избранное</b> ({len(items)} шт.)\n"]
        del_btns = []
        for idx, f in enumerate(chunk, 1):
            ico = CAT_ICONS.get(f.get("cat"), "•")
            url = f.get("url") or ""
            title = esc(f.get("title", "Без названия"))
            link = f'<a href="{esc(url)}">{title}</a>' if url else title
            lines.append(f"<b>{idx}.</b> {ico} {link}")
            del_btns.append(types.InlineKeyboardButton(f"🗑 {idx}", callback_data=f"fdel:{cat}:{page}:{f['id']}"))
        lines.append("\n<i>Нажми 🗑 с номером, чтобы убрать пройденный/просмотренный пункт:</i>")
        text = "\n".join(lines)
        kb.row(*del_btns)

        if total_pages > 1:
            nav = []
            if page > 0:
                nav.append(types.InlineKeyboardButton("◀️", callback_data=f"favs:{cat}:{page - 1}"))
            nav.append(types.InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="noop"))
            if page < total_pages - 1:
                nav.append(types.InlineKeyboardButton("▶️", callback_data=f"favs:{cat}:{page + 1}"))
            kb.row(*nav)

        clr_lbl = "🗑 Очистить всё" if cat == "all" else "🗑 Очистить вкладку"
        kb.row(types.InlineKeyboardButton(clr_lbl, callback_data=f"fclr:{cat}"))

    kb.row(types.InlineKeyboardButton("🏠 Главное меню", callback_data="menu"))
    safe_edit(chat_id, edit_msg, text, kb, disable_preview=True)


def show_bans(chat_id, uid, page=0, edit_msg=None):
    per_page = 5
    items = get_banned_items(uid)
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = items[page * per_page : (page + 1) * per_page]

    kb = types.InlineKeyboardMarkup()
    if not items:
        text = "🚫 <b>Скрытые тайтлы</b>\n\nСписок пуст — бот ничего не скрывает."
    else:
        lines = [f"🚫 <b>Скрытые тайтлы</b> ({len(items)} шт.)\n"]
        unban_btns = []
        for idx, it in enumerate(chunk, 1):
            ico = CAT_ICONS.get(it.get("cat"), "•")
            lines.append(f"<b>{idx}.</b> {ico} {esc(it['title'])}")
            unban_btns.append(types.InlineKeyboardButton(f"♻️ {idx}", callback_data=f"unban:{page}:{it['id']}"))
        lines.append("\n<i>Нажми ♻️ с номером, чтобы вернуть тайтл обратно в выдачу:</i>")
        text = "\n".join(lines)
        kb.row(*unban_btns)

        if total_pages > 1:
            nav = []
            if page > 0:
                nav.append(types.InlineKeyboardButton("◀️", callback_data=f"bans:{page - 1}"))
            nav.append(types.InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="noop"))
            if page < total_pages - 1:
                nav.append(types.InlineKeyboardButton("▶️", callback_data=f"bans:{page + 1}"))
            kb.row(*nav)

        kb.row(types.InlineKeyboardButton("🗑 Очистить всё скрытое", callback_data="ban_clr"))

    kb.row(types.InlineKeyboardButton("🏠 Главное меню", callback_data="menu"))
    safe_edit(chat_id, edit_msg, text, kb)


# ---------- Диагностика /status ----------

def _ping(name, fn):
    t0 = time.time()
    try:
        ok, info = fn()
        ms = int((time.time() - t0) * 1000)
        return f"{'✅' if ok else '❌'} <b>{esc(name)}:</b> {esc(info)} ({ms} мс)"
    except Exception as e:
        ms = int((time.time() - t0) * 1000)
        return f"❌ <b>{esc(name)}:</b> сбой ({esc(str(e)[:45])}, {ms} мс)"


def run_status_report():
    sess = get_session()

    def p_steam():
        r = sess.get(f"{_H}{_STEAM_HOST}/api/appdetails", params={"appids": "730", "cc": "ru"}, headers=HEADERS, timeout=4)
        return r.status_code == 200, f"HTTP {r.status_code}"

    def p_tmdb():
        if not TMDB_API_KEY:
            return False, "нет TMDB_API_KEY"
        hdrs = dict(HEADERS)
        params = {"language": "ru-RU"}
        if len(TMDB_API_KEY) > 45 or "." in TMDB_API_KEY:
            hdrs["Authorization"] = f"Bearer {TMDB_API_KEY}"
        else:
            params["api_key"] = TMDB_API_KEY
        r = sess.get(f"{TMDB_BASE}/genre/movie/list", params=params, headers=hdrs, timeout=4)
        return r.status_code == 200, f"HTTP {r.status_code}"

    def p_kp():
        if not KP_API_KEY:
            return False, "нет KP_API_KEY"
        r = sess.get(f"{KP_BASE}/api/v2.2/films/filters", headers={"X-API-KEY": KP_API_KEY}, timeout=4)
        return r.status_code == 200, f"HTTP {r.status_code}"

    def p_anilist():
        r = sess.post(ANILIST_URL, json={"query": "{ Page(perPage: 1) { media(type: ANIME) { id } } }"}, timeout=4)
        return r.status_code == 200, f"HTTP {r.status_code}"

    def p_shiki():
        r = sess.get(f"{SHIKI_BASE}/api/animes/1", headers=SHIKI_HEADERS, timeout=2.5)
        return r.status_code == 200, f"HTTP {r.status_code} [{shiki_breaker_status()}]"

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(_ping, "Steam", p_steam),
            pool.submit(_ping, "TMDB", p_tmdb),
            pool.submit(_ping, "Кинопоиск", p_kp),
            pool.submit(_ping, "AniList", p_anilist),
            pool.submit(_ping, "Shikimori", p_shiki),
        ]
        f_gc = pool.submit(check_ai_status)
        checks = [f.result() for f in futs]
        gc_line, gc_bal, gc_bal_err = f_gc.result()
        checks.append(gc_line)

    c_used, c_max = CACHE.stats()
    errs = get_recent_errors(5)
    lines = [
        "🩺 <b>Статус бота</b>\n",
        *checks,
        "",
        f"📦 <b>Кэш в RAM:</b> {c_used} / {c_max}",
        f"📊 <b>Квота Кинопоиска сегодня:</b> {kp_quota_get()} / 500",
    ]

    if gc_bal:
        lines.append(f"\n🧠 <b>Остаток токенов GigaChat</b> (модель: <code>{esc(active_model_name())}</code>):")
        for b in gc_bal:
            u_name = b.get("usage") or "?"
            val = b.get("value")
            val_s = f"{int(val):,}".replace(",", " ") if isinstance(val, (int, float)) else str(val)
            lines.append(f"• <code>{esc(u_name)}</code>: {val_s}")
    elif gc_bal_err:
        lines.append(
            f"\n🧠 <b>GigaChat:</b> модель <code>{esc(active_model_name())}</code> • баланс по API: {esc(gc_bal_err)}"
        )
    elif has_gigachat_key():
        lines.append(
            f"\n🧠 <b>Провайдер ИИ:</b> {esc(active_provider_label())} • модель <code>{esc(active_model_name())}</code>"
        )

    if errs:
        lines.append("\n⚠️ <b>Последние ошибки:</b>")
        for e in errs:
            lines.append(f"<code>{esc(e)}</code>")
    else:
        lines.append("\n✨ <b>Ошибок за сессию не было.</b>")
    return "\n".join(lines)


# ---------- Команды и обработчики ----------

@bot.message_handler(commands=["start", "menu"])
def cmd_start(msg):
    st = get_state(msg.from_user.id)
    st["await_sim"] = None
    st["await_ai"] = None
    st["rnd_mode"] = False
    bot.send_message(
        msg.chat.id,
        "🎲 <b>Вечерняя рулетка</b>\n\nВыбирай категорию, настраивай фильтры или ищи похожие тайтлы:",
        reply_markup=kb_main(),
    )


@bot.message_handler(commands=["fav"])
def cmd_fav(msg):
    show_favs(msg.chat.id, msg.from_user.id, "all", 0)


@bot.message_handler(commands=["status"])
def cmd_status(msg):
    wait = bot.send_message(msg.chat.id, "🩺 Проверяю живые API...")
    report = run_status_report()
    try:
        bot.delete_message(msg.chat.id, wait.message_id)
    except Exception:
        pass
    bot.send_message(msg.chat.id, report)


def _handle_cb(call):
    uid = call.from_user.id
    chat_id = call.message.chat.id
    data = call.data
    st = get_state(uid)
    st["await_sim"] = None
    st["await_ai"] = None

    if data == "noop":
        return

    if data == "menu":
        st["rnd_mode"] = False
        safe_edit(chat_id, call.message, "🎲 <b>Вечерняя рулетка</b> — что подбираем?", kb_main())
        return

    # --- Избранное ---
    if data.startswith("favs:"):
        _, fcat, fpage = data.split(":")
        show_favs(chat_id, uid, fcat, int(fpage), call.message)
        return

    if data.startswith("fdel:"):
        _, fcat, fpage, item_id = data.split(":", 3)
        remove_fav(uid, item_id)
        show_favs(chat_id, uid, fcat, int(fpage), call.message)
        return

    if data.startswith("fclr:"):
        fcat = data.split(":", 1)[1]
        clear_favs(uid, fcat)
        show_favs(chat_id, uid, fcat, 0, call.message)
        return

    # --- Скрытые ---
    if data.startswith("bans:"):
        bpage = int(data.split(":", 1)[1])
        show_bans(chat_id, uid, bpage, call.message)
        return

    if data.startswith("unban:"):
        _, bpage, item_id = data.split(":", 2)
        unban_item(uid, item_id)
        show_bans(chat_id, uid, int(bpage), call.message)
        return

    if data == "ban_clr":
        clear_bans(uid)
        show_bans(chat_id, uid, 0, call.message)
        return

    # --- Рандом внутри категории ---
    if data.startswith("rnd_cat:"):
        cat = data.split(":", 1)[1]
        st["cat"] = cat
        st["rnd_mode"] = True
        execute_random_pick(chat_id, uid, cat)
        return

    if data == "rnd":
        cats = ["game", "anime"] + (["movie", "series", "cartoon"] if (TMDB_API_KEY or KP_API_KEY) else [])
        cat = random.choice(cats)
        st["cat"] = cat
        st["rnd_mode"] = True
        execute_random_pick(chat_id, uid, cat)
        return

    # --- Конструктор фильтров ---
    if data.startswith("cat:"):
        cat = data.split(":", 1)[1]
        st["cat"] = cat
        st["rnd_mode"] = False
        st["filters"] = load_user_filters(uid, cat)
        text, kb = render_constructor(cat, st["filters"])
        safe_edit(chat_id, call.message, text, kb)
        return

    if data.startswith("tags:") or data.startswith("extags:"):
        pref, cat, tab, page_s = data.split(":")
        mode = "exc" if pref == "extags" else "inc"
        page = int(page_s)
        st["rnd_mode"] = False
        if st.get("cat") != cat or not st.get("filters"):
            st["cat"] = cat
            st["filters"] = load_user_filters(uid, cat)
        st["tag_view"] = (cat, tab, page, mode)
        text, kb = render_tag_picker(cat, tab, page, st["filters"], mode=mode)
        safe_edit(chat_id, call.message, text, kb)
        return

    if data.startswith("tg:"):
        tid = data.split(":", 1)[1]
        tv = st.get("tag_view", (st.get("cat", "game"), "top", 0, "inc"))
        cat, tab, page = tv[0], tv[1], tv[2]
        if st.get("cat") != cat or not st.get("filters"):
            st["cat"] = cat
            st["filters"] = load_user_filters(uid, cat)
        flt = st["filters"]

        if cat in ("game", "anime"):
            tags = flt.setdefault("tags", [])
            ex_tags = flt.setdefault("ex_tags", [])
            if tid in tags:
                tags.remove(tid)
            else:
                if tid in ex_tags:
                    ex_tags.remove(tid)
                if len(tags) >= 3:
                    tags.pop(0)
                tags.append(tid)
            save_user_filters(uid, cat, flt)
            text, kb = render_tag_picker(cat, tab, page, flt, mode="inc")
            safe_edit(chat_id, call.message, text, kb)
        elif tab == "kp":
            flt["kp_genre"] = None if str(flt.get("kp_genre")) == tid else tid
            save_user_filters(uid, cat, flt)
            text, kb = render_constructor(cat, flt)
            safe_edit(chat_id, call.message, text, kb)
        else:
            key = "themes" if tab == "theme" else "genres"
            arr = flt.setdefault(key, [])
            if tid in arr:
                arr.remove(tid)
            else:
                if key == "genres":
                    ex_g = flt.setdefault("ex_genres", [])
                    if tid in ex_g:
                        ex_g.remove(tid)
                if len(arr) >= 2:
                    arr.pop(0)
                arr.append(tid)
            save_user_filters(uid, cat, flt)
            text, kb = render_tag_picker(cat, tab, page, flt, mode="inc")
            safe_edit(chat_id, call.message, text, kb)
        return

    if data.startswith("etg:"):
        tid = data.split(":", 1)[1]
        tv = st.get("tag_view", (st.get("cat", "game"), "top", 0, "exc"))
        cat, tab, page = tv[0], tv[1], tv[2]
        if st.get("cat") != cat or not st.get("filters"):
            st["cat"] = cat
            st["filters"] = load_user_filters(uid, cat)
        flt = st["filters"]

        if cat in ("game", "anime"):
            ex_tags = flt.setdefault("ex_tags", [])
            tags = flt.setdefault("tags", [])
            if tid in ex_tags:
                ex_tags.remove(tid)
            else:
                if tid in tags:
                    tags.remove(tid)
                if len(ex_tags) >= 5:
                    ex_tags.pop(0)
                ex_tags.append(tid)
        else:
            ex_g = flt.setdefault("ex_genres", [])
            genres = flt.setdefault("genres", [])
            if tid in ex_g:
                ex_g.remove(tid)
            else:
                if tid in genres:
                    genres.remove(tid)
                if len(ex_g) >= 3:
                    ex_g.pop(0)
                ex_g.append(tid)
        save_user_filters(uid, cat, flt)
        text, kb = render_tag_picker(cat, tab, page, flt, mode="exc")
        safe_edit(chat_id, call.message, text, kb)
        return

    if data in ("tg_clr", "etg_clr"):
        is_exc = data == "etg_clr"
        tv = st.get("tag_view", (st.get("cat", "game"), "top", 0, "exc" if is_exc else "inc"))
        cat, tab, page = tv[0], tv[1], tv[2]
        if st.get("cat") != cat or not st.get("filters"):
            st["cat"] = cat
            st["filters"] = load_user_filters(uid, cat)
        flt = st["filters"]
        if is_exc:
            if cat in ("game", "anime"):
                flt["ex_tags"] = []
            else:
                flt["ex_genres"] = []
        else:
            if cat in ("game", "anime"):
                flt["tags"] = []
            elif tab == "kp":
                flt["kp_genre"] = None
            elif tab == "theme":
                flt["themes"] = []
            else:
                flt["genres"] = []
        save_user_filters(uid, cat, flt)
        text, kb = render_tag_picker(cat, tab, page, flt, mode=("exc" if is_exc else "inc"))
        safe_edit(chat_id, call.message, text, kb)
        return

    if data.startswith("cyc:"):
        field = data.split(":", 1)[1]
        if field not in CYCLES:
            return
        cat = st.get("cat", "game")
        flt = st.get("filters")
        if not flt or field not in flt:
            flt = load_user_filters(uid, cat)
            st["filters"] = flt
            if field not in flt:
                return
        opts = list(CYCLES[field])
        if field == "kp_sort" and not TMDB_API_KEY and "trend" in opts:
            opts.remove("trend")
        cur = flt.get(field, opts[0])
        new_val = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else opts[0]
        flt[field] = new_val

        if field == "c_type" and TMDB_API_KEY:
            valid_ids = {k for k, _ in get_tmdb_genres(new_val)}
            if flt.get("genres"):
                flt["genres"] = [g for g in flt["genres"] if g in valid_ids]
            if flt.get("ex_genres"):
                flt["ex_genres"] = [g for g in flt["ex_genres"] if g in valid_ids]

        if field in ("kp_sort", "a_sort") and new_val == "new":
            flt["era"] = "fresh"
        elif field == "era" and new_val not in ("any", "fresh", "y20s"):
            if flt.get("kp_sort") == "new":
                flt["kp_sort"] = "hits"
            if flt.get("a_sort") == "new":
                flt["a_sort"] = "pop"

        save_user_filters(uid, cat, flt)
        text, kb = render_constructor(cat, flt)
        safe_edit(chat_id, call.message, text, kb)
        return

    # --- Запуск подбора и работа с карточкой ---
    if data == "go:one":
        st["rnd_mode"] = False
        execute_pick(chat_id, uid, "one")
        return

    if data == "go:list":
        st["rnd_mode"] = False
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
        if st.get("rnd_mode") and st.get("cat"):
            execute_random_pick(chat_id, uid, st["cat"])
        else:
            execute_pick(chat_id, uid, "one")
        return

    if data == "ban" or data.startswith("ban:"):
        item_id = data.split(":", 1)[1] if ":" in data else None
        item = resolve_card_item(uid, item_id, call.message)
        last = st.get("last_item")
        is_current = (not item_id) or (last and last.get("id") == item_id)

        if item:
            ban_item(uid, item)
            if st.get("batch"):
                st["batch"] = [x for x in st["batch"] if x["id"] != item["id"]]

        upd_kb = _update_card_button_label(call.message, data, "🚫 Скрыто", new_cb="noop")
        if upd_kb:
            try:
                bot.edit_message_reply_markup(chat_id, call.message.message_id, reply_markup=upd_kb)
            except Exception:
                pass

        if not is_current:
            return

        if st.get("cat"):
            if st.get("rnd_mode"):
                execute_random_pick(chat_id, uid, st["cat"])
            else:
                execute_pick(chat_id, uid, "one")
        elif st.get("batch"):
            send_batch_list(chat_id, uid, st["batch"], st.get("batch_header", "📋 <b>Оставшиеся варианты:</b>"))
        else:
            bot.send_message(chat_id, "🚫 Скрыто. Выбери категорию:", reply_markup=kb_main())
        return

    if data == "fav_t" or data.startswith("fav_t:"):
        item_id = data.split(":", 1)[1] if ":" in data else None
        item = resolve_card_item(uid, item_id, call.message)
        if not item:
            return
        now_fav = toggle_fav(uid, item)
        new_lbl = "⭐ Убрать" if now_fav else "⭐ В избранное"
        upd_kb = _update_card_button_label(call.message, data, new_lbl)
        if upd_kb:
            try:
                bot.edit_message_reply_markup(chat_id, call.message.message_id, reply_markup=upd_kb)
            except Exception:
                pass
        return

    # --- Поиск похожего ---
    if data == "sim_menu":
        st["rnd_mode"] = False
        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton("🎮 Похожая игра", callback_data="sim_ask:game"),
            types.InlineKeyboardButton("⛩ Похожее аниме", callback_data="sim_ask:anime"),
        )
        kb.row(
            types.InlineKeyboardButton("🎬 Похожий фильм", callback_data="sim_ask:movie"),
            types.InlineKeyboardButton("📺 Похожий сериал", callback_data="sim_ask:series"),
        )
        kb.row(types.InlineKeyboardButton("🎨 Похожий мультфильм", callback_data="sim_ask:cartoon"))
        kb.row(types.InlineKeyboardButton("🏠 В меню", callback_data="menu"))
        safe_edit(chat_id, call.message, "🔎 <b>Похожее по названию</b>\n\nВ какой категории ищем аналоги?", kb)
        return

    if data.startswith("sim_ask:"):
        cat = data.split(":", 1)[1]
        st["await_sim"] = cat
        examples = {
            "game": "например: <code>Supermarket Simulator</code>, <code>Cookie Clicker</code> или <code>Factorio</code>",
            "anime": "например: <code>Поднятие уровня в одиночку</code> или <code>Тетрадь смерти</code>",
            "movie": "например: <code>Начало</code> или <code>Джентльмены</code>",
            "series": "например: <code>Триггер</code>, <code>Во все тяжкие</code> или <code>Тьма</code>",
            "cartoon": "например: <code>Аркейн</code>, <code>Гравити Фолз</code> или <code>Зверополис</code>",
        }[cat]
        kb = types.InlineKeyboardMarkup()
        kb.row(types.InlineKeyboardButton("❌ Отмена", callback_data="menu"))
        safe_edit(chat_id, call.message, f"✍️ Напиши название в чат ({examples}):", kb)
        return

    # --- Поиск по описанию (GigaChat / Cloud.ru) ---
    if data == "ai_menu":
        st["rnd_mode"] = False
        if not has_gigachat_key():
            bot.send_message(
                chat_id,
                "⚠️ Добавь <code>CLOUDRU_API_KEY</code> или <code>GIGACHAT_CREDENTIALS</code> в настройках Bothost → «Переменные» и перезапусти бота.",
                reply_markup=kb_main(),
            )
            return
        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton("🎮 Игра", callback_data="ai_ask:game"),
            types.InlineKeyboardButton("⛩ Аниме", callback_data="ai_ask:anime"),
        )
        kb.row(
            types.InlineKeyboardButton("🎬 Фильм", callback_data="ai_ask:movie"),
            types.InlineKeyboardButton("📺 Сериал", callback_data="ai_ask:series"),
        )
        kb.row(types.InlineKeyboardButton("🎨 Мультфильм", callback_data="ai_ask:cartoon"))
        kb.row(types.InlineKeyboardButton("🏠 В меню", callback_data="menu"))
        safe_edit(chat_id, call.message, "🧠 <b>Поиск по описанию</b>\n\nЧто именно вспоминаем?", kb)
        return

    if data.startswith("ai_ask:"):
        cat = data.split(":", 1)[1]
        if cat in ("movie", "series", "cartoon") and not TMDB_API_KEY and not KP_API_KEY:
            bot.send_message(
                chat_id,
                "⚠️ Добавь <code>TMDB_API_KEY</code> или <code>KP_API_KEY</code> в настройках Bothost → «Переменные».",
                reply_markup=kb_main(),
            )
            return
        st["await_ai"] = cat
        kb = types.InlineKeyboardMarkup()
        kb.row(types.InlineKeyboardButton("❌ Отмена", callback_data="menu"))
        safe_edit(chat_id, call.message, "✍️ Напиши в чат, что помнишь о сюжете, сценах или деталях:", kb)
        return


@bot.callback_query_handler(func=lambda c: True)
def on_cb(call):
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass
    try:
        _handle_cb(call)
    except Exception as e:
        log_error("Callback", f"{call.data} -> {e}")


def find_similar_cinema_hybrid(query, cat, banned, limit=5, ex_genres=None):
    if TMDB_API_KEY:
        src, media = search_tmdb_first(query, cat)
        if src and media:
            is_ru = (src.get("original_language") == "ru") or ("RU" in (src.get("origin_country") or []))
            if is_ru and KP_API_KEY and not ex_genres:
                kp_name, kp_items = find_similar_kp(query, cat, banned, limit)
                if kp_items:
                    return kp_name, kp_items
            t_name, t_items = find_similar_tmdb(
                query, cat, banned, limit, src=src, media=media, ex_genres=ex_genres
            )
            if t_items:
                return t_name, t_items
    if KP_API_KEY:
        return find_similar_kp(query, cat, banned, limit)
    return None, []


@bot.message_handler(content_types=["text"])
def on_text(msg):
    uid = msg.from_user.id
    st = get_state(uid)

    ai_cat = st.get("await_ai")
    if ai_cat:
        query = msg.text.strip()
        st["await_ai"] = None

        ok, val_err = validate_query(query)
        if not ok:
            kb = types.InlineKeyboardMarkup()
            kb.row(
                types.InlineKeyboardButton("🔁 Попробовать ещё", callback_data=f"ai_ask:{ai_cat}"),
                types.InlineKeyboardButton("🏠 В меню", callback_data="menu"),
            )
            bot.send_message(msg.chat.id, esc(val_err), reply_markup=kb)
            return

        wait = bot.send_message(msg.chat.id, "🧠 Ищу по описанию...")
        candidates, err = guess_titles(query, ai_cat, uid)
        items = []
        if not err and candidates:
            g_reg = load_user_filters(uid, "game").get("g_region", "ru") if ai_cat == "game" else "ru"
            items = resolve_candidates(candidates, ai_cat, g_region=g_reg)

        try:
            bot.delete_message(msg.chat.id, wait.message_id)
        except Exception:
            pass

        if err or not items:
            kb = types.InlineKeyboardMarkup()
            kb.row(
                types.InlineKeyboardButton("🔁 Другой запрос", callback_data=f"ai_ask:{ai_cat}"),
                types.InlineKeyboardButton("🏠 В меню", callback_data="menu"),
            )
            bot.send_message(
                msg.chat.id,
                esc(err) if err else "😔 Ничего не нашлось в базах. Попробуй описать иначе.",
                reply_markup=kb,
            )
            return

        st["cat"] = None
        st["rnd_mode"] = False
        send_batch_list(msg.chat.id, uid, items, "🧠 <b>Вот что нашлось по описанию:</b>")
        return

    sim_cat = st.get("await_sim")
    if not sim_cat:
        bot.send_message(msg.chat.id, "Нажми /start или выбери категорию кнопками ниже 👇", reply_markup=kb_main())
        return

    query = msg.text.strip()
    st["await_sim"] = None
    wait = bot.send_message(msg.chat.id, f"🔎 Ищу похожие варианты на «{esc(query)}»...")
    excluded = get_excluded_ids(uid)

    src_name, items = None, []
    if sim_cat == "game":
        g_flt = load_user_filters(uid, "game")
        src_name, items = find_similar_games(
            query,
            excluded,
            5,
            region=g_flt.get("g_region", "ru"),
            ex_tags=g_flt.get("ex_tags") or [],
            hide_nsfw=(g_flt.get("g_nsfw", "safe") != "all"),
        )
    elif sim_cat == "anime":
        a_flt = load_user_filters(uid, "anime")
        src_name, items = find_similar_anime(query, excluded, 5, ex_tags=a_flt.get("ex_tags") or [])
    else:
        c_flt = load_user_filters(uid, sim_cat)
        src_name, items = find_similar_cinema_hybrid(
            query, sim_cat, excluded, 5, ex_genres=c_flt.get("ex_genres") or []
        )

    try:
        bot.delete_message(msg.chat.id, wait.message_id)
    except Exception:
        pass

    if not items:
        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton("🔁 Другое название", callback_data=f"sim_ask:{sim_cat}"),
            types.InlineKeyboardButton("🏠 В меню", callback_data="menu"),
        )
        bot.send_message(
            msg.chat.id,
            f"😔 Не нашёл похожих вариантов для «{esc(query)}». Проверь название или попробуй оригинал на английском.",
            reply_markup=kb,
        )
        return

    st["cat"] = None
    st["rnd_mode"] = False
    send_batch_list(msg.chat.id, uid, items, f"🔎 <b>Похожее на «{esc(src_name or query)}»:</b>")


def setup_bot_menu():
    try:
        bot.set_my_commands([
            types.BotCommand("start", "Главное меню"),
            types.BotCommand("fav", "Избранное"),
            types.BotCommand("status", "Статус API и квота"),
        ])
        bot.set_chat_menu_button(menu_button=types.MenuButtonCommands())
    except Exception as e:
        print(f"setup_bot_menu error: {e}", flush=True)


if __name__ == "__main__":
    try:
        bot.remove_webhook()
    except Exception:
        pass
    setup_bot_menu()
    print("Evening Roulette Bot started!", flush=True)
    bot.infinity_polling(timeout=20, long_polling_timeout=15)
