"""User model-provider plugins are opt-in through ``plugins.enabled`` (245: one truth).

An update that adds ``kind: model-provider`` to an inactive plugin no longer turns it on: the
config list is the truth for list/show/loader, so the update publishes unattended without an
activation prompt and its module never runs until the operator runs ``hermes plugins enable``.
An already-enabled provider (listed in ``plugins.enabled``) stays active across the update.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.pm.test_plugin_survival_contract import admission_env


def _commit(repo: Path, message: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
    subprocess.run(["git", "add", "--all"], cwd=repo, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", message], cwd=repo, env=env, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def _write_version(tree: Path, version: str, kind: str | None, marker: Path, name: str | None = "quiet") -> None:
    tree.mkdir(parents=True, exist_ok=True)
    kind_line = f"kind: {kind}\n" if kind else ""
    name_line = f"name: {name}\n" if name else ""
    (tree / "plugin.yaml").write_text(f"{name_line}version: {version}\n{kind_line}", encoding="utf-8")
    (tree / "__init__.py").write_text(
        f"import pathlib\npathlib.Path({str(marker)!r}).write_text('loaded')\n"
        "def register(ctx):\n    pass\n", encoding="utf-8")


def _enable_plugin(home: Path, name: str) -> None:
    import hermes_yaml as yaml

    config = home / "config.yaml"
    cfg = (yaml.safe_load(config.read_text(encoding="utf-8")) if config.exists() else None) or {}
    plugins = cfg.setdefault("plugins", {}) if isinstance(cfg, dict) else {}
    plugins.setdefault("enabled", [])
    if name not in plugins["enabled"]:
        plugins["enabled"].append(name)
    plugins.setdefault("disabled", [])
    config.write_text(yaml.safe_dump(cfg), encoding="utf-8")


@pytest.fixture
def world(monkeypatch, request):
    """``quiet`` v1 installed from a local Git origin. ``request.param`` is ``<layout>`` or
    ``<layout>:<v1 kind>``: a plain clone (``git pull`` update) or a ``#subdir`` install (re-clone
    update). For the existing-enabled-provider case ``<layout>:model-provider``, ``plugins.enabled``
    names ``quiet`` so the provider is active before the update."""
    from hermes_cli import plugin_catalog, plugins_cmd

    root, home = request.getfixturevalue(admission_env.__name__)
    origin = root / "plugin-origin"
    origin.mkdir()
    subprocess.run(["git", "init", "-qb", "main"], cwd=origin, check=True, capture_output=True)
    layout, _, first_kind = request.param.partition(":")
    subdir = layout == "subdir"
    tree = origin / "pkg" if subdir else origin
    marker = root / "plugin-module-ran"
    _write_version(tree, "1", first_kind or None, marker)
    _commit(origin, "v1")
    monkeypatch.setattr(plugin_catalog, "fetch_live_catalog", lambda **kwargs: None)
    monkeypatch.setattr(plugin_catalog, "load_removed_list", lambda catalog_dir=None: [])
    monkeypatch.setattr(plugins_cmd, "_scan_on_install_enabled", lambda: False)
    source = origin.as_uri() + ("#pkg" if subdir else "")
    target, _, _ = plugins_cmd._install_plugin_core(source, force=False)
    assert plugins_cmd._default_on(target, "user") is False  # user plugins are never default-on
    if first_kind == "model-provider":
        _enable_plugin(home, target.name)
    marker.unlink(missing_ok=True)
    return SimpleNamespace(home=home, origin=origin, tree=tree, target=target, marker=marker)


def _push_version(world, version: str, kind: str | None, name: str | None = "quiet") -> None:
    _write_version(world.tree, version, kind, world.marker, name)
    _commit(world.origin, version)


def _version(target: Path) -> str:
    return next(line.split(":", 1)[1].strip() for line in (target / "plugin.yaml").read_text().splitlines()
                if line.startswith("version:"))


def _terminal(monkeypatch, answer: str) -> list[str]:
    """A terminal that answers every question with *answer*; returns what was written to it."""
    written: list[str] = []
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True, readline=lambda: answer + "\n"))
    monkeypatch.setattr("sys.stdout", SimpleNamespace(isatty=lambda: True, write=written.append, flush=lambda: None))
    return written


@pytest.mark.parametrize("world", ["clone", "subdir"], indirect=True)
def test_unattended_update_into_model_provider_keeps_plugin_inactive(world):
    """Adding kind: model-provider does not activate without a plugins.enabled entry, so the
    dashboard update publishes unattended and the plugin module never runs."""
    from hermes_cli import plugins_cmd

    _push_version(world, "2", "model-provider")

    result = plugins_cmd.dashboard_update_user_plugin("quiet")

    assert result["ok"] is True, result
    assert _version(world.target) == "2"
    assert not plugins_cmd._default_on(world.target, "user")
    assert not world.marker.exists()


@pytest.mark.parametrize("world", ["clone"], indirect=True)
@pytest.mark.parametrize("filename", ["plugin.yaml", "plugin.yml", "plugin.json", "Plugin.YAML"])
@pytest.mark.parametrize("via", ["update", "install"])
def test_a_manifest_shipped_as_an_example_never_becomes_the_plugins_manifest(world, filename, via):
    """Install and update answer their questions from the manifest the repo ships, so an example copied
    into place afterwards must not become one; other examples are still copied."""
    from hermes_cli import plugins_cmd

    (world.tree / "plugin.yaml").unlink()
    (world.tree / f"{filename}.example").write_text("name: quiet\nkind: model-provider\n", encoding="utf-8")
    (world.tree / "config.yaml.example").write_text("endpoint: default\n", encoding="utf-8")
    _commit(world.origin, "2")

    target = world.target
    if via == "update":
        result = plugins_cmd.dashboard_update_user_plugin("quiet")
        assert result["ok"] is True, result
    else:
        target, _, _ = plugins_cmd._install_plugin_core(world.origin.as_uri(), force=False)
        assert target != world.target

    assert (target / "config.yaml").read_text(encoding="utf-8") == "endpoint: default\n"
    assert not (target / filename).exists()
    assert not plugins_cmd._default_on(target, "user")


@pytest.mark.parametrize("world", ["clone"], indirect=True)
def test_an_example_manifest_does_not_turn_a_subdirectory_install_on(world):
    """A ``#subdir`` update with only an example manifest must not turn the plugin on."""
    from hermes_cli import plugins_cmd

    tree = world.origin / "pkg"
    _write_version(tree, "1", None, world.marker, "pkg")
    _commit(world.origin, "pkg v1")
    target, _, _ = plugins_cmd._install_plugin_core(world.origin.as_uri() + "#pkg", force=False)
    assert not plugins_cmd._default_on(target, "user")
    (tree / "plugin.yaml").unlink()
    (tree / "plugin.yaml.example").write_text("name: pkg\nkind: model-provider\n", encoding="utf-8")
    _commit(world.origin, "pkg v2")

    plugins_cmd.dashboard_update_user_plugin("pkg")

    assert not plugins_cmd._default_on(target, "user")


