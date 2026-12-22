"""GET /api/search — content search over the messages FTS index (TDD, tests first).

The route exists because `/api/sessions?title=` matches session titles and ids only
(`_chain_search_where`), which leaves an API client unable to look up message content — the thing a
bridging agent needs most.

The query lives in `gateway/platforms/api_server_search.py` so it can be tested without booting the
HTTP server; the handler is a thin adapter over it.
"""

import pytest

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
