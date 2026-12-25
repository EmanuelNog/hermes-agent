"""245: ``plugins.enabled`` is the single truth for user model-provider plugins.

A user-installed ``kind: model-provider`` plugin is listed/shown as enabled, imported, and its
ProviderProfile is selectable in a fresh Hermes process only when ``plugins.enabled`` names it
(and ``plugins.disabled`` does not). List/show status and fresh-process runtime registration
must agree with that config list.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests._fixtures.provider_registry_isolation import forget_discovery, isolated_provider_registry


PLUGIN_INIT = (
    "from providers import register_provider\n"
    "from providers.base import ProviderProfile\n"
    "register_provider(ProviderProfile(name='truthprov', base_url='https://truth.example/v1',\n"
    "                                  auth_type='api_key'))\n"
)


def _setup_home(tmp_path: Path, enabled: list[str]) -> Path:
    home = tmp_path / "home"
    plugin = home / "plugins" / "truthprov"
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text("name: truthprov\nkind: model-provider\nversion: 1.0.0\n",
                                        encoding="utf-8")
    (plugin / "__init__.py").write_text(PLUGIN_INIT, encoding="utf-8")
    (home / "config.yaml").write_text(
        "plugins:\n  enabled: " + ("[" + ", ".join(enabled) + "]" if enabled else "[]") + "\n  disabled: []\n",
        encoding="utf-8")
    return home


def _fresh_loads(home: Path) -> str:
    root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env.update(HERMES_HOME=str(home), HERMES_DISABLE_LAZY_INSTALLS="1")
    env["PYTHONPATH"] = str(root)
    result = subprocess.run(
        [sys.executable, "-c",
         "import providers\n"
         "p = providers.get_provider_profile('truthprov')\n"
         "print('NONE' if p is None else f'{p.name} {p.base_url}')\n"],
        cwd=root, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip().splitlines()[-1]


def _list_row(home: Path, capsys) -> str:
    from hermes_cli import plugins_cmd_listing
    import hermes_cli.plugins_cmd as pc

    with isolated_provider_registry():
        forget_discovery()
        plugins_cmd_listing.cmd_list(SimpleNamespace(plain=True))
    out = capsys.readouterr().out
    return next((line for line in out.splitlines() if line.rstrip().endswith("truthprov")), "")


def test_plugins_enabled_single_truth_for_list_show_loader_and_fresh_provider(tmp_path, monkeypatch, capsys):
    from hermes_cli import plugins_cmd, plugins_cmd_listing
    from hermes_cli.plugins_cmd import _default_on, _plugin_status

    home = _setup_home(tmp_path, [])
    monkeypatch.setenv("HERMES_HOME", str(home))

    rows = {e[5]: e for e in plugins_cmd._discover_all_plugins() if e[3] == "user"}
    entry = rows["truthprov"]
    name, _v, _d, source, dir_path, key = entry
    assert _plugin_status(name, plugins_cmd._get_enabled_set(), plugins_cmd._get_disabled_set(), key=key,
                          source=source, dir_path=dir_path) == "not enabled"
    assert _default_on(dir_path, source) is False
    assert "not enabled" in _list_row(home, capsys)
    plugins_cmd_listing.cmd_show("truthprov")
    show_out = capsys.readouterr().out.lower()
    assert "not enabled" in show_out or "disabled" in show_out
    assert _fresh_loads(home) == "NONE"

    # Config edit alone flips list/show/loader/fresh process together; no per-surface cache.
    (home / "config.yaml").write_text("plugins:\n  enabled: [truthprov]\n  disabled: []\n", encoding="utf-8")

    monkeypatch.setenv("HERMES_HOME", str(home))
    enabled = plugins_cmd._get_enabled_set()
    assert "truthprov" in enabled
    assert _plugin_status(name, enabled, plugins_cmd._get_disabled_set(), key=key,
                          source=source, dir_path=dir_path) == "enabled"
    assert "not enabled" not in _list_row(home, capsys)
    plugins_cmd_listing.cmd_show("truthprov")
    show_out = capsys.readouterr().out.lower()
    assert "enabled" in show_out and "not enabled" not in show_out
    assert _fresh_loads(home) == "truthprov https://truth.example/v1"


def test_plugins_disabled_wins_over_enabled_for_list_and_fresh_provider(tmp_path, monkeypatch, capsys):
    from hermes_cli import plugins_cmd, plugins_cmd_listing

    home = _setup_home(tmp_path, ["truthprov"])
    (home / "config.yaml").write_text(
        "plugins:\n  enabled: [truthprov]\n  disabled: [truthprov]\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))

    assert _fresh_loads(home) == "NONE"
    row = _list_row(home, capsys)
    assert "disabled" in row and "not enabled" not in row
    plugins_cmd_listing.cmd_show("truthprov")
    assert "disabled" in capsys.readouterr().out.lower()
