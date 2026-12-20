"""OAuth (PKCE) sign-in and how credentials are attached to requests. Run: python -m pytest tests -q"""
import base64
import hashlib
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cp77mlt import nexus, oauth  # noqa: E402


@pytest.fixture
def client_id(monkeypatch):
    monkeypatch.setattr(oauth, "CLIENT_ID", "cp77mlt_test")
    return "cp77mlt_test"


def test_pkce_challenge_is_s256_of_verifier():
    verifier, challenge = oauth.make_pkce()
    assert 43 <= len(verifier) <= 128
    want = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == want


def test_authorize_url_has_pkce_and_loopback_redirect(client_id):
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(oauth.authorize_url("abc", "st8")).query))
    assert q["client_id"] == client_id and q["response_type"] == "code"
    assert q["code_challenge"] == "abc" and q["code_challenge_method"] == "S256" and q["state"] == "st8"
    assert q["redirect_uri"] == "http://127.0.0.1:51920/callback"


def test_login_not_configured_raises(monkeypatch):
    monkeypatch.setattr(oauth, "CLIENT_ID", None)
    with pytest.raises(oauth.OAuthError):
        oauth.login(lambda url: None)


def _fake_browser(state_override=None, error=None):
    """Acts as the browser: reads the authorize URL and calls the loopback redirect."""
    seen = {}

    def open_browser(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        seen.update(q)
        params = {"state": state_override or q["state"]}
        params.update({"error": error} if error else {"code": "the-code"})

        def hit():
            time.sleep(0.2)
            urllib.request.urlopen(q["redirect_uri"] + "?" + urllib.parse.urlencode(params), timeout=5).read()
        threading.Thread(target=hit, daemon=True).start()
    return open_browser, seen


def test_login_exchanges_code_with_verifier(client_id, monkeypatch):
    sent = {}

    def fake_exchange(code, verifier):
        sent.update(code=code, verifier=verifier)
        return {"access_token": "AT", "refresh_token": "RT", "expires_at": time.time() + 3600}
    monkeypatch.setattr(oauth, "exchange_code", fake_exchange)
    open_browser, seen = _fake_browser()
    tok = oauth.login(open_browser, timeout=10)
    assert tok["access_token"] == "AT"
    assert sent["code"] == "the-code"
    want = base64.urlsafe_b64encode(hashlib.sha256(sent["verifier"].encode()).digest()).rstrip(b"=").decode()
    assert seen["code_challenge"] == want


def test_login_rejects_wrong_state(client_id, monkeypatch):
    monkeypatch.setattr(oauth, "exchange_code", lambda c, v: pytest.fail("must not exchange"))
    open_browser, _ = _fake_browser(state_override="forged")
    with pytest.raises(oauth.OAuthError):   # the forged reply is ignored, so the wait times out
        oauth.login(open_browser, timeout=2)


def test_login_reports_denied(client_id):
    open_browser, _ = _fake_browser(error="access_denied")
    with pytest.raises(oauth.OAuthError, match="access_denied"):
        oauth.login(open_browser, timeout=10)


def test_token_store_refreshes_before_expiry(monkeypatch):
    saved = []
    monkeypatch.setattr(oauth, "refresh", lambda t: {"access_token": "new", "refresh_token": "RT2",
                                                     "expires_at": time.time() + 3600})
    store = oauth.TokenStore({"access_token": "old", "refresh_token": "RT", "expires_at": time.time() + 30},
                             on_change=saved.append)
    assert store.access_token() == "new"
    assert saved and saved[0]["refresh_token"] == "RT2"
    assert store.access_token() == "new" and len(saved) == 1   # still valid: no second refresh


def _prepared(auth, url):
    return auth(requests.Request("GET", url).prepare())


def _store():
    return oauth.TokenStore({"access_token": "AT", "refresh_token": "RT", "expires_at": time.time() + 3600})


def test_credentials_only_go_to_the_api_host():
    auth = nexus.OAuthAuth(_store())
    assert "Authorization" in _prepared(auth, "https://api.nexusmods.com/v1/users/validate.json").headers
    for other in ("https://file-metadata.nexusmods.com/x",
                  "https://cf-files.nexus-cdn.com/f.zip", "https://api.nexusmods.com.evil.example/"):
        assert "Authorization" not in _prepared(auth, other).headers
    assert _prepared(auth, "https://api.nexusmods.com/v2/graphql").headers["Authorization"] == "Bearer AT"


class _Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body, self.headers = status, body or {}, {}
        self.content = b"{}" if body is not None else b""
        self.text = ""

    def json(self):
        return self._body


def test_401_refreshes_token_once_and_retries(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(oauth, "refresh", lambda t: {"access_token": "fresh", "refresh_token": "RT",
                                                     "expires_at": time.time() + 3600})
    store = oauth.TokenStore({"access_token": "stale", "refresh_token": "RT", "expires_at": time.time() + 3600})
    c = nexus.NexusClient(nexus.OAuthAuth(store), str(tmp_path / "c.json"))

    def fake_request(method, url, **kw):
        calls.append(store.token["access_token"])
        return _Resp(401) if len(calls) == 1 else _Resp(200, {"name": "Sam"})
    monkeypatch.setattr(c.session, "request", fake_request)
    assert c._req("GET", "/users/validate.json") == {"name": "Sam"}
    assert calls == ["stale", "fresh"]


def test_client_sends_app_headers(tmp_path):
    c = nexus.NexusClient(nexus.OAuthAuth(_store()), str(tmp_path / "c.json"))
    assert c.session.headers["Application-Name"] == "Cyberpunk 2077 Mod List Tool"
    assert c.session.headers["Application-Version"]
    assert "Authorization" not in c.session.headers   # added per request, only for the API host
    assert not hasattr(c, "catalog")              # no bulk mod-list download


# ---------------------------------------------------------------- app-level behaviour
@pytest.fixture
def fake_dpapi(monkeypatch):
    """Stand-in for Windows DPAPI so the secure-storage paths run on any OS."""
    from cp77mlt import secure
    monkeypatch.setattr(secure, "_encrypt", lambda raw: b"ENC" + raw[::-1])
    monkeypatch.setattr(secure, "_decrypt", lambda blob: blob[3:][::-1])
    return secure


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "cfg"))
    from cp77mlt.api import Api
    from cp77mlt.config import Config
    return Api(Config(str(tmp_path / "s.json")))


