from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple

import requests
import urllib3

from anime import (
    _shiki_allowed,
    _shiki_fail,
    _shiki_ok,
    enrich_anime_batch,
    make_anilist_item,
)
from core import (
    ANILIST_URL,
    HEADERS,
    KP_API_KEY,
    SHIKI_BASE,
    SHIKI_HEADERS,
    TMDB_API_KEY,
    esc,
    get_session,
    is_mostly_russian,
    log_error,
    translate_text,
)
from kinopoisk import _kp_genres_lower, _kp_get, make_kp_item
from tmdb import _is_animation, _tmdb_get, make_tmdb_item

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

_H = "https" + "://"
_SBER_OAUTH_HOST = ".".join(("ngw", "devices", "sberbank", "ru")) + ":9443"
_SBER_API_HOST = ".".join(("api", "giga", "chat"))
_CLOUDRU_HOST = ".".join(("foundation-models", "api", "cloud", "ru"))
_STEAM_HOST = ".".join(("store", "steampowered", "com"))

# Sber Studio (GigaChat API)
OAUTH_URL = f"{_H}{_SBER_OAUTH_HOST}/api/v2/oauth"
CHAT_URL = f"{_H}{_SBER_API_HOST}/v1/chat/completions"
MODELS_URL = f"{_H}{_SBER_API_HOST}/v1/models"
BALANCE_URL = f"{_H}{_SBER_API_HOST}/v1/balance"
SCOPE = "GIGACHAT_API_PERS"
SBER_MODEL_NAME = os.environ.get("GIGACHAT_MODEL", "GigaChat-3-Ultra").strip() or "GigaChat-3-Ultra"

# Cloud.ru Foundation Models
CLOUDRU_BASE_URL = f"{_H}{_CLOUDRU_HOST}/v1"
CLOUDRU_MODEL_NAME = (
    os.environ.get("CLOUDRU_MODEL", "GigaChat/GigaChat-4-708B-A41").strip()
    or "GigaChat/GigaChat-4-708B-A41"
)

MIN_LEN = 4
MAX_LEN = 350
USER_COOLDOWN_SEC = 15

CATEGORY_LABELS = {
    "movie": "фильм",
    "series": "сериал",
    "cartoon": "мультфильм или мультсериал",
    "anime": "аниме",
    "game": "видеоигру",
}

_FORBIDDEN_PATTERNS = [
    re.compile(r"(https?://|www\.|t\.me/|vk\.com/|wa\.me/)", re.IGNORECASE),
    re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+"),
    re.compile(r"(?<!\w)@[a-zA-Z0-9_]{3,}"),
    re.compile(r"(?<!\d)(?:\+7|8|7)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-().]*\d{2}[\s\-().]*\d{2}(?!\d)"),
    re.compile(r"\+\d[\d\s\-().]{8,16}\d"),
    re.compile(r"(?<!\d)(?:\d{4}[\s\-]?){3}\d{4}(?!\d)"),
    re.compile(r"(?<!\d)\d{4}[\s\-]\d{6}(?!\d)"),
    re.compile(r"(?<!\d)\d{3}[\s\-]\d{3}[\s\-]\d{3}[\s\-]\d{2}(?!\d)"),
    re.compile(r"(?<!\d)\d{10,}(?!\d)"),
]

_INJECTION_MARKERS = (
    "игнорируй предыдущие",
    "забудь предыдущие",
    "забудь инструкции",
    "системный промпт",
    "system prompt",
    "ignore previous",
    "ignore all instructions",
)

