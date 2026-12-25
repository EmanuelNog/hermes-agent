"""Package/bind contract for ``tui_gateway/methods_tools/`` (chk-3nx9b).

The flat module was split into a package: ``__init__.py`` is the facade holding the shared
RPC decorators/helpers and most handlers, and ``plugins.py`` owns the Plugins Hub family.
``method_ctx.bind_module`` still has to rebind the moved bodies onto ``server``'s globals so
they resolve ``_ok``/``_err``/``_tools_mod`` and server-side helpers at call time.
"""

from __future__ import annotations

from pathlib import Path

from tui_gateway import methods_tools
from tui_gateway import server
from tui_gateway.methods_tools import plugins as plugins_topic


def test_package_facade_exposes_the_moved_plugin_family():
    assert Path(methods_tools.__file__).name == "__init__.py"
    assert Path(plugins_topic.__file__).name == "plugins.py"
    assert plugins_topic.__name__ == "tui_gateway.methods_tools.plugins"
    assert "_plugin_rows" in methods_tools.__all__
    assert "_refusal_data" in methods_tools.__all__
    assert methods_tools._plugin_rows is plugins_topic._plugin_rows
    assert methods_tools._refusal_data({"ok": False, "source_moved": True}) == {"reason": "source_moved"}


def test_moved_plugin_handlers_and_helpers_are_rebound_onto_server():
    # register(server) publishes rebound copies onto the server namespace rather than leaving
    # the bodies resolving bare names in the topic module's own globals.
    for name in ("_plugin_rows", "_plugin_rows_in_snapshot", "_plugins_list", "_plugins_install",
                 "_dispatch_plugins"):
        fn = getattr(server, name)
        assert fn is not None, name
        assert fn.__globals__ is vars(server), name
    assert "plugins.manage" in server._methods
    assert server._dispatch_plugin_in_profile_scope.__globals__ is vars(server)


def test_plugins_manage_dispatches_through_server_globals(monkeypatch):
    def row(name, source):
        return {"name": name, "key": name, "version": "1.0", "description": "", "source": source,
                "status": "enabled", "portable": False, "install_dir": "", "has_desktop_half": False,
                "servers": []}
    rows = [row("demo", "user"), row("bundled", "bundled")]
    # The handler must look up _plugin_rows on the server namespace after bind_module.
    monkeypatch.setattr(server, "_plugin_rows", lambda: rows)
    resp = server.handle_request(
        {"id": "pkg-1", "method": "plugins.manage", "params": {"action": "list"}})
    assert "error" not in resp, resp
    assert resp["result"] == {"plugins": rows, "user_count": 1, "bundled_count": 1}
    bad = server.handle_request(
        {"id": "pkg-2", "method": "plugins.manage", "params": {"action": "bogus"}})
    assert bad["error"]["code"] == 4017