def _no_network(monkeypatch):
    hits = []

    def boom(*a, **k):
        hits.append(a)
        raise AssertionError("network request at launch")
    monkeypatch.setattr(requests.Session, "request", boom)
    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(requests, "post", boom)
    return hits


def test_launch_makes_no_nexus_requests(api, monkeypatch, client_id, fake_dpapi):
    import json as _json
    from cp77mlt import secure
    api._cfg.update({"nexus_oauth": secure.protect(_json.dumps({"access_token": "AT", "refresh_token": "RT",
                                                                  "expires_at": time.time() + 3600})),
                     "nexus_user": {"name": "Sam", "is_premium": True}})
    hits = _no_network(monkeypatch)
    boot = api.bootstrap()
    assert boot["nexus"]["user"]["name"] == "Sam" and boot["nexus"]["oauth"] is True
    assert "key_login" not in boot["nexus"] and "api_key_page" not in boot["nexus"]
    assert api._nexus is not None and api._nexus.auth.kind == "oauth"
    assert "nexus_oauth" not in boot["settings"] and "nexus_api_key" not in boot["settings"]
    assert hits == []


def test_personal_api_keys_are_gone(api):
    assert not hasattr(api, "nexus_login_key")
    assert not hasattr(nexus, "KeyAuth") and not hasattr(nexus, "API_KEY_PAGE")
    from cp77mlt.config import DEFAULTS
    assert "nexus_api_key" not in DEFAULTS


def test_old_api_key_and_auto_check_settings_are_removed(tmp_path):
    import json as _json
    from cp77mlt.config import Config
    p = tmp_path / "s.json"
    p.write_text(_json.dumps({"nexus_api_key": "b64:a2V5", "nexus_check_on_start": True, "migrated_from_registry": True}))
    Config(str(p))
    stored = _json.loads(p.read_text())
    assert "nexus_api_key" not in stored and "nexus_check_on_start" not in stored


