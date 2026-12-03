"""``browser.prefer_cloud`` — cloud provider takes precedence over a configured CDP pin.

Regression for the trap measured 2026-12-02: ``browser.cdp_url`` (a live ``/browser connect`` or a
pinned local Chrome) short-circuits session creation BEFORE the cloud provider is ever consulted, so
a Nous-licensed Browser Use backend sat unused while every call drove the operator's own browser.
With ``prefer_cloud: true`` the cloud provider wins and the CDP pin becomes the fallback for when
the provider is unavailable.
"""
from types import SimpleNamespace
from unittest.mock import Mock

from tools.bot_desktop import placement
from tools import browser_launcher
from tools import browser_session as bs
from tools import browser_session_cloud as bs_cloud

_PINNED_CDP = "ws://127.0.0.1:9222/devtools/browser/pinned"
_CLOUD_CDP = "ws://cloud.example/devtools/browser/cloud-1"


def _setup(monkeypatch, *, prefer_cloud, provider):
    monkeypatch.setattr(bs, "_active_sessions", {})
    monkeypatch.setattr("tools.browser_session_lifecycle.start_cleanup_thread", lambda: None)
    monkeypatch.setattr("tools.browser_session_lifecycle.update_session_activity", lambda t: None)
    monkeypatch.setattr("tools.browser_session_cdp.ensure_cdp_supervisor", lambda task_id: None)
    monkeypatch.setattr("tools.browser_session_cdp.get_cdp_override", lambda: _PINNED_CDP)
    monkeypatch.setattr("tools.browser_session_cdp.resolve_cdp_override", lambda url: url)
    monkeypatch.setattr("tools.bot_desktop.runtime.tool_placement", lambda: placement.GATEWAY)
    monkeypatch.setattr(browser_launcher, "launch_chromium",
                        lambda key, **kw: (SimpleNamespace(cdp_url=_PINNED_CDP, pid=4242), None))
    monkeypatch.setattr(bs_cloud, "get_cloud_provider", lambda: provider)
    monkeypatch.setattr(bs, "_prefer_cloud_over_cdp", lambda: prefer_cloud)


def _cloud_provider():
    provider = Mock()
    provider.create_session.return_value = {
        "session_name": "bu_test", "bb_session_id": "sess-1", "cdp_url": _CLOUD_CDP,
        "features": {"browser_use": True},
    }
    return provider


class TestPreferCloud:
    def test_prefer_cloud_wins_over_cdp_pin(self, monkeypatch):
        provider = _cloud_provider()
        _setup(monkeypatch, prefer_cloud=True, provider=provider)

        session = bs.get_session_info("task-prefer")

        provider.create_session.assert_called_once()
        assert session["cdp_url"] == _CLOUD_CDP
        assert session["features"].get("browser_use") is True
        assert "cdp_override" not in session["features"]

    def test_default_keeps_cdp_pin_first(self, monkeypatch):
        provider = _cloud_provider()
        _setup(monkeypatch, prefer_cloud=False, provider=provider)

        session = bs.get_session_info("task-default")

        provider.create_session.assert_not_called()
        assert session["cdp_url"] == _PINNED_CDP
        assert session["features"].get("cdp_override") is True

    def test_prefer_cloud_falls_back_to_pin_without_provider(self, monkeypatch):
        _setup(monkeypatch, prefer_cloud=True, provider=None)

        session = bs.get_session_info("task-noprovider")

        assert session["cdp_url"] == _PINNED_CDP
        assert session["features"].get("cdp_override") is True
