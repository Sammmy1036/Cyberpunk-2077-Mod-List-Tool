"""Nexus Mods API client (v1 REST for account, files, tracking and downloads; v2 GraphQL for search
and Browse listings).

Sign-in is OAuth 2.0 with PKCE only ("Log in with Nexus Mods" in the browser), see oauth.py.
Personal API keys are not supported.

Request discipline (Nexus API Acceptable Use Policy):
* Every request goes to the API (api.nexusmods.com). There is no website-search fallback and no
  alternative endpoint is ever tried when a request fails.
* An HTTP 429 stops all API and GraphQL requests from this app until the reset time Nexus gives
  (Retry-After or the X-RL reset headers). Every later call raises NexusRateLimited without
  touching the network, so whatever operation was running stops.
* Each GraphQL operation is a single fixed query: no retries with other query shapes.
* Results are cached. Update checks use the "updated in the last month" list (one request) to
  decide which mods need fresh details at all.

Free accounts can identify, track and check for updates. Downloading files through the API is a
Nexus Premium feature; free users use "Mod Manager Download" on the site (nxm:// links).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time

import requests
import requests.auth
from urllib.parse import urlparse

from . import APP_NAME, APP_VERSION, oauth
from .nexus_health import NexusServiceError, diagnose, health, host_of

API = "https://api.nexusmods.com/v1"
GRAPHQL = "https://api.nexusmods.com/v2/graphql"
GAME = "cyberpunk2077"
API_HOSTS = {"api.nexusmods.com"}   # the only hosts that ever receive the user's credentials
DEFAULT_RATE_BLOCK = 15 * 60        # pause after a 429 that carries no reset time
MAX_RATE_BLOCK = 25 * 3600


class NexusError(Exception):
    pass


class NexusRateLimited(NexusError):
    """Nexus returned HTTP 429 (or the quota is used up). Callers must stop the operation."""

    def __init__(self, until: float):
        self.until = until
        mins = max(1, round((until - time.time()) / 60))
        when = f"about {mins} minute{'s' if mins != 1 else ''}" if mins < 90 else f"about {round(mins / 60)} hours"
        super().__init__(f"Nexus API rate limit reached. Nexus requests are paused for {when}.")


# One pause shared by every client in the process, so signing in again doesn't bypass it.
_rate_block = {"until": 0.0}


def rate_limited_until() -> float:
    return _rate_block["until"] if _rate_block["until"] > time.time() else 0.0


def _parse_reset(v) -> float | None:
    if not v:
        return None
    s = re.sub(r"\s+([+-]\d{2}:?\d{2})$", r"\1", str(v).strip())
    return to_timestamp(s)


def _block_until(headers) -> float:
    now = time.time()
    ra = (headers.get("Retry-After") or "").strip()
    until = None
    if ra.isdigit():
        until = now + int(ra)
    elif headers.get("X-RL-Daily-Remaining") == "0" and headers.get("X-RL-Hourly-Remaining") in ("0", None):
        until = _parse_reset(headers.get("X-RL-Hourly-Reset")) or _parse_reset(headers.get("X-RL-Daily-Reset"))
    else:
        until = _parse_reset(headers.get("X-RL-Hourly-Reset"))
    if not until or until <= now:
        until = now + DEFAULT_RATE_BLOCK
    return min(until, now + MAX_RATE_BLOCK)


# Identifies the app on every request, as the Nexus API Acceptable Use Policy asks. Requests to
# hosts other than the API (file previews, downloads) get these but never the sign-in.
APP_HEADERS = {
    "Application-Name": APP_NAME,
    "Application-Version": APP_VERSION,
    "User-Agent": f"{APP_NAME.replace(' ', '')}/{APP_VERSION}",
}


class OAuthAuth(requests.auth.AuthBase):
    """OAuth access token as a Bearer header; refreshed shortly before it expires."""
    kind = "oauth"

    def __init__(self, store: "oauth.TokenStore"):
        self.store = store

    def __call__(self, r):
        if urlparse(r.url).hostname in API_HOSTS:
            try:
                r.headers["Authorization"] = f"Bearer {self.store.access_token()}"
            except oauth.OAuthError as e:
                raise NexusError(str(e)) from e
        return r

    def refresh(self) -> bool:
        try:
            self.store.access_token(force_refresh=True)
            return True
        except oauth.OAuthError:
            return False


# GraphQL: one fixed query per operation.
_GAME_FILTER = "gameDomainName: [{ value: $g, op: EQUALS }]"
_NAME_FIELDS = "modId name version adultContent"
_CARD_FIELDS = "modId name createdAt endorsements summary pictureUrl author version updatedAt adultContent status"
_Q_SEARCH = ("query Search($g: String!, $t: String!, $n: Int!) { mods(filter: { " + _GAME_FILTER +
             ", name: [{ value: $t, op: WILDCARD }] }, count: $n) { nodes { %s } } }")
_Q_LIST = ("query List($g: String!, $o: Int!, $n: Int!) { mods(filter: { " + _GAME_FILTER +
           " }, sort: [{ %s: { direction: DESC } }], count: $n, offset: $o) { nodes { " + _CARD_FIELDS + " } } }")


class NexusClient:
    def __init__(self, auth: OAuthAuth, cache_path: str | None = None):
        self.auth = auth
        self.include_adult = False   # adult mods in search results; follows the user's setting
        self.session = requests.Session()
        self.session.auth = auth
        self.session.headers.update({**APP_HEADERS, "Accept": "application/json"})
        self.rate = {"daily": None, "hourly": None}
        self.requests_made = 0       # API + GraphQL requests this session (shown in logs/tests)
        self.cache_path = cache_path
        self._cache_lock = threading.Lock()
        self._cache = self._load_cache()

    # -- plumbing ---------------------------------------------------------------
    def _load_cache(self) -> dict:
        if self.cache_path and os.path.exists(self.cache_path):
            try:
                with open(self.cache_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                pass
        return {}

    def _save_cache(self) -> None:
        if not self.cache_path:
            return
        with self._cache_lock:
            tmp = self.cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._cache, f)
            os.replace(tmp, self.cache_path)

    @staticmethod
    def _check_block() -> None:
        until = rate_limited_until()
        if until:
            raise NexusRateLimited(until)

    def _rate_limited(self, headers) -> None:
        until = _block_until(headers)
        _rate_block["until"] = max(_rate_block["until"], until)
        raise NexusRateLimited(_rate_block["until"])

    def _note_rate(self, headers) -> None:
        for hdr, key in (("X-RL-Daily-Remaining", "daily"), ("X-RL-Hourly-Remaining", "hourly")):
            if hdr in headers:
                try:
                    self.rate[key] = int(headers[hdr])
                except ValueError:
                    pass
        # quota used up: pause now instead of spending a request on a certain 429
        if self.rate["daily"] == 0 and self.rate["hourly"] == 0:
            until = _parse_reset(headers.get("X-RL-Hourly-Reset")) or time.time() + DEFAULT_RATE_BLOCK
            _rate_block["until"] = max(_rate_block["until"], min(until, time.time() + MAX_RATE_BLOCK))

    def _send(self, method: str, url: str, _retry: bool = True, **kw):
        """One request to the Nexus API host, with the shared 429 / 401 / 5xx handling."""
        self._check_block()
        self.requests_made += 1
        try:
            r = self.session.request(method, url, **kw)
        except requests.RequestException as e:
            d = diagnose(url, e, what="The Nexus Mods API")
            health.record_failure(d)
            raise NexusError(d["message"]) from e
        if r.status_code == 429:
            self._rate_limited(r.headers)
        if r.status_code >= 500:
            d = diagnose(url, status=r.status_code, what="The Nexus Mods API")
            health.record_failure(d)
            raise NexusError(d["message"])
        health.record_success(host_of(url))
        self._note_rate(r.headers)
        if r.status_code == 401:
            if _retry and self.auth.refresh():   # access token expired early: refresh once and retry
                return self._send(method, url, _retry=False, **kw)
            raise NexusError("Nexus rejected your sign-in. Log in again.")
        return r

    def _req(self, method: str, path: str, **kw):
        r = self._send(method, API + path, timeout=20, **kw)
        if r.status_code == 403:
            raise NexusError("Nexus refused this request (Premium may be required).")
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise NexusError(f"Nexus API error {r.status_code}: {r.text[:200]}")
        if not r.content:
            return {}
        try:
            return r.json()
        except ValueError:
            return {}

    def _gql(self, query: str, variables: dict, timeout: int = 25) -> dict:
        """A single GraphQL request. Errors raise; nothing is retried with another query."""
        r = self._send("POST", GRAPHQL, json={"query": query, "variables": variables}, timeout=timeout)
        try:
            body = r.json()
        except ValueError:
            raise NexusError(f"Nexus returned an unreadable response (HTTP {r.status_code}).")
        if r.status_code >= 400 or body.get("errors"):
            msg = ((body.get("errors") or [{}])[0] or {}).get("message") or f"HTTP {r.status_code}"
            raise NexusError(f"Nexus search failed: {msg}")
        return body.get("data") or {}

    def _cached(self, key: str, ttl: int, fetch, since: float | None = None):
        """Cached value younger than ttl (and, with since, fetched after that time)."""
        now = time.time()
        with self._cache_lock:
            hit = self._cache.get(key)
        if hit and now - hit["t"] < ttl and (since is None or hit["t"] >= since):
            return hit["v"]
        val = fetch()
        with self._cache_lock:
            self._cache[key] = {"t": now, "v": val}
        self._save_cache()
        return val

    def has_cached(self, key: str) -> bool:
        with self._cache_lock:
            return key in self._cache

    # -- endpoints ------------------------------------------------------------
    def validate(self) -> dict:
        self._check_block()
        try:
            return oauth.userinfo({"access_token": self.auth.store.access_token()})
        except oauth.OAuthError as e:
            raise NexusError(str(e)) from e

    def mod(self, mod_id: int, ttl: int = 3600, since: float | None = None) -> dict | None:
        return self._cached(f"mod:{mod_id}", ttl, lambda: self._req("GET", f"/games/{GAME}/mods/{mod_id}.json"),
                            since)

    def files(self, mod_id: int, ttl: int = 3600, since: float | None = None) -> dict | None:
        return self._cached(f"files:{mod_id}", ttl,
                            lambda: self._req("GET", f"/games/{GAME}/mods/{mod_id}/files.json"), since)

    def md5_search(self, md5: str) -> list:
        return self._cached(f"md5:{md5}", 30 * 86400,
                            lambda: self._req("GET", f"/games/{GAME}/mods/md5_search/{md5}.json") or [])

    TRACKED_TTL = 600

    def tracked(self, fresh: bool = False) -> list[dict]:
        """Tracked mods. Cached in memory for a few minutes so opening the Nexus page
        repeatedly doesn't spend a request each time; track/untrack keep it current."""
        now = time.time()
        hit = getattr(self, "_tracked_cache", None)
        if not fresh and hit and now - hit[0] < self.TRACKED_TTL:
            return [dict(d) for d in hit[1]]
        data = self._req("GET", "/user/tracked_mods.json") or []
        out = [d for d in data if d.get("domain_name") == GAME]
        self._tracked_cache = (now, out)
        return [dict(d) for d in out]

    def _tracked_edit(self, mod_id: int, add: bool) -> None:
        hit = getattr(self, "_tracked_cache", None)
        if hit:
            rows = [d for d in hit[1] if d.get("mod_id") != mod_id]
            if add:
                rows.append({"mod_id": mod_id, "domain_name": GAME})
            self._tracked_cache = (hit[0], rows)

    def track(self, mod_id: int) -> None:
        self._req("POST", "/user/tracked_mods.json", params={"domain_name": GAME}, data={"mod_id": mod_id})
        self._tracked_edit(mod_id, True)

    def untrack(self, mod_id: int) -> None:
        self._req("DELETE", "/user/tracked_mods.json", params={"domain_name": GAME}, data={"mod_id": mod_id})
        self._tracked_edit(mod_id, False)

    UPDATED_TTL = 900

    def updated(self, period: str = "1m") -> list[dict]:
        """Mods with any activity in the period: [{mod_id, latest_file_update, latest_mod_activity}]."""
        return self._cached(f"updated:{period}", self.UPDATED_TTL,
                            lambda: self._req("GET", f"/games/{GAME}/mods/updated.json", params={"period": period}) or [])

    def download_links(self, mod_id: int, file_id: int, key: str | None = None,
                       expires: int | None = None) -> list[dict]:
        """Premium: no key needed. Free accounts: key/expires from an nxm:// link."""
        params = {"key": key, "expires": expires} if key else None
        data = self._req("GET", f"/games/{GAME}/mods/{mod_id}/files/{file_id}/download_link.json", params=params)
        return data or []

    def file_info(self, mod_id: int, file_id: int) -> dict | None:
        for f in (self.files(mod_id) or {}).get("files", []):
            if f.get("file_id") == file_id:
                return f
        return None

    # -- GraphQL ----------------------------------------------------------------
    SEARCH_TTL = 86400

    def search(self, term: str, count: int = 20, cards: bool = False) -> list[dict]:
        """Name search (one GraphQL request, cached for a day). cards=True returns Browse card fields."""
        term = (term or "").strip()
        if not term:
            return []
        fields = _CARD_FIELDS if cards else _NAME_FIELDS

        def fetch():
            data = self._gql(_Q_SEARCH % fields, {"g": GAME, "t": f"*{term}*", "n": count})
            nodes = ((data.get("mods") or {}).get("nodes")) or []
            if cards:
                return [_gql_card(n) for n in nodes if n.get("modId")]
            return [{"mod_id": n.get("modId"), "name": n.get("name"), "version": n.get("version"),
                     "contains_adult_content": bool(n.get("adultContent"))} for n in nodes if n.get("modId")]
        rows = self._cached(f"search:{'c' if cards else 'n'}:{count}:{term.lower()}", self.SEARCH_TTL, fetch)
        if not self.include_adult:
            rows = [r for r in rows if not r.get("contains_adult_content")]
        return rows

    LIST_TTL = 900

    def listing(self, field: str, offset: int, count: int) -> list[dict]:
        """Browse cards newest-first by createdAt/updatedAt (one GraphQL request per page)."""
        if field not in ("createdAt", "updatedAt"):
            raise NexusError("Unknown list.")

        def fetch():
            data = self._gql(_Q_LIST % field, {"g": GAME, "o": offset, "n": count})
            return [_gql_card(n) for n in ((data.get("mods") or {}).get("nodes") or []) if n.get("modId")]
        return self._cached(f"list:{field}:{offset}:{count}", self.LIST_TTL, fetch)

    TRENDING_TTL = 3 * 3600
    TRENDING_PAGES = 3

    def trending(self, days: int = 7, page_size: int = 100) -> list[dict]:
        """Mods *published* in the last ``days`` days, ranked by endorsements. Built from the
        newest-first listing (at most TRENDING_PAGES requests), cached for 3 hours.
        Each item: {mod_id, endorsements, created, card}."""
        def fetch():
            since = time.time() - days * 86400
            out = {}
            for page in range(self.TRENDING_PAGES):
                data = self._gql(_Q_LIST % "createdAt", {"g": GAME, "o": page * page_size, "n": page_size})
                nodes = (data.get("mods") or {}).get("nodes") or []
                oldest = None
                for n in nodes:
                    created = to_timestamp(n.get("createdAt"))
                    if created is None:
                        continue
                    oldest = created if oldest is None else min(oldest, created)
                    if created >= since and n.get("modId"):
                        out[n["modId"]] = {"mod_id": n["modId"], "endorsements": n.get("endorsements") or 0,
                                           "created": created, "card": _gql_card(n)}
                if len(nodes) < page_size or oldest is None or oldest < since:
                    break
            return sorted(out.values(), key=lambda x: (-x["endorsements"], -x["created"]))
        return self._cached(f"trending:{days}", self.TRENDING_TTL, fetch)

    def content_preview(self, url: str) -> list[tuple[str, int | None]]:
        """File list of an uploaded archive from Nexus's content preview (CDN, no API quota)."""
        def fetch():
            try:
                r = requests.get(url, headers=APP_HEADERS, timeout=20)
                if r.status_code != 200:
                    return []
                tree = r.json()
            except (requests.RequestException, ValueError):
                return []
            out = []

            def walk(node):
                for ch in node.get("children", []) or []:
                    if ch.get("type") == "directory" or ch.get("children"):
                        walk(ch)
                    else:
                        out.append([ch.get("path") or ch.get("name") or "", parse_size(ch.get("size"))])
            walk(tree if isinstance(tree, dict) else {"children": tree})
            return out
        return [tuple(x) for x in self._cached(f"preview:{url}", 90 * 86400, fetch)]

    def estimate_installed(self, mod_id: int, installed_mtime: float, ttl: int = 3600,
                           since: float | None = None) -> dict | None:
        """Guess which file version is installed from file timestamps.

        Archives keep their files' modification times, so installed files are
        dated at or slightly before the upload they came from. Pick the newest
        upload that isn't more than a day older than the newest installed file.
        """
        if not installed_mtime:
            return None
        files = [f for f in (self.files(mod_id, ttl=ttl, since=since) or {}).get("files", [])
                 if f.get("category_name") in ("MAIN", "UPDATE", "OLD_VERSION") and f.get("uploaded_timestamp")]
        if not files:
            return None
        files.sort(key=lambda f: f["uploaded_timestamp"])
        candidates = [f for f in files if f["uploaded_timestamp"] <= installed_mtime + 86400 * 2]
        # files modified before upload by more than ~180 days are probably re-saved/untrustworthy
        pick = candidates[-1] if candidates else None
        if pick and installed_mtime - pick["uploaded_timestamp"] > 400 * 86400:
            return None
        return pick

    def latest_main_file(self, mod_id: int) -> dict | None:
        data = self.files(mod_id) or {}
        files = data.get("files", [])
        main = [f for f in files if f.get("category_name") == "MAIN"] or \
               [f for f in files if f.get("category_name") not in ("OLD_VERSION", "ARCHIVED", "DELETED")]
        return max(main, key=lambda f: f.get("uploaded_timestamp", 0)) if main else None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def to_timestamp(v) -> float | None:
    """GraphQL dates come as ISO strings (or occasionally epoch numbers)."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v / 1000 if v > 1e11 else v)
    s = str(v).strip()
    if s.isdigit():
        return to_timestamp(int(s))
    from datetime import datetime, timezone
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _gql_card(n: dict) -> dict:
    """GraphQL mod node -> the v1 field names the Browse cards use."""
    author = n.get("author")
    if isinstance(author, dict):
        author = author.get("name")
    upd = to_timestamp(n.get("updatedAt"))
    return {"mod_id": n.get("modId"), "name": n.get("name"), "summary": n.get("summary"),
            "picture_url": n.get("pictureUrl"), "author": author, "version": n.get("version"),
            "endorsement_count": n.get("endorsements"), "updated_timestamp": int(upd) if upd else None,
            "contains_adult_content": bool(n.get("adultContent")),
            "status": (str(n.get("status")).lower() if n.get("status") else None)}


def parse_size(v) -> int | None:
    """'8.86 kB' / '12.3 MB' / 12345 -> bytes."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.match(r"\s*([\d.,]+)\s*([kKmMgG]?i?[bB])?", str(v))
    if not m:
        return None
    num = float(m.group(1).replace(",", ""))
    unit = (m.group(2) or "b").lower()[0]
    return int(num * {"b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[unit])


def parse_nxm(url: str) -> dict | None:
    """nxm://cyberpunk2077/mods/4198/files/123456?key=..&expires=..&user_id=.."""
    from urllib.parse import parse_qs, urlparse
    try:
        u = urlparse(url)
    except ValueError:
        return None
    if u.scheme.lower() != "nxm":
        return None
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 4 or parts[0] != "mods" or parts[2] != "files":
        return None
    q = parse_qs(u.query)
    try:
        return {"game": u.netloc.lower(), "mod_id": int(parts[1]), "file_id": int(parts[3]),
                "key": (q.get("key") or [None])[0], "expires": int((q.get("expires") or [0])[0]) or None,
                "user_id": (q.get("user_id") or [None])[0]}
    except ValueError:
        return None


def mod_url(mod_id: int, tab: str | None = None) -> str:
    return f"https://www.nexusmods.com/{GAME}/mods/{mod_id}" + (f"?tab={tab}" if tab else "")


def parse_mod_id(text: str) -> int | None:
    text = (text or "").strip()
    m = re.search(r"nexusmods\.com/(?:games/)?cyberpunk2077/mods/(\d+)", text, re.I)
    if m:
        return int(m.group(1))
    return int(text) if text.isdigit() else None


def _vtuple(v: str) -> tuple:
    parts = re.findall(r"\d+|[a-zA-Z]+", (v or "").lstrip("vV"))
    return tuple((0, int(p)) if p.isdigit() else (-1, p.lower()) for p in parts)


def version_newer(latest: str | None, installed: str | None) -> bool | None:
    """True if latest > installed, False if not, None if unknown."""
    if not latest or not installed:
        return None
    a, b = _vtuple(latest), _vtuple(installed)
    if not a or not b:
        return None if latest.strip() == installed.strip() else True
    # pad numerically so 1.2 == 1.2.0
    n = max(len(a), len(b))
    a += ((0, 0),) * (n - len(a))
    b += ((0, 0),) * (n - len(b))
    return a > b


CURRENT_CATEGORIES = ("MAIN", "UPDATE", "OPTIONAL", "MISCELLANEOUS")


def _same_version(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return version_newer(a, b) is False and version_newer(b, a) is False


def installed_file_status(files_data: dict | None, version: str | None = None, file_id: int | None = None,
                          uploaded: int | None = None) -> dict | None:
    """Is an installed Nexus *file* still current?

    The mod page's version is usually the main file's. Optional files often carry their
    own, lower, version numbers, so comparing them with the page version reports an
    update that doesn't exist. Instead look at the mod's file list:

    * known file (file_id or upload timestamp from the download name): outdated only if
      Nexus lists a newer file replacing it, or moved it to Old versions/Archived;
    * only the version known: current if any file in Main/Update/Optional/Misc has
      that version.

    Returns {"current": bool, "latest": version|None, "file_id": replacement|None} or None
    when the file list doesn't settle it."""
    if not files_data:
        return None
    files = files_data.get("files") or []
    by_id = {f.get("file_id"): f for f in files if f.get("file_id")}
    if not file_id and uploaded:
        file_id = next((f["file_id"] for f in files if f.get("file_id") and f.get("uploaded_timestamp") == uploaded), None)
    if file_id and file_id in by_id:
        nxt = {u.get("old_file_id"): u.get("new_file_id") for u in files_data.get("file_updates") or []}
        cur, seen = file_id, set()
        while cur in nxt and cur not in seen and nxt[cur] in by_id:
            seen.add(cur)
            cur = nxt[cur]
        if cur != file_id:
            f = by_id[cur]
            return {"current": False, "latest": f.get("version"), "file_id": cur}
        if by_id[file_id].get("category_name") in CURRENT_CATEGORIES:
            return {"current": True, "latest": by_id[file_id].get("version"), "file_id": None}
        return {"current": False, "latest": None, "file_id": None}
    if version:
        for f in files:
            if f.get("category_name") in CURRENT_CATEGORIES and _same_version(f.get("version"), version):
                return {"current": True, "latest": f.get("version"), "file_id": None}
    return None


def md5_file(path: str, cache: dict | None = None) -> str:
    st = os.stat(path)
    key = f"{path}|{st.st_size}|{st.st_mtime_ns}"
    if cache is not None and key in cache:
        return cache[key]
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if cache is not None:
        cache[key] = digest
    return digest


def download_any(links: list[dict], dest: str, progress=None, cancelled=lambda: False) -> str:
    """Download from the first mirror that works. Nexus returns several CDN mirrors per file;
    a single dead node shouldn't fail the whole update. Raises NexusServiceError with a
    diagnosis (Nexus's side vs. the user's) when every mirror fails."""
    tried, last = [], None
    for link in links:
        url = link.get("URI") or ""
        if not url:
            continue
        try:
            download(url, dest, progress, cancelled)
            health.record_success(host_of(url))
            return dest
        except InterruptedError:
            raise
        except requests.HTTPError as e:
            last = (url, e, e.response.status_code if e.response is not None else None)
        except requests.RequestException as e:
            last = (url, e, None)
        tried.append(link.get("short_name") or link.get("name") or host_of(url))
    if last is None:
        raise RuntimeError("Nexus returned no download link.")
    url, exc, status = last
    if status is not None and status < 500:
        raise RuntimeError(f"Nexus refused the download (HTTP {status}). Open the mod page and download it there.")
    d = diagnose(url, exc, status, what="Nexus's download servers", plural=True)
    if len(tried) > 1:
        d["message"] += f" (Tried {len(tried)} mirrors: {', '.join(tried)}.)"
    d["mirrors"] = tried
    health.record_failure(d)
    raise NexusServiceError(d) from exc


def download(url: str, dest: str, progress=None, cancelled=lambda: False) -> str:
    with requests.get(url, stream=True, timeout=60, headers=APP_HEADERS) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length", 0))
        done = 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1024 * 1024):
                if cancelled():
                    raise InterruptedError
                f.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(done / total, f"{done / 1e6:.1f} / {total / 1e6:.1f} MB")
    return dest