def test_no_login_without_oauth_client(api, monkeypatch):
    monkeypatch.setattr(oauth, "CLIENT_ID", "")
    r = api.nexus_oauth_login()
    assert r["ok"] is False


def test_account_checked_once_when_nexus_page_opens(api, monkeypatch):
    class C:
        rate = {}
        n = 0

        def validate(self):
            C.n += 1
            return {"name": "Sam"}
    api._nexus = C()
    monkeypatch.setattr(nexus.health, "refresh_async", lambda: None)
    assert api.nexus_status()["user"]["name"] == "Sam"
    api.nexus_status()
    assert C.n == 1


def test_name_lookups_are_per_id_and_capped(api):
    asked = []

    class C:
        def mod(self, mid, ttl=0, since=None):
            asked.append(mid)
            return {"name": f"Mod {mid}"}
    api._learn_names([{"mod_id": 1, "name": "Known"}])
    api._lookup_names(C(), set(range(1, 400)))
    assert 1 not in asked and len(asked) == api.NAME_LOOKUP_LIMIT
    assert api._names().search("Mod 5")[0]["mod_id"] == 5


# ---------------------------------------------------------------- secure storage (no base64 fallback)
def test_secure_storage_never_falls_back_to_base64(monkeypatch):
    from cp77mlt import secure

    def fail(raw):
        raise OSError("DPAPI call failed")
    monkeypatch.setattr(secure, "_encrypt", fail)
    with pytest.raises(secure.SecureStorageError):
        secure.protect("token")
    assert secure.unprotect("b64:" + base64.b64encode(b"token").decode()) == ""   # old fallback values ignored


def test_secure_storage_roundtrip(fake_dpapi):
    stored = fake_dpapi.protect("token")
    assert stored.startswith("dpapi:") and "token" not in stored
    assert fake_dpapi.unprotect(stored) == "token"


def test_failed_secure_storage_keeps_sign_in_in_memory_only(api, monkeypatch, client_id):
    from cp77mlt import secure

    def fail(raw):
        raise OSError("DPAPI call failed")
    monkeypatch.setattr(secure, "_encrypt", fail)
    api._cfg.set("nexus_oauth", "dpapi:old")
    assert api._store_token({"access_token": "AT", "refresh_token": "RT", "expires_at": time.time() + 3600}) is False
    assert api._cfg.get("nexus_oauth") == ""        # nothing written, and the old value is cleared
    assert api._nexus_session_only is True


def test_old_base64_sign_in_is_discarded_at_launch(api, monkeypatch, client_id):
    api._cfg.update({"nexus_oauth": "b64:" + base64.b64encode(b'{"access_token": "AT"}').decode(),
                     "nexus_user": {"name": "Sam"}})
    _no_network(monkeypatch)
    api.bootstrap()
    assert api._nexus is None and api._cfg.get("nexus_oauth") == "" and api._cfg.get("nexus_user") is None


# ---------------------------------------------------------------- HTTP 429
class _R:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}
        self.content, self.text = b"{}", ""

    def json(self):
        return self._body


@pytest.fixture
def limited_client(tmp_path, monkeypatch):
    monkeypatch.setitem(nexus._rate_block, "until", 0.0)
    c = nexus.NexusClient(nexus.OAuthAuth(_store()), str(tmp_path / "c.json"))
    calls = []

    def request(method, url, **kw):
        calls.append(url)
        return _R(429, headers={"Retry-After": "600"})
    monkeypatch.setattr(c.session, "request", request)
    for fn in ("get", "post"):
        monkeypatch.setattr(requests, fn, lambda *a, **k: calls.append(a[0] if a else k.get("url")) or _R(200))
    return c, calls