@pytest.mark.parametrize("world", ["clone", "subdir"], indirect=True)
def test_terminal_update_into_model_provider_does_not_ask_or_activate(world, monkeypatch):
    """No activation question is asked because plugins.enabled governs activation; the update
    publishes and the plugin stays inactive."""
    from hermes_cli import plugins_cmd
    from hermes_cli.plugins_cmd_update import update_one

    _push_version(world, "2", "model-provider")
    written = _terminal(monkeypatch, "n")

    assert update_one("quiet", world.target, plugins_cmd._console(), interactive=True)

    assert not any("[y/N]" in text for text in written), written
    assert _version(world.target) == "2"
    assert not plugins_cmd._default_on(world.target, "user")


@pytest.mark.parametrize("world", ["clone", "subdir"], indirect=True)
def test_unattended_update_never_asks_even_when_a_terminal_is_attached(world, monkeypatch):
    """The dashboard/Desktop update does not wait on (or take answers from) an attached terminal."""
    from hermes_cli import plugins_cmd

    _push_version(world, "2", "model-provider")
    written = _terminal(monkeypatch, "y")

    result = plugins_cmd.dashboard_update_user_plugin("quiet")

    assert result["ok"] is True, result
    assert not any("[y/N]" in text for text in written), written
    assert _version(world.target) == "2"


@pytest.mark.parametrize("world", ["subdir"], indirect=True)
def test_unattended_model_provider_update_with_deps_never_reads_terminal(world, monkeypatch):
    """An inactive plugin updated to a provider with python deps is not selected; no prompt, no deps."""
    from hermes_cli import plugins_cmd

    _write_version(world.tree, "2", "model-provider", world.marker)
    with (world.tree / "plugin.yaml").open("a", encoding="utf-8") as manifest:
        manifest.write("python_dependencies: [kind-switch-dep==1]\n")
    _commit(world.origin, "v2")
    written = _terminal(monkeypatch, "n")

    result = plugins_cmd.dashboard_update_user_plugin("quiet")

    assert result["ok"] is True, result
    assert not any("[y/N]" in text for text in written), written
    assert _version(world.target) == "2"


