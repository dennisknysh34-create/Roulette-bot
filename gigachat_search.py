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
    get_session,
    is_mostly_russian,
    log_error,
    translate_text,
)
from kinopoisk import _kp_genres_lower, _kp_get, make_kp_item
from tmdb import _is_animation, _tmdb_get, make_tmdb_item

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
CHAT_URL = "https://api.giga.chat/v1/chat/completions"
MODELS_URL = "https://api.giga.chat/v1/models"
SCOPE = "GIGACHAT_API_PERS"
MODEL_NAME = os.environ.get("GIGACHAT_MODEL", "GigaChat-3-Ultra").strip() or "GigaChat-3-Ultra"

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


def _get_credentials(required: bool = True) -> str:
    creds = os.environ.get("GIGACHAT_CREDENTIALS", "").strip()
    if creds.lower().startswith("basic "):
        creds = creds[6:].strip()
    if required and not creds:
        raise RuntimeError("Не задана переменная окружения GIGACHAT_CREDENTIALS")
    return creds


def has_gigachat_key() -> bool:
    return bool(_get_credentials(required=False))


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
            "Authorization": f"Basic {_get_credentials()}",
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
    if not has_gigachat_key():
        return False, "нет GIGACHAT_CREDENTIALS"
    token = _get_access_token()
    r = get_session().get(
        MODELS_URL,
        headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
        timeout=5,
        verify=False,
    )
    return r.status_code == 200, f"HTTP {r.status_code} ({MODEL_NAME})"


def _extract_json_list(raw_text: str) -> List[Dict[str, str]]:
    if not raw_text:
        return []

    cleaned = raw_text.strip()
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
                return []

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


def _call_gigachat(category_label: str, description: str) -> List[Dict[str, str]]:
    system_prompt = (
        f"Ты эксперт по каталогу медиа. Пользователь описывает {category_label} по обрывкам памяти "
        "(сюжет, сцены, актёры, режиссёр, сеттинг, механики или детали). "
        "Вспомни от 1 до 5 реально существующих вариантов, от наиболее точного к менее вероятным. "
        "Обязательно учитывай конкретные якоря вроде имён актёров, персонажей или редких деталей. "
        "Если не уверен на 100%, всё равно предложи самые вероятные реальные совпадения, "
        "но не выдумывай несуществующие названия. "
        "Ответь СТРОГО валидным JSON-массивом без пояснений вне JSON и без markdown-разметки:\n"
        '[{"clue": "краткая связка фактов до 10 слов, почему это подходит", "ru": "Название на русском", "en": "Original or English title", "year": "YYYY"}]\n'
        "Поле clue заполняй первым, чтобы проверить совпадение фактов до выбора названия. "
        "Если запрос вообще не относится к поиску медиа, верни []."
    )

    payload = {
        "model": MODEL_NAME,
        "temperature": 0.3,
        "max_tokens": 600,
        "messages": [
            {"role": "system", "content": system_prompt},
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
                return []

            choice = choices[0]
            if choice.get("finish_reason") == "blacklist":
                return []

            content = choice.get("message", {}).get("content", "")
            return _extract_json_list(content)

    return []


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

    try:
        items = _call_gigachat(category_label, cleaned)
    except requests.Timeout:
        log_error("GigaChat", "Timeout")
        return [], "Сервис не ответил вовремя. Попробуй ещё раз."
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else 0
        body = (e.response.text[:120] if e.response is not None else "")
        log_error("GigaChat", f"HTTP {status}: {body}")
        if status == 429:
            return [], "Слишком много запросов. Попробуй через пару секунд."
        return [], "Ошибка внешнего сервиса поиска."
    except Exception as e:
        log_error("GigaChat", e)
        return [], "Не удалось выполнить поиск."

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
                    "[https://store.steampowered.com/api/storesearch/](https://store.steampowered.com/api/storesearch/)",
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
        "url": f"[https://store.steampowered.com/app/](https://store.steampowered.com/app/){appid}/",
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
    best_rank = (-1, -1.0)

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
                year_ok = 1 if (target_year and y and
