"""Plugins Hub JSON-RPC family for the tools/system methods package.

Bodies are rebound onto server.py's globals (method_ctx.bind_module) and reference them bare.
Catalog rows, install/toggle/update/remove/settings bodies and the action table for
``plugins.manage`` live here (moved out of the former flat methods_tools.py).
Sibling helpers: ``tui_gateway.methods_tools_plugin_servers`` (per-server rows) and
``tui_gateway.methods_tools_plugin_commands`` (plugin slash-command dispatch).
"""

from __future__ import annotations

from pathlib import Path

from ..method_ctx import bind_module


# ─── Plugins ─────────────────────────────────────────────────────────────────
def _plugin_rows() -> list[dict]:
    # One catalog read for the listing's same-source lookups (pinned repo-link installs).
    with _tools_mod("hermes_cli.plugins_cmd_catalog").same_source_snapshot():
        return _plugin_rows_in_snapshot()


def _plugin_ref_pins(pc) -> dict:
    """``--ref`` installs: pinned_sha so the desktop can show the pin."""
    ref_pins = pc._read_install_metadata()  # ``--ref`` installs: pinned_sha so the desktop can show the pin
    return ref_pins


def _plugin_rows_in_snapshot() -> list[dict]:
    pc = _tools_mod("hermes_cli.plugins_cmd")
    cat = _tools_mod("hermes_cli.plugins_cmd_catalog")
    enabled, disabled = pc._get_enabled_set(), pc._get_disabled_set()
    # pins power the desktop's "Update to <pin>" affordance; titles are the server-sentence display
    # names. One live-catalog resolution for the whole listing (see ``catalog_rows_maps``).
    pins, versions, titles, defaults = cat.catalog_rows_maps()
    try:
        ref_pins = _plugin_ref_pins(pc)
    except pc.PluginOperationError as exc:
        # One unreadable sidecar must not blank the whole inventory (or fail a toggle that already
        # applied); install/update/remove still refuse on it.
        logger.warning("Plugin list without pin info: %s", exc)  # ty: ignore[unresolved-reference]  # server globals
        ref_pins = {}
    # git installs the last update check found behind (the gateway's daily check or `check-updates`); no
    # network here — the listing must stay fast.
    git_updates = _tools_mod("hermes_cli.plugins_cadence").cached_git_updates(ref_pins)
    out = []
    active = pc._category_active_names()
    owned_tools = _plugin_tool_ownership()
    entries = pc._discover_all_plugins()
    keys = {entry[5] for entry in entries}
    for name, version, desc, source, _dir, key in sorted(entries):
        # Bundled backends/platforms/providers and the live memory provider run without an explicit
        # enable: _plugin_status reports the truthful default instead of "not enabled" (reads as OFF).
        status = pc._plugin_status(name, enabled, disabled, key=key, source=source, dir_path=_dir, active=active,
                                   keys=keys)
        # key = canonical registry key (names collide across category dirs); portable = Agent Plugins v1.
        # ``has_desktop_half``: the package also ships a Desktop UI half (``desktop_source``: a root or
        # ``desktop/`` plugin.js). The app pairs its app-level copy of that half with this ONE row.
        _dir_path = Path(str(_dir)) if _dir else None
        portable = pc._is_portable_plugin_dir(_dir)
        provenance = cat.catalog_row_fields(_dir, pins, versions)
        out.append({
            "name": name, "key": key, "version": str(version or ""), "description": desc or "",
            "source": source, "status": status, "portable": portable,
            "install_dir": str(_dir_path) if _dir_path else "",
            "has_desktop_half": bool(_dir_path and _tools_mod("hermes_cli.desktop_plugin_halves").desktop_source(_dir_path)),
            # Manifest ``config_schema`` + current values: the Plugins hub renders these as a form.
            "settings_schema": _tools_mod("hermes_cli.plugins_settings").plugin_settings_fields(key, _dir_path),
            "servers": _plugin_server_rows(_dir_path, key, portable=portable, catalog_titles=titles),
            # Tools this package's own code registered: Desktop's tool-media renderer ownership check.
            "tools": owned_tools.get(key, []),
            **(cat.installed_source_fields(_dir_path) if _dir_path else {}),
            **provenance,
            "catalog_default": provenance.get("catalog_name") in defaults,
            **({"update_available": True, "update_target": target}
               if _dir_path and (target := git_updates.get(_dir_path.name)) else {}),
            **({"pinned_sha": sha} if (sha := pc.pinned_revision(name, ref_pins)) else {})})
    return out


# Latest ``on_plugin_loaded`` summaries by plugin name — the TUI server's own subscription, so an
# install/toggle/update result reports what the load actually activated (#87770). One listener per manager.
_plugin_activations: dict = {}
_plugin_activation_subscribed: set = set()