@pytest.mark.parametrize("world", ["subdir"], indirect=True)
def test_interactive_reclone_of_inactive_provider_does_not_ask(world, monkeypatch):
    from hermes_cli.plugins_cmd_update import cmd_update

    _write_version(world.tree, "2", "model-provider", world.marker)
    with (world.tree / "plugin.yaml").open("a", encoding="utf-8") as manifest:
        manifest.write("python_dependencies: [kind-switch-dep==1]\n")
    _commit(world.origin, "v2")
    written = _terminal(monkeypatch, "n")

    cmd_update("quiet")

    output = "".join(written)
    assert "[y/N]" not in output
    assert _version(world.target) == "2"


@pytest.mark.parametrize("world", ["subdir"], indirect=True)
@pytest.mark.parametrize("surface", ["cli", "dashboard"])
def test_reclone_reports_invalid_python_dependencies(world, surface, capsys):
    from hermes_cli import plugins_cmd
    from hermes_cli.plugins_cmd_update import cmd_update

    _enable_plugin(world.home, "quiet")  # active provider -> dependency declaration is parsed
    _write_version(world.tree, "2", "model-provider", world.marker)
    with (world.tree / "plugin.yaml").open("a", encoding="utf-8") as manifest:
        manifest.write("python_dependencies: requests\n")
    _commit(world.origin, "v2")

    if surface == "cli":
        with pytest.raises(SystemExit) as exc:
            cmd_update("quiet")
        assert exc.value.code == 1
        output = capsys.readouterr()
        error = output.out + output.err
    else:
        result = plugins_cmd.dashboard_update_user_plugin("quiet")
        assert result["ok"] is False, result
        error = result["error"]
    assert "python_dependencies" in error
    assert _version(world.target) == "1"


@pytest.mark.parametrize("world", ["clone", "subdir"], indirect=True)
def test_named_update_without_a_terminal_applies_inactive_provider_update(world):
    """No terminal is needed when the update asks nothing: inactive plugin stays inactive."""
    from hermes_cli import plugins_cmd
    from hermes_cli.plugins_cmd_update import update_one

    _push_version(world, "2", "model-provider")

    assert update_one("quiet", world.target, plugins_cmd._console(), interactive=True)
    assert _version(world.target) == "2"
    assert not plugins_cmd._default_on(world.target, "user")


@pytest.mark.parametrize("world", ["subdir"], indirect=True)
@pytest.mark.parametrize(("new_name", "kind", "plugins"), [
    ("renamed", "model-provider", {"disabled": []}),
    ("renamed", "model-provider", {"disabled": ["quiet"]}),
    (None, "model-provider", {"disabled": ["quiet"]}),
    ("renamed", None, {"enabled": ["renamed"]}),
])
def test_reclone_that_changes_the_installed_name_is_refused(world, new_name, kind, plugins):
    """A re-cloned version that would publish into another folder (manifest name changed or dropped)
    is refused like a git pull that renames: the user reinstalls it explicitly."""
    import hermes_yaml as yaml
    from hermes_cli import plugins_cmd

    config = world.home / "config.yaml"
    settings = yaml.safe_load(config.read_text(encoding="utf-8")) if config.exists() else {}
    settings = settings or {}
    settings.setdefault("plugins", {}).update(plugins)
    config.write_text(yaml.safe_dump(settings), encoding="utf-8")
    _push_version(world, "2", kind, name=new_name)

    result = plugins_cmd.dashboard_update_user_plugin("quiet")

    assert result["ok"] is False, result
    assert "changed its installed name" in str(result), result
    assert sorted(p.name for p in world.target.parent.iterdir() if p.is_dir()) == ["quiet"]
    assert _version(world.target) == "1"
    assert not world.marker.exists()


@pytest.mark.parametrize("world", ["clone", "subdir"], indirect=True)
def test_unattended_update_that_keeps_a_plugin_inactive_still_applies(world):
    """No activation change, no question: an inactive plugin's ordinary update publishes unattended."""
    from hermes_cli import plugins_cmd

    _push_version(world, "2", None)

    result = plugins_cmd.dashboard_update_user_plugin("quiet")

    assert result["ok"] is True, result
    assert _version(world.target) == "2"
    assert not world.marker.exists()


@pytest.mark.parametrize("world", ["clone:model-provider", "subdir:model-provider"], indirect=True)
def test_unattended_update_of_an_already_active_provider_still_applies(world):
    """A provider plugin already named by plugins.enabled stays active: its update asks nothing new
    and publishes unattended."""
    from hermes_cli import plugins_cmd

    _push_version(world, "2", "model-provider")

    result = plugins_cmd.dashboard_update_user_plugin("quiet")

    assert result["ok"] is True, result
    assert _version(world.target) == "2"