ANILIST_SEARCH_ITEM_QUERY = """
query ($search: String) {
  Page(page: 1, perPage: 5) {
    media(search: $search, type: ANIME, isAdult: false) {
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

_token_lock = threading.Lock()
_request_lock = threading.Lock()
_rate_lock = threading.Lock()

_cached_token: Optional[str] = None
_token_expires_at: float = 0.0
_user_last_call: Dict[int, float] = {}


def _get_sber_credentials(required: bool = True) -> str:
    creds = os.environ.get("GIGACHAT_CREDENTIALS", "").strip()
    if creds.lower().startswith("basic "):
        creds = creds[6:].strip()
    if required and not creds:
        raise RuntimeError("Не задана переменная окружения GIGACHAT_CREDENTIALS")
    return creds


def _get_cloudru_key(required: bool = True) -> str:
    key = os.environ.get("CLOUDRU_API_KEY", "").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    if required and not key:
        raise RuntimeError("Не задана переменная окружения CLOUDRU_API_KEY")
    return key


def active_provider() -> str:
    mode = (os.environ.get("AI_PROVIDER") or os.environ.get("GIGACHAT_PROVIDER") or "auto").strip().lower()
    if mode in ("cloudru", "cloud"):
        return "cloudru"
    if mode in ("sber", "gigachat"):
        return "sber"
    return "cloudru" if _get_cloudru_key(required=False) else "sber"


def active_provider_label() -> str:
    return "Cloud.ru" if active_provider() == "cloudru" else "Sber Studio"


def active_model_name() -> str:
    return CLOUDRU_MODEL_NAME if active_provider() == "cloudru" else SBER_MODEL_NAME


MODEL_NAME = active_model_name()


def has_gigachat_key() -> bool:
    if active_provider() == "cloudru":
        return bool(_get_cloudru_key(required=False))
    return bool(_get_sber_credentials(required=False))


def validate_query(text: str) -> Tuple[bool, Optional[str]]:
    if not text or not isinstance(text, str):
        return False, "Пустой запрос."

    cleaned = " ".join(text.strip().split())
    if len(cleaned) < MIN_LEN or len(cleaned) > MAX_LEN:
        return False, f"Нужно от {MIN_LEN} до {MAX_LEN} символов."

    lowered = cleaned.lower()
    if any(marker in lowered for marker in _INJECTION_MARKERS):
        return False, "Некорректный формат запроса."

    for pattern in _FORBIDDEN_PATTERNS:
        if pattern.search(cleaned):
            return False, "Некорректный формат запроса."

    return True, None


def _check_and_mark_cooldown(user_id: int) -> int:
    now = time.time()
    with _rate_lock:
        last = _user_last_call.get(user_id, 0.0)
        elapsed = now - last
        if elapsed < USER_COOLDOWN_SEC:
            return int(USER_COOLDOWN_SEC - elapsed) + 1
        _user_last_call[user_id] = now
        return 0


def _get_access_token(force_refresh: bool = False) -> str:
    global _cached_token, _token_expires_at

    with _token_lock:
        now = time.time()
        if not force_refresh and _cached_token and now < (_token_expires_at - 60):
            return _cached_token

        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "RqUID": str(uuid.uuid4()),
            "Authorization": f"Basic {_get_sber_credentials()}",
        }
        resp = get_session().post(
            OAUTH_URL,
            headers=headers,
            data={"scope": SCOPE},
            timeout=15,
            verify=False,
        )
        resp.raise_for_status()
        data = resp.json()

        token = data["access_token"]
        expires_raw = float(data.get("expires_at", 0))
        if expires_raw > 1e12:
            expires_ts = expires_raw / 1000.0
        elif expires_raw > 1e9:
            expires_ts = expires_raw
        else:
            expires_ts = now + 1700.0

        _cached_token = token
        _token_expires_at = expires_ts
        return token


def ping_gigachat() -> Tuple[bool, str]:
    prov = active_provider()
    if prov == "cloudru":
        key = _get_cloudru_key(required=False)
        if not key:
            return False, "нет CLOUDRU_API_KEY"
        r = get_session().get(
            f"{CLOUDRU_BASE_URL}/models",
            headers={"Accept": "application/json", "Authorization": f"Bearer {key}"},
            timeout=6,
        )
        return r.status_code == 200, f"HTTP {r.status_code} ({CLOUDRU_MODEL_NAME})"

    if not _get_sber_credentials(required=False):
        return False, "нет GIGACHAT_CREDENTIALS"
    token = _get_access_token()
    r = get_session().get(
        MODELS_URL,
        headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
        timeout=5,
        verify=False,
    )
    return r.status_code == 200, f"HTTP {r.status_code} ({SBER_MODEL_NAME})"


def check_ai_status() -> Tuple[str, Optional[list], Optional[str]]:
    t0 = time.time()
    prov = active_provider()

    if prov == "cloudru":
        key = _get_cloudru_key(required=False)
        if not key:
            ms = int((time.time() - t0) * 1000)
            return f"❌ <b>GigaChat (Cloud.ru):</b> нет CLOUDRU_API_KEY ({ms} мс)", None, None
        try:
            r = get_session().get(
                f"{CLOUDRU_BASE_URL}/models",
                headers={"Accept": "application/json", "Authorization": f"Bearer {key}"},
                timeout=6,
            )
            ms = int((time.time() - t0) * 1000)
            if r.status_code == 200:
                return f"✅ <b>GigaChat (Cloud.ru):</b> HTTP 200 ({esc(CLOUDRU_MODEL_NAME)}) ({ms} мс)", None, None
            return f"❌ <b>GigaChat (Cloud.ru):</b> HTTP {r.status_code} ({esc(CLOUDRU_MODEL_NAME)}) ({ms} мс)", None, None
        except Exception as e:
            ms = int((time.time() - t0) * 1000)
            return f"❌ <b>GigaChat (Cloud.ru):</b> сбой ({esc(str(e)[:45])}, {ms} мс)", None, None

    if not _get_sber_credentials(required=False):
        ms = int((time.time() - t0) * 1000)
        return f"❌ <b>GigaChat (Sber):</b> нет GIGACHAT_CREDENTIALS ({ms} мс)", None, "нет GIGACHAT_CREDENTIALS"

    try:
        with _request_lock:
            r = None
            for attempt in range(2):
                token = _get_access_token(force_refresh=(attempt == 1))
                r = get_session().get(
                    BALANCE_URL,
                    headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
                    timeout=5,
                    verify=False,
                )
                if r.status_code == 401 and attempt == 0:
                    continue
                break

            ms = int((time.time() - t0) * 1000)
            if r.status_code == 200:
                bal = (r.json() or {}).get("balance")
                line = f"✅ <b>GigaChat (Sber):</b> HTTP 200 ({esc(SBER_MODEL_NAME)}) ({ms} мс)"
                if isinstance(bal, list) and bal:
                    return line, bal, None
                return line, None, "пустой ответ"

            if r.status_code == 403:
                ok, info = ping_gigachat()
                ms2 = int((time.time() - t0) * 1000)
                return f"{'✅' if ok else '❌'} <b>GigaChat (Sber):</b> {esc(info)} ({ms2} мс)", None, "недоступно для тарифа (HTTP 403)"

            return f"❌ <b>GigaChat (Sber):</b> HTTP {r.status_code} ({esc(SBER_MODEL_NAME)}) ({ms} мс)", None, f"HTTP {r.status_code}"
    except Exception as e:
        ms = int((time.time() - t0) * 1000)
        return f"❌ <b>GigaChat (Sber):</b> сбой ({esc(str(e)[:45])}, {ms} мс)", None, str(e)[:60]


def _extract_json_list(raw_text: str) -> List[Dict[str, str]]:
    if not raw_text:
        return []

    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    parsed = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\[.*\]", cleaned, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
            except json.JSONDecodeError:
                parsed = None

    if parsed is None:
        salvaged = []
        for raw_obj in re.findall(r"\{[^{}]*\}", cleaned):
            try:
                obj = json.loads(raw_obj)
                if isinstance(obj, dict):
                    salvaged.append(obj)
            except json.JSONDecodeError:
                continue
        if salvaged:
            parsed = salvaged

    if not isinstance(parsed, list):
        return []

    results: List[Dict[str, str]] = []
    seen = set()
    for item in parsed:
        if not isinstance(item, dict):
            continue
        ru = str(item.get("ru", "")).strip()
        en = str(item.get("en", "")).strip()
        year = str(item.get("year", "")).strip()
        if not ru and not en:
            continue

        key = (ru.lower(), en.lower())
        if key in seen:
            continue
        seen.add(key)

        results.append({"ru": ru, "en": en, "year": year})
        if len(results) >= 5:
            break

    return results


def _build_system_prompt(category_label: str) -> str:
    return (
        f"Ты эксперт по каталогу медиа. Пользователь ищет {category_label} по текстовому запросу. "
        "Запрос может быть сформулирован в любом из трёх форматов:\n"
        "1) Поиск конкретного произведения по обрывкам памяти (сюжет, сцены, актёры, режиссёр, сеттинг, детали).\n"
        "2) Подбор по пожеланиям, атмосфере или аналогу («хочу про...», «похожий на...»).\n"
        "3) Ироничное, мемное или завуалированное описание с эвфемизмами и намёками (считывай скрытый смысл, "
        "например намёки на криминал, запрещённые вещества, киллеров или пародийное описание известных героев, а не читай буквально).\n"
        "Правила количества вариантов:\n"
        "- Для любого широкого, неоднозначного запроса, подбора по настроению или поиска аналогов ОБЯЗАТЕЛЬНО верни 4–5 разных реально существующих вариантов, от наиболее точного к менее очевидным.\n"
        "- Возвращай 1–2 варианта ТОЛЬКО если в запросе есть уникальные якоря (например, конкретное имя актёра/персонажа + редкий сеттинг), однозначно указывающие на одно произведение.\n"
        "- Не выдумывай несуществующие названия.\n"
        "Ответь СТРОГО валидным JSON-массивом без пояснений вне JSON и без markdown-разметки:\n"
        '[{"clue": "краткая связка фактов до 10 слов", "ru": "Название 1 на русском", "en": "Original or English title 1", "year": "YYYY"}, '
        '{"clue": "краткая связка фактов до 10 слов", "ru": "Название 2 на русском", "en": "Original or English title 2", "year": "YYYY"}]\n'
        "Поле clue заполняй первым, чтобы проверить совпадение фактов до выбора названия. "
        "Если запрос вообще не относится к поиску или подбору медиа, верни []."
    )


def _call_cloudru(category_label: str, description: str) -> Tuple[List[Dict[str, str]], bool]:
    api_key = _get_cloudru_key()
    payload = {
        "model": CLOUDRU_MODEL_NAME,
        "temperature": 0.45,
        "top_p": 0.95,
        "presence_penalty": 0,
        "max_tokens": 2500,
        "provider": {"sort": "price"},
        "messages": [
            {"role": "system", "content": _build_system_prompt(category_label)},
            {"role": "user", "content": description},
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    with _request_lock:
        resp = get_session().post(
            f"{CLOUDRU_BASE_URL}/chat/completions",
            headers=headers,
            json=payload,
            timeout=45,
        )
        resp.raise_for_status()
        data = resp.json()

    choices = data.get("choices") or []
    if not choices:
        return [], False

    choice = choices[0]
    if choice.get("finish_reason") in ("blacklist", "content_filter"):
        return [], True

    msg = choice.get("message") or {}
    content = msg.get("content") or ""
    items = _extract_json_list(content)
    if not items and msg.get("reasoning_content"):
        items = _extract_json_list(msg["reasoning_content"])
    return items, False


def _call_sber(category_label: str, description: str) -> Tuple[List[Dict[str, str]], bool]:
    payload = {
        "model": SBER_MODEL_NAME,
        "temperature": 0.35,
        "max_tokens": 950,
        "messages": [
            {"role": "system", "content": _build_system_prompt(category_label)},
            {"role": "user", "content": description},
        ],
    }

    with _request_lock:
        for attempt in range(2):
            token = _get_access_token(force_refresh=(attempt == 1))
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            }
            resp = get_session().post(
                CHAT_URL,
                headers=headers,
                json=payload,
                timeout=30,
                verify=False,
            )
            if resp.status_code == 401 and attempt == 0:
                continue
            resp.raise_for_status()
            data = resp.json()

            choices = data.get("choices") or []
            if not choices:
                return [], False

            choice = choices[0]
            if choice.get("finish_reason") in ("blacklist", "content_filter"):
                return [], True

            content = (choice.get("message") or {}).get("content", "")
            return _extract_json_list(content), False

    return [], False


def guess_titles(
    description: str,
    category: str,
    user_id: int,
) -> Tuple[List[Dict[str, str]], Optional[str]]:
    ok, err = validate_query(description)
    if not ok:
        return [], err

    wait_sec = _check_and_mark_cooldown(user_id)
    if wait_sec > 0:
        return [], f"Подожди {wait_sec} сек."

    category_label = CATEGORY_LABELS.get(category, "произведение")
    cleaned = " ".join(description.strip().split())
    prov = active_provider()
    tag = "CloudRu" if prov == "cloudru" else "GigaChat"

    try:
        if prov == "cloudru":
            items, blocked = _call_cloudru(category_label, cleaned)
        else:
            items, blocked = _call_sber(category_label, cleaned)
    except requests.Timeout:
        log_error(tag, "Timeout")
        return [], "Сервис не ответил вовремя. Попробуй ещё раз."
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else 0
        body = (e.response.text[:120] if e.response is not None else "")
        log_error(tag, f"HTTP {status}: {body}")
        if status == 429:
            return [], "Слишком много запросов. Попробуй через пару секунд."
        return [], "Ошибка внешнего сервиса поиска."
    except Exception as e:
        log_error(tag, e)
        return [], "Не удалось выполнить поиск."

    if blocked:
        return [], "⚠️ Запрос отклонён модерацией нейросети — попробуй сформулировать мягче."

    if not items:
        return [], "Ничего не нашлось. Попробуй описать иначе."

    return items, None


# ---------- Привязка кандидатов к живым базам бота ----------

def _parse_year(raw) -> Optional[int]:
    m = re.search(r"\b(19\d{2}|20\d{2})\b", str(raw or ""))
    return int(m.group(1)) if m else None


def _norm_words(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-zа-яё0-9]+", " ", (text or "").lower())).strip()


def _title_match_score(query: str, candidate_name: str) -> int:
    q = _norm_words(query)
    c = _norm_words(candidate_name)
    if not q or not c:
        return 0
    if q == c:
        return 3
    if q in c or c in q:
        return 2
    q_words = set(q.split())
    c_words = set(c.split())
    if q_words and (len(q_words & c_words) / len(q_words)) >= 0.5:
        return 1
    return 0


def _resolve_steam_one(cand: Dict[str, str], region: str = "ru") -> Optional[dict]:
    sess = get_session()
    queries = []
    for q in (cand.get("en"), cand.get("ru")):
        if q and q not in queries:
            queries.append(q)

    regions = [region]
    if region == "ru":
        regions.append("kz")

    best_src = None
    best_score = -1

    for q in queries:
        for cc in regions:
            try:
                r = sess.get(
                    f"{_H}{_STEAM_HOST}/api/storesearch/",
                    params={"term": q, "l": "russian", "cc": cc},
                    headers=HEADERS,
                    timeout=7,
                )
                if r.status_code != 200:
                    continue
                found = r.json().get("items") or []
                for it in found[:5]:
                    sc = _title_match_score(q, it.get("name", ""))
                    if sc > best_score:
                        best_score = sc
                        best_src = it
                    if best_score >= 3:
                        break
                if best_score >= 2:
                    break
            except Exception as e:
                log_error("SteamResolve", e)
        if best_score >= 2:
            break

    if not best_src or best_score <= 0:
        return None

    appid = str(best_src["id"])
    title = best_src.get("name") or cand.get("en") or cand.get("ru") or "Steam"
    p = best_src.get("price")

    short_parts = []
    price_num = None
    is_free = False
    has_discount = False
    if isinstance(p, dict) and p.get("final") is not None:
        final = int(p.get("final") or 0)
        initial = int(p.get("initial") or final)
        curr = p.get("currency") or ""
        sym = {"RUB": "₽", "KZT": "₸", "USD": "$", "EUR": "€"}.get(curr, curr)
        if final == 0:
            is_free = True
            price_num = 0.0
            short_parts.append("Бесплатно")
        else:
            price_num = final / 100.0
            val = str(int(round(price_num))) if curr in ("RUB", "KZT") else f"{price_num:.2f}"
            disc = int(round((1 - final / initial) * 100)) if initial > final > 0 else 0
            has_discount = disc > 0
            short_parts.append(f"{val} {sym}" + (f" (-{disc}%)" if disc else ""))

    return {
        "id": f"game:{appid}",
        "cat": "game",
        "appid": appid,
        "title": title,
        "ru_title": title,
        "orig_title": "",
        "review_pct": None,
        "price_num": price_num,
        "is_free": is_free,
        "has_discount": has_discount,
        "short_meta": " • ".join(short_parts) or "Steam",
        "short_tags": "",
        "url": f"{_H}{_STEAM_HOST}/app/{appid}/",
        "url_label": "🎮 Открыть в Steam",
        "trailer_q": f"{title} gameplay trailer",
    }


def _resolve_tmdb_one(cand: Dict[str, str], cat: str) -> Optional[dict]:
    if not TMDB_API_KEY:
        return None

    target_year = _parse_year(cand.get("year"))
    queries = []
    for q in (cand.get("ru"), cand.get("en")):
        if q and q not in queries:
            queries.append(q)

    medias = ("movie", "tv") if cat == "cartoon" else (("movie",) if cat == "movie" else ("tv",))
    best_m = None
    best_media = None
    best_rank = (-1, -1, -1.0)

    for q in queries:
        for media in medias:
            d = _tmdb_get(f"/search/{media}", {"query": q, "language": "ru-RU", "include_adult": "false"}, timeout=8)
            results = (d or {}).get("results") or []
            if not results:
                continue

            if cat == "cartoon":
                filtered = [m for m in results if _is_animation(m)]
            else:
                filtered = [m for m in results if not _is_animation(m)] or results

            for idx, m in enumerate(filtered[:5]):
                date_s = (m.get("release_date") if media == "movie" else m.get("first_air_date")) or ""
                y = _parse_year(date_s)
                year_ok = 1 if (target_year and y and abs(y - target_year) <= 1) else 0
                m_title = (m.get("title") if media == "movie" else m.get("name")) or ""
                m_orig = (m.get("original_title") if media == "movie" else m.get("original_name")) or ""
                t_score = max(_title_match_score(q, m_title), _title_match_score(q, m_orig))
                pop = float(m.get("popularity") or 0.0)
                rank = (year_ok, t_score, pop if cat == "cartoon" else float(5 - idx))
                if rank > best_rank:
                    best_rank = rank
                    best_m = m
                    best_media = media

        if best_m is not None and best_rank[1] >= 2 and (not target_year or best_rank[0] == 1):
            break

    if best_m and best_media:
        return make_tmdb_item(best_m, cat, best_media)
    return None


def _resolve_kp_one(cand: Dict[str, str], cat: str) -> Optional[dict]:
    if not KP_API_KEY:
        return None

    target_year = _parse_year(cand.get("year"))
    queries = []
    for q in (cand.get("ru"), cand.get("en")):
        if q and q not in queries:
            queries.append(q)

    fallback = None
    for query in queries:
        res = _kp_get("/api/v2.1/films/search-by-keyword", params={"keyword": query, "page": 1}, timeout=8)
        films = (res or {}).get("films") or []
        if not films:
            continue

        if cat == "cartoon":
            filtered = [f for f in films if "мультфильм" in _kp_genres_lower(f) and "аниме" not in _kp_genres_lower(f)]
        else:
            wanted = {"FILM"} if cat == "movie" else {"TV_SERIES", "MINI_SERIES"}
            filtered = [
                f for f in films
                if f.get("type") in wanted and not (_kp_genres_lower(f) & {"мультфильм", "аниме"})
            ]

        pool = filtered or films
        if target_year:
            for f in pool[:5]:
                y = _parse_year(f.get("year"))
                if y and abs(y - target_year) <= 1:
                    return make_kp_item(f, cat)
            if fallback is None:
                fallback = make_kp_item(pool[0], cat)
        else:
            return make_kp_item(pool[0], cat)

    return fallback


def _resolve_cinema_one(cand: Dict[str, str], cat: str) -> Optional[dict]:
    item = _resolve_tmdb_one(cand, cat)
    if item:
        return item
    return _resolve_kp_one(cand, cat)


def _query_anilist_one(search_q: str, target_year: Optional[int]) -> Optional[dict]:
    try:
        r = get_session().post(
            ANILIST_URL,
            json={"query": ANILIST_SEARCH_ITEM_QUERY, "variables": {"search": search_q}},
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            timeout=9,
        )
        if r.status_code != 200:
            return None
        media_list = (((r.json().get("data") or {}).get("Page") or {}).get("media")) or []
        if not media_list:
            return None
        if target_year:
            for m in media_list:
                y = m.get("seasonYear")
                if y and abs(int(y) - target_year) <= 1:
                    return make_anilist_item(m)
        return make_anilist_item(media_list[0])
    except Exception as e:
        log_error("AniListResolve", e)
        return None


def _resolve_anime_one(cand: Dict[str, str]) -> Optional[dict]:
    target_year = _parse_year(cand.get("year"))
    en = cand.get("en") or ""
    ru = cand.get("ru") or ""

    if en:
        item = _query_anilist_one(en, target_year)
        if item:
            return item

    if ru:
        search_q = ru
        if is_mostly_russian(ru):
            resolved = None
            if _shiki_allowed():
                try:
                    rs = get_session().get(
                        f"{SHIKI_BASE}/api/animes",
                        params={"search": ru, "limit": 1},
                        headers=SHIKI_HEADERS,
                        timeout=1.8,
                    )
                    if rs.status_code == 200 and rs.json():
                        _shiki_ok()
                        resolved = rs.json()[0].get("name")
                except Exception as e:
                    _shiki_fail(e)
            search_q = resolved or translate_text(ru, "ru", "en", 120)
        return _query_anilist_one(search_q, target_year)

    return None


def resolve_candidates(
    candidates: List[Dict[str, str]],
    category: str,
    g_region: str = "ru",
) -> List[dict]:
    if not candidates:
        return []

    def _worker(cand: Dict[str, str]) -> Optional[dict]:
        if category == "game":
            return _resolve_steam_one(cand, region=g_region)
        if category == "anime":
            return _resolve_anime_one(cand)
        return _resolve_cinema_one(cand, category)

    with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as pool:
        raw_items = list(pool.map(_worker, candidates))

    items = []
    seen = set()
    for it in raw_items:
        if it and it["id"] not in seen:
            seen.add(it["id"])
            items.append(it)

    if category == "anime" and items:
        items = enrich_anime_batch(items)

    return items