def _ensure_plugin_activation_listener() -> None:
    from hermes_cli.plugins import get_plugin_manager
    manager = get_plugin_manager()
    if manager.scope_key in _plugin_activation_subscribed:
        return
    _plugin_activation_subscribed.add(manager.scope_key)

    def _on_loaded(summaries) -> None:
        for entry in summaries:
            _plugin_activations[entry["name"]] = entry
            _plugin_activations[entry["key"]] = entry
    manager.on_plugin_loaded(_on_loaded)


def _with_activation(result: dict, name: str) -> dict:
    """Fill ``activation`` from this process's listener when the core returned none (the core's own
    copy carries ``live_now``, which the listener's load-time summary cannot)."""
    if result.get("activation"):
        return result
    for key in (name, result.get("plugin_name"), result.get("name")):
        if key and key in _plugin_activations:
            result["activation"] = _plugin_activations[key]
            break
    return result


def _plugins_list(rid, params):
    rows = _plugin_rows()
    user_count = sum(1 for r in rows if r["source"] != "bundled")
    return _ok(rid, {"plugins": rows, "user_count": user_count, "bundled_count": len(rows) - user_count})


def _plugins_toggle(rid, params):
    # Prefer the canonical key — bare names are ambiguous across categories.
    ident = (params.get("key") or params.get("name") or "").strip()
    if not ident:
        return _err(rid, 4019, "plugins.toggle requires a 'key' or 'name'")
    _ensure_plugin_activation_listener()
    toggle = _tools_mod("hermes_cli.plugins_cmd").dashboard_set_agent_plugin_enabled
    result = toggle(ident, enabled=bool(params.get("enable")), force=params.get("force") is True)
    if not result.get("ok"):
        return _err(rid, 5026, result.get("error") or "toggle failed")
    # The toggle resolves a bare leaf / manifest name to the canonical key it wrote; report that key.
    key = result.get("name") or ident
    row = next((r for r in _plugin_rows() if key in (r["key"], r["name"])), None)
    return _ok(rid, _with_activation({
        "ok": True, "unchanged": bool(result.get("unchanged")),
        "restart_required": bool(result.get("restart_required")),
        "gateway_reloaded": bool(result.get("gateway_reloaded")), "activation": result.get("activation"),
        "name": key, "plugin": row}, key))


def _refusal_data(result: dict) -> dict | None:
    """The structured marker of an install refused because the source left the reviewed commit (the
    client re-inspects) or because a plugin of that name is installed (the client offers Force): the
    client acts on ``reason``, never on the message, which echoes text a git server controls."""
    if result.get("source_moved"):
        return {"reason": "source_moved"}
    return {"reason": "exists"} if result.get("exists") else None


def _plugins_install(rid, params):
    # ``catalog_name`` alone installs a curated entry at its pinned SHA (resolved server-side, kill list
    # enforced, no bypass) — same contract as the dashboard endpoint.
    ident = (params.get("identifier") or params.get("repo") or "").strip()
    catalog_name = str(params.get("catalog_name") or "").strip()
    if not ident and not catalog_name:
        return _err(rid, 4019, "plugins.install requires 'identifier', 'repo', or 'catalog_name'")
    _ensure_plugin_activation_listener()
    result = _tools_mod("hermes_cli.plugins_cmd").dashboard_install_plugin(
        ident, force=bool(params.get("force")), enable=params.get("enable", True), catalog_name=catalog_name or None,
        ref=str(params.get("ref") or "").strip() or None, capability_consent=params.get("capability_consent"),
        inspected_sha=str(params.get("inspected_sha") or "").strip() or None)
    if not result.get("ok"):
        return _err(rid, 5026, result.get("error") or "install failed", data=_refusal_data(result))
    return _ok(rid, _with_activation(result, str(result.get("plugin_name") or "")) if result.get("enabled") else result)


def _plugins_inspect(rid, params):
    """Read-only pre-install check of ``identifier``/``repo`` (or ``catalog_name`` at its pin): which halves it
    ships. Nothing is installed or run; a source that cannot be read answers ``ok: false`` + ``error``."""
    ident = (params.get("identifier") or params.get("repo") or "").strip()
    catalog_name = str(params.get("catalog_name") or "").strip()
    if not ident and not catalog_name:
        return _err(rid, 4019, "plugins.inspect requires 'identifier', 'repo', or 'catalog_name'")
    inspect = _tools_mod("hermes_cli.plugins_cmd_inspect").inspect_plugin_source
    return _ok(rid, inspect(ident, catalog_name=catalog_name or None, ref=params.get("ref")))