def test_graphql_429_stops_without_trying_other_endpoints(limited_client):
    c, calls = limited_client
    with pytest.raises(nexus.NexusRateLimited):
        c.search("appearance menu")
    assert calls == [nexus.GRAPHQL]                  # one request: no other query shape, no website search
    for op in (lambda: c.search("other"), lambda: c.trending(), lambda: c.listing("createdAt", 0, 12),
               lambda: c.mod(1), lambda: c.files(1), lambda: c.updated(), lambda: c.md5_search("x"),
               lambda: c.track(1), c.validate):
        with pytest.raises(nexus.NexusRateLimited):
            op()
    assert calls == [nexus.GRAPHQL]                  # every later call stopped before the network
    assert 590 < nexus.rate_limited_until() - time.time() <= 600


def test_rest_429_uses_reset_header(tmp_path, monkeypatch):
    monkeypatch.setitem(nexus._rate_block, "until", 0.0)
    c = nexus.NexusClient(nexus.OAuthAuth(_store()), str(tmp_path / "c.json"))
    reset = time.strftime("%Y-%m-%d %H:%M:%S +0000", time.gmtime(time.time() + 1800))
    monkeypatch.setattr(c.session, "request", lambda *a, **k: _R(429, headers={
        "X-RL-Hourly-Remaining": "0", "X-RL-Daily-Remaining": "0", "X-RL-Hourly-Reset": reset}))
    with pytest.raises(nexus.NexusRateLimited):
        c.mod(5)
    assert 1700 < nexus.rate_limited_until() - time.time() <= 1800


def test_graphql_schema_error_is_not_retried_with_other_queries(tmp_path, monkeypatch):
    monkeypatch.setitem(nexus._rate_block, "until", 0.0)
    c = nexus.NexusClient(nexus.OAuthAuth(_store()), str(tmp_path / "c.json"))
    calls = []
    monkeypatch.setattr(c.session, "request", lambda m, url, **k: calls.append(url) or _R(200, {"errors": [{"message": "bad"}]}))
    with pytest.raises(nexus.NexusError):
        c.search("x")
    assert calls == [nexus.GRAPHQL]
    assert not hasattr(c, "legacy_search") and not hasattr(c, "any_search") and not hasattr(nexus, "LEGACY_SEARCH")


def test_adult_results_filtered_unless_enabled(tmp_path, monkeypatch):
    monkeypatch.setitem(nexus._rate_block, "until", 0.0)
    c = nexus.NexusClient(nexus.OAuthAuth(_store()), str(tmp_path / "c.json"))
    nodes = [{"modId": 1, "name": "A", "adultContent": False}, {"modId": 2, "name": "B", "adultContent": True}]
    monkeypatch.setattr(c.session, "request", lambda *a, **k: _R(200, {"data": {"mods": {"nodes": nodes}}}))
    assert [r["mod_id"] for r in c.search("x")] == [1]
    c.include_adult = True
    assert [r["mod_id"] for r in c.search("x")] == [1, 2]


# ---------------------------------------------------------------- request volume
def test_update_check_only_refetches_mods_nexus_reports_changed(tmp_path, monkeypatch):
    """Unchanged mods come from cache: one 'updated' request + one per changed mod."""
    monkeypatch.setitem(nexus._rate_block, "until", 0.0)
    c = nexus.NexusClient(nexus.OAuthAuth(_store()), str(tmp_path / "c.json"))
    hits = []

    def request(method, url, **kw):
        hits.append(url)
        if url.endswith("updated.json"):
            return _R(200, [{"mod_id": 2, "latest_file_update": time.time() - 60, "latest_mod_activity": time.time() - 60}])
        return _R(200, {"name": "m", "version": "1"})
    monkeypatch.setattr(c.session, "request", request)
    old = time.time() - 3 * 86400
    c._cache.update({"mod:1": {"t": old, "v": {"version": "1"}}, "mod:2": {"t": old, "v": {"version": "1"}}})
    changed = {u["mod_id"]: u["latest_mod_activity"] for u in c.updated("1m")}
    for mid in (1, 2):
        c.mod(mid, ttl=28 * 86400, since=changed.get(mid))
    assert [h.rsplit("/", 1)[-1] for h in hits] == ["updated.json", "2.json"]
