"""``--provider <name>`` without ``-m`` must bind that provider's own default model, never the
profile default's.

Measured 2026-11-28: ``hermes chat -q ... --provider pc2-inkling --oneshot`` answered from
opencode-go/deepseek-v4.1-flash with no warning. ``resolve_launch_route`` kept the provider and
left ``model`` unset, so ``build_policy`` froze ``model: {provider: pc2-inkling, default:
<profile default>}``; the runtime then found no such model on that endpoint and quietly routed the
turn to the profile's default provider.
"""
from __future__ import annotations

import json

import pytest
from persistence.core.errors import AuthorityRefusal

pytestmark = pytest.mark.usefixtures("authority_cwd_in_tmp")  # symbolic profile_id: a relative home

LOCAL = {"api": "http://127.0.0.1:2/v1", "default_model": "model-named"}
LOCAL_OTHER = {"api": "http://127.0.0.1:3/v1", "default_model": "model-other"}


def _config(**model):
    return {
        "model": {"provider": "opencode-go", "default": "model-main", **model},
        "providers": {"named-host": dict(LOCAL), "other-host": dict(LOCAL_OTHER)},
    }


def test_provider_pick_without_model_binds_the_entry_default():
    from gateway.session_local_route import resolve_launch_route
    out = resolve_launch_route({"provider": "named-host", "source": "cli"}, _config())
    assert (out["model"], out["provider"]) == ("model-named", "named-host")


def test_provider_pick_targets_its_own_endpoint_through_build_policy():
    from gateway.session_local_route import resolve_launch_route
    from gateway.session_route_identity import resolved_route
    from gateway.session_policy import build_policy
    config = _config()
    out = resolve_launch_route({"provider": "named-host", "source": "cli", "cwd": "/tmp"}, config)
    policy = build_policy(dict(out), config, private_secrets={})
    assert (policy.model, policy.provider) == ("model-named", "named-host")
    # the frozen route still resolves to the entry's own endpoint, never the profile default's
    assert resolved_route(json.loads(policy.config_json)["model"], config) == (
        "custom:named-host", "http://127.0.0.1:2/v1")


def test_builtin_provider_pick_without_model_binds_its_catalog_default():
    from gateway.session_local_route import resolve_launch_route
    out = resolve_launch_route({"provider": "anthropic", "source": "cli"}, _config())
    from hermes_cli.models import get_default_model_for_provider
    assert out["model"] == get_default_model_for_provider("anthropic") != "model-main"


def test_same_route_pick_keeps_the_profile_model():
    """The profile already runs this provider: its configured default is the pick's model."""
    from gateway.session_local_route import resolve_launch_route
    config = _config()
    config["model"] = {"provider": "named-host", "default": "model-main"}
    assert resolve_launch_route({"provider": "named-host", "source": "cli"}, config) == {
        "provider": "named-host", "source": "cli"}


def test_auto_sentinel_is_not_a_provider_pick():
    """``provider: auto`` is the thin client's "no pick": the profile route stands as configured."""
    from gateway.session_local_route import resolve_launch_route
    params = {"provider": "auto", "source": "cli"}
    assert resolve_launch_route(dict(params), _config()) == params


def test_provider_with_no_default_model_is_refused_not_ignored():
    from gateway.session_local_route import resolve_launch_route
    with pytest.raises(AuthorityRefusal) as exc:
        resolve_launch_route({"provider": "no-such-provider", "source": "cli"}, _config())
    assert exc.value.args[0] == "invalid_params"


def test_explicit_endpoint_and_model_launches_pass_through():
    from gateway.session_local_route import resolve_launch_route
    explicit = {"provider": "named-host", "base_url": "http://127.0.0.1:9/v1", "source": "cli"}
    assert resolve_launch_route(dict(explicit), _config()) == explicit


async def _create_with_pick(monkeypatch, **pick):
    """The real ``session.create`` (``stage_local_session``) over a real config; returns its response."""
    from gateway import run
    from hermes_constants import get_hermes_home
    from tests.gateway.test_session_follow_profile_config import _owner
    home = get_hermes_home()
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(run, "_hermes_home", home)
    (home / "config.yaml").write_text(json.dumps({
        "model": {"provider": "custom", "base_url": "http://127.0.0.1:4/v1", "default": "model-main"},
        "providers": {"named-host": dict(LOCAL)},
    }))
    store, runner, authority, owner = _owner(home)
    runner._peek_session_state = lambda key: None
    try:
        response = await owner.dispatch({"id": "c", "method": "session.create", "params": dict(
            request_id="c", source="cli", cwd=str(home), toolsets=[], **pick)})
        live = authority.sessions[response["result"]["session_id"]] if "result" in response else None
        return response, live, runner
    finally:
        await owner.close()
        store.close_all_db_handles()


@pytest.mark.asyncio
async def test_session_create_with_a_bare_provider_pick_runs_that_entrys_default(monkeypatch):
    """``--provider <entry>`` and no ``-m``: the create's frozen route is the entry's, not the profile's."""
    from tests.gateway.test_session_follow_profile_config import _route
    response, live, runner = await _create_with_pick(monkeypatch, provider="named-host")
    assert "result" in response, response
    assert _route(runner, live)[:2] == ("model-named", "http://127.0.0.1:2/v1")


@pytest.mark.asyncio
async def test_session_create_refuses_a_provider_pick_nothing_serves_a_default_for(monkeypatch):
    """Silently freezing the profile default against the pick is the bug; the create must refuse instead."""
    response, _live, _runner = await _create_with_pick(monkeypatch, provider="no-such-provider")
    assert "result" not in response, response
    error = response["error"]
    assert error["message"] == "invalid_params", error
    assert error["data"]["field"] == "provider"
    assert "default model" in error["data"]["detail"]