def _plugins_install_desktop(rid, params):
    """Install a repository's desktop half onto this host (``desktop-plugins/<name>``) — what Electron's
    ``installDesktopPlugin`` does, for a browser-hosted client with no disk of its own. ``ref`` is the
    commit the install dialog reviewed; the loader picks the folder up on its next scan."""
    ident = (params.get("identifier") or params.get("repo") or "").strip()
    catalog_name = str(params.get("catalog_name") or "").strip()
    if not ident and not catalog_name:
        return _err(rid, 4019, "plugins.manage install_desktop requires 'identifier', 'repo', or 'catalog_name'")
    result = _tools_mod("hermes_cli.desktop_plugin_install").install_desktop_plugin(
        ident, ref=params.get("ref"), catalog_name=catalog_name or None, force=bool(params.get("force")))
    if not result.get("ok"):
        return _err(rid, 5026, result.get("error") or "desktop install failed", data=_refusal_data(result))
    return _ok(rid, result)


def _plugins_remove_desktop(rid, params):
    """Delete one installed desktop plugin folder from this host. The desktop half of a package is
    refused: that package's own removal takes it away."""
    name = (params.get("name") or params.get("key") or "").strip()
    if not name:
        return _err(rid, 4019, "plugins.manage remove_desktop requires a 'name'")
    result = _tools_mod("hermes_cli.desktop_plugin_install").remove_desktop_plugin(
        name, force=bool(params.get("force")))
    return _ok(rid, result) if result.get("ok") else _err(rid, 5026, result.get("error") or "desktop remove failed")


def _plugins_update(rid, params):
    """The same update as the dashboard and ``hermes plugins update``: a catalog install re-pins to the
    current catalog SHA, a git install pulls. Every update is scanned. A refusal changes nothing and
    answers ``ok: false`` with what the client must show before retrying: ``consent_required`` +
    ``delta``/``delta_lines`` for a re-pin that widens the plugin (retry with ``accept_capabilities``), or
    ``scan_blocked`` + ``scan_verdict``/``scan_findings`` for a scan block (retry a caution verdict with
    ``force``)."""
    name = (params.get("name") or "").strip()
    if not name:
        return _err(rid, 4019, "plugins.update requires a 'name'")
    _ensure_plugin_activation_listener()
    result = _tools_mod("hermes_cli.plugins_cmd").dashboard_update_user_plugin(
        name, accept_capabilities=bool(params.get("accept_capabilities")), force=bool(params.get("force")))
    if result.get("consent_required") or result.get("scan_blocked"):
        keys = ("ok", "name", "sha", "error", "consent_required", "delta", "delta_lines",
                "scan_blocked", "scan_verdict", "scan_findings")
        return _ok(rid, {k: result[k] for k in keys if k in result})
    if not result.get("ok"):
        return _err(rid, 4021, result.get("error") or "update failed")
    payload = {"ok": True, "unchanged": bool(result.get("unchanged")), "name": result.get("name") or name,
               "warnings": list(result.get("warnings") or []),
               **{k: result[k] for k in ("sha", "gateway_reloaded", "platforms_restarted", "activation", "restart_required")
                  if k in result}}
    if result.get("unchanged"):
        return _ok(rid, payload)
    return _ok(rid, _with_activation(payload, payload["name"]))


def _plugins_remove(rid, params):
    """Uninstall a user install (``<HERMES_HOME>/plugins/<name>``) — the same core as ``hermes plugins
    remove`` and the dashboard; bundled plugins and paths outside the plugins dir are refused there."""
    name = (params.get("name") or "").strip()
    if not name:
        return _err(rid, 4019, "plugins.remove requires a 'name'")
    result = _tools_mod("hermes_cli.plugins_cmd").dashboard_remove_user_plugin(
        name, force=params.get("force") is True)
    return _ok(rid, result) if result.get("ok") else _err(rid, 5026, result.get("error") or "remove failed")


