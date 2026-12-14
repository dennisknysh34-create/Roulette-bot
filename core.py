from collections import OrderedDict, deque
import datetime
import html
import json
import os
import re
import threading
import time

import requests
from requests.adapters import HTTPAdapter

_H = "https" + "://"

TOKEN = os.environ.get("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Не найден BOT_TOKEN в переменных окружения!")

KP_API_KEY = os.environ.get("KP_API_KEY", "").strip()
TMDB_API_KEY = os.environ.get("TMDB_API_KEY", "").strip()

DATA_DIR = os.environ.get("DATA_DIR", ".")
os.makedirs(DATA_DIR, exist_ok=True)
STORAGE_FILE = os.path.join(DATA_DIR, "user_data.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}
SHIKI_HEADERS = {"User-Agent": "EveningRouletteBot/1.0"}
KP_BASE = f"{_H}" + ".".join(("kinopoiskapiunofficial", "tech"))
TMDB_BASE = f"{_H}" + ".".join(("api", "themoviedb", "org")) + "/3"
SHIKI_BASE = f"{_H}" + ".".join(("shikimori", "one"))
ANILIST_URL = f"{_H}" + ".".join(("graphql", "anilist", "co"))
_TRANSLATE_URL = f"{_H}" + ".".join(("translate", "googleapis", "com")) + "/translate_a/single"


def current_year():
    return datetime.datetime.now().year


def today_str():
    return datetime.datetime.now().strftime("%Y-%m-%d")


# ---------- Потокобезопасные HTTP-сессии ----------

_TLS = threading.local()


def get_session():
    sess = getattr(_TLS, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        sess.mount(_H, adapter)
        sess.mount("http" + "://", adapter)
        _TLS.session = sess
    return sess


# ---------- Кольцевой буфер последних ошибок для /status ----------

_ERR_LOCK = threading.Lock()
_ERRORS = deque(maxlen=15)


def log_error(source, msg):
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {source}: {str(msg)[:160]}"
    print(line, flush=True)
    with _ERR_LOCK:
        _ERRORS.append(line)


def get_recent_errors(n=5):
    with _ERR_LOCK:
        return list(_ERRORS)[-n:]


# ---------- Ограниченный TTL-кэш с LRU-вытеснением ----------

class TTLCache:
    def __init__(self, max_size=550, default_ttl=6 * 3600):
        self.max_size = max_size
        self.default_ttl = default_ttl
        self._data = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        now = time.time()
        with self._lock:
            entry = self._data.get(key)
            if not entry:
                return None
            if now >= entry[0]:
                del self._data[key]
                return None
            self._data.move_to_end(key)
            return entry[1]

    def set(self, key, value, ttl=None):
        exp = time.time() + (ttl if ttl is not None else self.default_ttl)
        with self._lock:
            self._data[key] = (exp, value)
            self._data.move_to_end(key)
            if len(self._data) > self.max_size:
                self._purge_locked()
            while len(self._data) > self.max_size:
                self._data.popitem(last=False)

    def _purge_locked(self):
        now = time.time()
        expired = [k for k, (exp, _) in self._data.items() if now >= exp]
        for k in expired:
            del self._data[k]

    def stats(self):
        with self._lock:
            self._purge_locked()
            return len(self._data), self.max_size


CACHE = TTLCache(max_size=550, default_ttl=6 * 3600)


# ---------- Потокобезопасное атомарное хранилище ----------

_STORAGE_LOCK = threading.RLock()


def _load_raw_storage():
    if os.path.exists(STORAGE_FILE):
        try:
            with open(STORAGE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception as e:
            log_error("StorageLoad", e)
    return {}


STORAGE = _load_raw_storage()


def save_storage():
    with _STORAGE_LOCK:
        tmp = f"{STORAGE_FILE}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(STORAGE, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, STORAGE_FILE)
        except Exception as e:
            log_error("StorageSave", e)


def _infer_cat(item_id):
    if item_id.startswith("game:"):
        return "game"
    if item_id.startswith("anime:"):
        return "anime"
    if item_id.startswith(("tcm:", "tct:")):
        return "cartoon"
    if item_id.startswith(("series:", "ts:")):
        return "series"
    return "movie"


def get_db(uid):
    k = str(uid)
    with _STORAGE_LOCK:
        u = STORAGE.get(k)
        if not isinstance(u, dict):
            u = {"seen": {}, "favs": [], "filters": {}}
            STORAGE[k] = u
        if isinstance(u.get("seen"), list):
            u["seen"] = {
                iid: {"title": iid, "cat": _infer_cat(iid)}
                for iid in u["seen"]
                if isinstance(iid, str)
            }
        elif not isinstance(u.get("seen"), dict):
            u["seen"] = {}

        if not isinstance(u.get("favs"), list):
            u["favs"] = []
        else:
            for f in u["favs"]:
                if isinstance(f, dict) and not f.get("cat"):
                    f["cat"] = _infer_cat(f.get("id", ""))

        if not isinstance(u.get("filters"), dict):
            u["filters"] = {}
        return u


def is_fav(uid, item_id):
    with _STORAGE_LOCK:
        db = get_db(uid)
        return any(f.get("id") == item_id for f in db["favs"])


def toggle_fav(uid, item):
    with _STORAGE_LOCK:
        db = get_db(uid)
        iid = item["id"]
        exists = any(f.get("id") == iid for f in db["favs"])
        if exists:
            db["favs"] = [f for f in db["favs"] if f.get("id") != iid]
            now_fav = False
        else:
            db["favs"].append({
                "id": iid,
                "cat": item.get("cat") or _infer_cat(iid),
                "title": item.get("title", iid),
                "url": item.get("url", ""),
            })
            now_fav = True
        save_storage()
        return now_fav


def remove_fav(uid, item_id):
    with _STORAGE_LOCK:
        db = get_db(uid)
        db["favs"] = [f for f in db["favs"] if f.get("id") != item_id]
        save_storage()


def clear_favs(uid, cat="all"):
    with _STORAGE_LOCK:
        db = get_db(uid)
        if cat == "all":
            db["favs"] = []
        else:
            db["favs"] = [f for f in db["favs"] if f.get("cat") != cat]
        save_storage()


def get_favs(uid, cat="all"):
    with _STORAGE_LOCK:
        favs = list(get_db(uid)["favs"])
        if cat == "all":
            return favs
        return [f for f in favs if f.get("cat") == cat]


def ban_item(uid, item):
    with _STORAGE_LOCK:
        db = get_db(uid)
        db["seen"][item["id"]] = {
            "title": item.get("title", item["id"]),
            "cat": item.get("cat") or _infer_cat(item["id"]),
        }
        save_storage()


def unban_item(uid, item_id):
    with _STORAGE_LOCK:
        db = get_db(uid)
        if item_id in db["seen"]:
            del db["seen"][item_id]
            save_storage()


def clear_bans(uid):
    with _STORAGE_LOCK:
        get_db(uid)["seen"] = {}
        save_storage()


def get_banned_ids(uid):
    with _STORAGE_LOCK:
        return set(get_db(uid)["seen"].keys())


def get_banned_items(uid):
    with _STORAGE_LOCK:
        seen = get_db(uid)["seen"]
        return [
            {"id": iid, "title": meta.get("title", iid), "cat": meta.get("cat", "movie")}
            for iid, meta in seen.items()
        ]


def kp_quota_inc():
    with _STORAGE_LOCK:
        meta = STORAGE.setdefault("_meta", {})
        day = today_str()
        if meta.get("kp_date") != day:
            meta["kp_date"] = day
            meta["kp_count"] = 0
        meta["kp_count"] = int(meta.get("kp_count", 0)) + 1
        save_storage()


def kp_quota_get():
    with _STORAGE_LOCK:
        meta = STORAGE.get("_meta") or {}
        if meta.get("kp_date") != today_str():
            return 0
        return int(meta.get("kp_count", 0))


# ---------- Текст и перевод ----------

def esc(text):
    return html.escape(str(text or ""))


def clean_html(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def clean_bbcode(text):
    if not text:
        return ""
    text = re.sub(r"\[spoiler[^\]]*\].*?\[/spoiler\]", "", text, flags=re.S | re.I)
    text = re.sub(r"\[/?[a-z_]+(?:=[^\]]*)?\]", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def trim(text, limit=420):
    text = clean_html(text)
    if len(text) <= limit:
        return text
    if limit <= 4:
        return text[:limit]
    cut = text[: limit - 3]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut + "..."


def is_mostly_russian(text):
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters:
        return True
    cyr = sum(1 for c in letters if "а" <= c.lower() <= "я" or c.lower() == "ё")
    return (cyr / len(letters)) >= 0.35


def translate_text(text, sl="en", tl="ru", limit=550):
    text = trim(text, limit)
    if not text:
        return ""
    if tl == "ru" and is_mostly_russian(text):
        return text
    try:
        r = get_session().get(
            _TRANSLATE_URL,
            params={"client": "gtx", "sl": sl, "tl": tl, "dt": "t", "q": text},
            timeout=4.5,
        )
        if r.status_code == 200:
            return "".join(p[0] for p in r.json()[0] if p and p[0])
    except Exception as e:
        log_error("Translate", e)
    return text


def translate_batch(words, sl="en", tl="ru"):
    clean_words = [w.strip() for w in (words or []) if w and w.strip()]
    if not clean_words:
        return []
    joined = "\n".join(clean_words)
    try:
        r = get_session().get(
            _TRANSLATE_URL,
            params={"client": "gtx", "sl": sl, "tl": tl, "dt": "t", "q": joined},
            timeout=3.0,
        )
        if r.status_code == 200:
            translated = "".join(p[0] for p in r.json()[0] if p and p[0])
            parts = [p.strip() for p in translated.split("\n") if p.strip()]
            if len(parts) == len(clean_words):
                return parts
    except Exception as e:
        log_error("TranslateBatch", e)
    return clean_words


# ---------- Общие фильтры, сетка годов и сохранение настроек ----------

def era_label(era):
    cy = current_year()
    return {
        "any": "Любые годы",
        "fresh": f"🔥 {cy - 1}–{cy}",
        "y20s": "🆕 2020–2024",
        "y10s": "2010–2019",
        "y00s": "2000–2009",
        "classic": "Классика (<2000)",
    }.get(era, "Любые годы")


def era_bounds(era):
    cy = current_year()
    return {
        "any": (1970, cy),
        "fresh": (cy - 1, cy),
        "y20s": (2020, 2024),
        "y10s": (2010, 2019),
        "y00s": (2000, 2009),
        "classic": (1950, 1999),
    }.get(era, (1970, cy))


LABELS = {
    "g_nsfw": {"safe": "🔞 Без 18+", "all": "🔞 18+: Включено"},
    "g_region": {"ru": "🇷🇺 РФ (₽)", "kz": "🌍 Все / КЗ (₸)"},
    "g_price": {
        "any": "Любая цена",
        "paid": "💰 Платные",
        "free": "🆓 Бесплатные",
        "sale": "🔥 Со скидкой",
        "u500": "💵 До 500 ₽",
        "u1500": "💵 До 1500 ₽",
    },
    "g_mode": {
        "any": "Любой режим",
        "solo": "👤 Одиночная",
        "coop": "👥 Кооператив",
        "multi": "🌐 Онлайн / Мультиплеер",
    },
    "g_sort": {"pop": "🔥 Актуальные", "new": "🆕 Новинки", "rev": "⭐ Лучшие отзывы"},
    "era": {k: era_label(k) for k in ("any", "fresh", "y20s", "y10s", "y00s", "classic")},
    "kp_sort": {
        "hits": "🔥 Хиты",
        "trend": "📈 В тренде недели",
        "top": "⭐ Топ рейтинг",
        "new": "🆕 Новинки",
        "gems": "🔍 Жемчужины",
    },
    "kp_country": {
        "any": "🌍 Любая страна",
        "ru": "🇷🇺 Россия",
        "us": "🇺🇸 США",
        "tr": "🇹🇷 Турция",
        "kr": "🇰🇷 Юж. Корея",
        "gb": "🇬🇧 Британия",
        "fr": "🇫🇷 Франция",
    },
    "m_rel": {"digital": "💿 В цифре (HD)", "any": "🌐 Любой релиз"},
    "s_type": {"TV_SERIES": "📺 Сериалы", "MINI_SERIES": "🎞 Мини-сериалы"},
    "s_status": {"any": "Любой статус", "ended": "✅ Завершён", "ongoing": "🔥 Выходит"},
    "c_type": {"movie": "🎬 Полнометражные", "tv": "📺 Мультсериалы"},
    "a_kind": {"any": "Любой формат", "tv": "📺 TV-сериал", "movie": "🎬 Полнометражка", "ova": "🎞 OVA / ONA"},
    "a_status": {"any": "Любой статус", "released": "✅ Вышедшее", "ongoing": "🔥 Онгоинг"},
    "a_sort": {"pop": "🔥 Популярное (7.5+)", "top": "⭐ Топ рейтинг (8.0+)", "new": "🆕 Свежее (7.0+)"},
}

CYCLES = {
    "g_nsfw": ["safe", "all"],
    "g_region": ["ru", "kz"],
    "g_price": ["any", "sale", "u500", "u1500", "paid", "free"],
    "g_mode": ["any", "solo", "coop", "multi"],
    "g_sort": ["pop", "new", "rev"],
    "era": ["any", "fresh", "y20s", "y10s", "y00s", "classic"],
    "kp_sort": ["hits", "trend", "top", "new", "gems"],
    "kp_country": ["any", "ru", "us", "tr", "kr", "gb", "fr"],
    "m_rel": ["digital", "any"],
    "s_type": ["TV_SERIES", "MINI_SERIES"],
    "s_status": ["any", "ended", "ongoing"],
    "c_type": ["movie", "tv"],
    "a_kind": ["any", "tv", "movie", "ova"],
    "a_status": ["any", "released", "ongoing"],
    "a_sort": ["pop", "top", "new"],
}

_ANIME_TAG_MIGRATION = {
    "t:Harem": "t:Female Harem",
    "t:Reverse Harem": "t:Male Harem",
}


def default_filters(cat):
    if cat == "game":
        return {
            "tags": ["615955"],
            "ex_tags": [],
            "g_nsfw": "safe",
            "g_region": "ru",
            "g_price": "any",
            "g_mode": "any",
            "g_sort": "pop",
        }
    if cat == "movie":
        return {
            "genres": [],
            "ex_genres": [],
            "themes": [],
            "kp_genre": None,
            "kp_country": "any",
            "era": "any",
            "m_rel": "digital",
            "kp_sort": "hits",
        }
    if cat == "series":
        return {
            "genres": [],
            "ex_genres": [],
            "themes": [],
            "kp_genre": None,
            "kp_country": "any",
            "era": "any",
            "s_type": "TV_SERIES",
            "s_status": "any",
            "kp_sort": "hits",
        }
    if cat == "cartoon":
        return {
            "genres": [],
            "ex_genres": [],
            "themes": [],
            "kp_genre": None,
            "kp_country": "any",
            "era": "any",
            "c_type": "movie",
            "m_rel": "digital",
            "s_status": "any",
            "kp_sort": "hits",
        }
    return {
        "tags": [],
        "ex_tags": [],
        "a_kind": "any",
        "a_status": "any",
        "era": "any",
        "a_sort": "pop",
    }


def load_user_filters(uid, cat):
    base = default_filters(cat)
    with _STORAGE_LOCK:
        saved = get_db(uid)["filters"].get(cat)
        if isinstance(saved, dict):
            for k, v in saved.items():
                if k not in base:
                    continue
                if k in CYCLES and v not in CYCLES[k]:
                    continue
                if k in ("tags", "ex_tags", "genres", "ex_genres", "themes"):
                    if isinstance(v, list):
                        if cat == "anime" and k in ("tags", "ex_tags"):
                            migrated = []
                            for t in v:
                                nt = _ANIME_TAG_MIGRATION.get(t, t)
                                if nt not in migrated:
                                    migrated.append(nt)
                            base[k] = migrated
                        else:
                            base[k] = list(v)
                else:
                    base[k] = v
    return base


def save_user_filters(uid, cat, flt):
    with _STORAGE_LOCK:
        get_db(uid)["filters"][cat] = dict(flt)
        save_storage()


def filter_signature(cat, flt):
    norm = {}
    for k, v in sorted(flt.items()):
        norm[k] = sorted(v) if isinstance(v, list) else v
    return f"{cat}:{json.dumps(norm, sort_keys=True, ensure_ascii=False)}"
