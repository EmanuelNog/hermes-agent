"""GET /api/search — content search over the messages FTS index (TDD, tests first).

The route exists because `/api/sessions?title=` matches session titles and ids only
(`_chain_search_where`), which leaves an API client unable to look up message content — the thing a
bridging agent needs most.

The query lives in `gateway/platforms/api_server_search.py` so it can be tested without booting the
HTTP server; the handler is a thin adapter over it.
"""

import sqlite3

import pytest

from gateway.platforms.api_server_search import search_messages


@pytest.fixture()
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT);
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL);
        CREATE VIRTUAL TABLE messages_fts USING fts5(
            content, content='messages', content_rowid='id');
        """
    )
    rows = [
        (1, "sess-a", "user", "the egress proxy lives on port 3137", 1000.0),
        (2, "sess-a", "assistant", "confirmed: egress-iron listens on 3137/tcp", 1001.0),
        (3, "sess-b", "user", "unrelated note about the printer", 1002.0),
        (4, "sess-b", "assistant", "set API_SERVER_KEY=sk-live-abcdef0123456789 on the box", 1003.0),
    ]
    conn.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", rows)
    conn.executemany("INSERT INTO sessions VALUES (?,?)",
                     [("sess-a", "Egress proxy work"), ("sess-b", "Printer setup")])
    conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
    conn.commit()
    return conn


def test_hit_shape_carries_the_fields_a_client_needs(db):
    hits = search_messages(db, "egress")
    assert hits, "expected at least one hit"
    first = hits[0]
    assert set(first) == {"session_id", "message_id", "role", "timestamp", "snippet", "session_title"}
    assert first["session_id"] == "sess-a"
    assert first["session_title"] == "Egress proxy work"
    assert isinstance(first["message_id"], int)
    assert "egress" in first["snippet"].lower()


def test_role_filter(db):
    only_user = search_messages(db, "egress", roles=("user",))
    assert {h["role"] for h in only_user} == {"user"}
    both = search_messages(db, "egress", roles=("user", "assistant"))
    assert {h["role"] for h in both} == {"user", "assistant"}


def test_session_filter(db):
    hits = search_messages(db, "egress", session_id="sess-a")
    assert hits and all(h["session_id"] == "sess-a" for h in hits)
    assert search_messages(db, "egress", session_id="sess-b") == []


def test_limit_is_clamped_not_trusted(db):
    assert len(search_messages(db, "egress", limit=1)) == 1
    # over the cap clamps to 100 rather than raising; under 1 clamps to 1
    assert len(search_messages(db, "egress", limit=10_000)) <= 100
    assert len(search_messages(db, "egress", limit=0)) == 1


def test_bad_fts_syntax_is_a_valuable_error_not_a_crash(db):
    with pytest.raises(ValueError) as err:
        search_messages(db, "AND AND")
    assert "fts5" in str(err.value).lower()


def test_empty_query_rejected(db):
    for bad in ("", "   "):
        with pytest.raises(ValueError):
            search_messages(db, bad)


def test_no_hits_is_an_empty_list(db):
    assert search_messages(db, "nonexistentzzz") == []


def test_snippets_never_leak_secrets(db):
    hits = search_messages(db, "API_SERVER_KEY")
    assert hits, "the seeded secret row must be found by its own text"
    for h in hits:
        assert "sk-live-abcdef0123456789" not in h["snippet"], "a snippet must be redacted"


def test_results_are_newest_first(db):
    hits = search_messages(db, "egress")
    stamps = [h["timestamp"] for h in hits]
    assert stamps == sorted(stamps, reverse=True)


# ── the route itself ─────────────────────────────────────────────────────────────
# The handler shipped calling ``self._ensure_session_db_async()``, a method the adapter never had:
# the module had tests, the route did not, so every call answered 500. These drive the handler
# through aiohttp and pin it to the public ``Persistence`` interface (``search`` + ``sessions``).

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from persistence.conversation.search import SearchHit
from persistence.core.identity import MessageId, SessionId


class _FakeSearch:
    def __init__(self, hits):
        self._hits = list(hits)
        self.calls = []

    def search_messages(self, query, **kwargs):
        self.calls.append((query, kwargs))
        return tuple(self._hits)


class _FakeSessions:
    def __init__(self, titles):
        self._titles = dict(titles)

    def get_title(self, session_id):
        return self._titles.get(session_id)


class _FakeStore:
    """The public slices of a Persistence handle this route is allowed to read."""

    def __init__(self, hits, titles):
        self.search = _FakeSearch(hits)
        self.sessions = _FakeSessions(titles)


def _search_app(store) -> web.Application:
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={}))
    adapter._session_db = store  # documented explicit override for tests and manual wiring
    app = web.Application()
    app.router.add_get("/api/search", adapter._handle_search_messages)
    return app


def _hit(session_id="sess-a", role="user", snippet="the egress proxy lives on port 3137") -> SearchHit:
    return SearchHit(message_id=MessageId(7), session_id=SessionId(session_id), role=role,
                     snippet=snippet, timestamp=1000.0)


@pytest.mark.asyncio
async def test_route_answers_from_the_store_search_interface():
    store = _FakeStore([_hit()], {"sess-a": "Egress proxy work"})
    async with TestClient(TestServer(_search_app(store))) as cli:
        resp = await cli.get("/api/search", params={"q": "egress"})
        assert resp.status == 200, await resp.text()
        data = await resp.json()
    assert data["object"] == "hermes.search" and data["returned"] == 1
    hit = data["hits"][0]
    assert set(hit) == {"session_id", "message_id", "role", "timestamp", "snippet", "session_title"}
    assert hit["session_title"] == "Egress proxy work"
    query, kwargs = store.search.calls[0]
    assert query == "egress"
    assert kwargs["role_filter"] == ("user", "assistant"), "the route defaults to user+assistant"


@pytest.mark.asyncio
async def test_route_redacts_snippets_and_passes_filters_through():
    store = _FakeStore([_hit(snippet="set API_SERVER_KEY=sk-live-abcdef123456 on the box")], {})
    async with TestClient(TestServer(_search_app(store))) as cli:
        resp = await cli.get("/api/search",
                             params={"q": "key", "role": "assistant", "session": "sess-b", "limit": "5"})
        assert resp.status == 200, await resp.text()
        data = await resp.json()
    assert "sk-live-abcdef123456" not in data["hits"][0]["snippet"], "a snippet leaves redacted"
    _, kwargs = store.search.calls[0]
    assert kwargs["role_filter"] == ("assistant",)
    assert kwargs["session_ids"] == ["sess-b"]
    assert kwargs["limit"] == 5


@pytest.mark.asyncio
async def test_route_rejects_an_empty_query_and_a_bad_limit():
    store = _FakeStore([], {})
    async with TestClient(TestServer(_search_app(store))) as cli:
        assert (await cli.get("/api/search", params={"q": "   "})).status == 400
        assert (await cli.get("/api/search", params={"q": "x", "limit": "many"})).status == 400
    assert store.search.calls == [], "a rejected query never reaches the store"


@pytest.mark.asyncio
async def test_route_reports_an_unavailable_store_as_503():
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={}))

    async def _no_store():
        return None

    adapter._ensure_store_async = _no_store
    app = web.Application()
    app.router.add_get("/api/search", adapter._handle_search_messages)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.get("/api/search", params={"q": "egress"})
        assert resp.status == 503