def _plugins_settings(rid, params):
    """Write manifest-declared settings (``values`` = ``{key: value}``) through the same writer as
    ``ctx.set_config``; secrets are refused here (the client stores them via the ``.env`` route)."""
    key = (params.get("key") or params.get("name") or "").strip()
    values = params.get("values")
    if not key or not isinstance(values, dict):
        return _err(rid, 4019, "plugins.settings requires a 'key' and a 'values' mapping")
    pc = _tools_mod("hermes_cli.plugins_cmd")
    found = pc._find_plugin_entry(key)
    if found is None:
        return _err(rid, 4020, f"plugin '{key}' not found")
    _name, _version, _desc, _source, plugin_dir, canonical = found
    try:
        written = _tools_mod("hermes_cli.plugins_settings").save_plugin_settings(
            canonical, Path(str(plugin_dir)) if plugin_dir else None, values)
    except (ValueError, PermissionError) as e:
        return _err(rid, 4021, str(e))
    row = next((r for r in _plugin_rows() if r["key"] == canonical), None)
    # A Desktop half applies its own preferences (a status-bar chip on/off) without polling.
    events = _tools_mod("hermes_cli.plugin_events")
    if events._PLUGIN_ID_RE.match(canonical):  # category keys (``image_gen/fal``) form no event name
        events.broadcast_plugin_event(canonical, "settings.changed", {"written": written})
    # A secret the form just stored may feed the plugin's MCP server env (``${MESHY_API_KEY}``): bounce
    # only servers whose resolved launch inputs changed, off the RPC thread (an npx start takes seconds).
    if plugin_dir and pc._is_portable_plugin_dir(plugin_dir):
        servers = _portable_server_names(Path(str(plugin_dir)), canonical)
        if servers:
            from agent.memory_provider import spawn_context_thread  # keeps this request's profile scope
            discovery = _tools_mod("tools.mcp.manager")
            spawn_context_thread(discovery.restart_mcp_servers_with_new_inputs, args=(servers,),
                                 name=f"plugin-settings-mcp-{canonical}").start()
    return _ok(rid, {"ok": True, "name": canonical, "written": written, "plugin": row})


def _portable_server_names(plugin_dir: Path, key: str) -> set[str]:
    package = _tools_mod("hermes_cli.agent_plugins").load_agent_plugin(plugin_dir, plugin_dir)
    name_for = _tools_mod("hermes_cli.plugins_manifest").portable_mcp_server_name
    return {name_for(key, server) for server in package.mcp_servers}


def _plugins_update_all(rid, params):
    """Check every installed plugin and run unattended updates (widened pins/caution scans return ``needs_review``)."""
    _ensure_plugin_activation_listener()
    return _ok(rid, _tools_mod("hermes_cli.plugins_auto_update").update_all_unattended())


def _plugins_auto_update(rid, params):
    """Read ``plugins.auto_apply`` for the scoped profile, or set it when ``enable`` is given."""
    auto = _tools_mod("hermes_cli.plugins_auto_update")
    if params.get("enable") is None:
        return _ok(rid, auto.auto_update_state())
    try:
        return _ok(rid, auto.set_auto_update(bool(params.get("enable"))))
    except _tools_mod("hermes_cli.plugins_cmd").PluginOperationError as e:
        return _err(rid, 4021, str(e))


def _plugins_check(rid, params):
    """Read-only update check; records results and returns refreshed rows."""
    cadence, pdir = _tools_mod("hermes_cli.plugins_cadence"), _tools_mod("hermes_cli.plugins_cmd")._plugins_dir()
    checked = cadence.snapshot_installs(pdir)
    with _tools_mod("hermes_cli.plugin_catalog").refresh_catalog_once():
        results = _tools_mod("hermes_cli.plugins_updates").run_checks(pdir, include_pip=False)
    cadence.record_check_results(results, checked)
    return _ok(rid, {"check_results": [r.to_json() for r in results], "plugins": _plugin_rows()})

def _plugins_onboarding(rid, params):
    """Catalog plugins curated for the onboarding card that this OS runs, each with its app state."""
    return _ok(rid, {"onboarding": _tools_mod("hermes_cli.plugin_catalog_presence").onboarding_entries()})


def _plugins_presence(rid, params):
    """Named catalog plugins this OS runs, in the order asked, each with its app state and disclosure."""
    return _ok(rid, {"presence": _tools_mod("hermes_cli.plugin_catalog_presence").presence_for(params.get("names") or [])})


_PLUGINS_ACTIONS = {"list": _plugins_list, "onboarding": _plugins_onboarding, "presence": _plugins_presence,
                    "toggle": _plugins_toggle, "install": _plugins_install, "inspect": _plugins_inspect,
                    "install_desktop": _plugins_install_desktop, "remove_desktop": _plugins_remove_desktop,
                    "update": _plugins_update, "remove": _plugins_remove, "settings": _plugins_settings,
                    "update_all": _plugins_update_all, "auto_update": _plugins_auto_update, "check": _plugins_check}



def _dispatch_plugins(rid, params: dict) -> dict:
    """Dispatch one ``plugins.manage`` action through the table; unknown action → 4017."""
    action = params.get("action", "list")
    handler = _PLUGINS_ACTIONS.get(action)
    if handler is None:
        return _err(rid, 4017, f"unknown plugins action: {action}")
    return handler(rid, params)


def register(server) -> None:
    bind_module(globals(), server)
