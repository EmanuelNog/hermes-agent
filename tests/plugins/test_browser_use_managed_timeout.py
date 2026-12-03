"""Managed Browser Use sessions must outlive one moderation pass.

Each provision is a fresh device on a new egress IP, so a short server-side timeout forces a full
re-login every few minutes — the loudest possible bot signal. The managed timeout therefore has to
cover a whole work batch, not a single action.
"""
from unittest.mock import Mock

from plugins.browser.browser_use import provider as bu


class _Resp:
    ok = True
    status_code = 200
    headers = {"x-external-call-id": "call-1"}
    text = ""

    def json(self):
        return {"id": "sess-1", "cdpUrl": "wss://x.cdp.browser-use.com/devtools/browser/1"}


def _provider(monkeypatch):
    p = bu.BrowserUseBrowserProvider()
    monkeypatch.setattr(p, "_get_config", lambda: {"api_key": "tok", "base_url": "https://gw.example",
                                                   "managed_mode": True})
    captured = {}

    def fake_post(url, headers, payload, *, wrap_errors=True):
        captured["url"], captured["headers"], captured["payload"] = url, headers, payload
        return _Resp()

    monkeypatch.setattr(p, "_post_create", fake_post)
    return p, captured


def test_managed_timeout_covers_a_work_batch():
    assert bu._DEFAULT_MANAGED_TIMEOUT_MINUTES >= 15


def test_create_session_sends_the_managed_timeout(monkeypatch):
    p, captured = _provider(monkeypatch)
    info = p.create_session("task-1")

    assert captured["payload"]["timeout"] == bu._DEFAULT_MANAGED_TIMEOUT_MINUTES
    assert captured["payload"]["proxyCountryCode"] == "us"
    assert captured["headers"]["X-Idempotency-Key"]
    assert str(info["cdp_url"]).startswith("wss://x.cdp.browser-use.com")
    assert info["features"]["browser_use"] is True  # type: ignore[index]
