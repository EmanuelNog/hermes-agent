"""Install-scoped dependency selection is readable before third-party imports."""
import json
from pathlib import Path

import pytest


def test_install_runtime_selection_is_scoped_and_read_only(tmp_path, monkeypatch):
    from pm import environments as runtime_paths

    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        (root / ".venv").mkdir(parents=True)
    assert runtime_paths.selected_venv(first) == first / ".venv"
    assert not home.exists()
    state = runtime_paths.install_state_dir(first)
    assert state != runtime_paths.install_state_dir(second)
    generation = state / "environments" / "candidate" / "venv"
    generation.mkdir(parents=True)
    (generation / "pyvenv.cfg").write_text("home = test\n")
    (state / "facts.json").write_text(json.dumps({
        "schema": 1, "packages": {"venv": {"environment": str(generation), "stamp": "verified"}},
    }))
    assert runtime_paths.selected_venv(first) == generation
    assert runtime_paths.selected_venv(second) == second / ".venv"
    monkeypatch.setenv("HERMES_HOME", str(home / "profiles" / "work"))
    assert runtime_paths.selected_venv(first) == generation


def test_boot_uses_one_selected_dependency_tree_in_fresh_process(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    from pm import environments as runtime_paths

    root = tmp_path / "repo"
    base = root / "venv"
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    state = runtime_paths.install_state_dir(root)
    selected = state / "environments" / "new" / "venv"
    def site_of(venv):
        return venv / ("Lib/site-packages" if os.name == "nt" else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
    for venv, version in [(base, "old"), (selected, "new")]:
        site = site_of(venv)
        site.mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text("home = test")
        (site / "probe_package.py").write_text(f"version = {version!r}")
    (site_of(base) / "base_only.py").write_text("version = 'must-not-leak'")
    (state / "facts.json").write_text(json.dumps({"schema": 1, "packages": {
        "venv": {"environment": str(selected)}
    }}))
    code = (
        "import sys; from pathlib import Path; from pm.environments import activate_dependencies; "
        "sys.path.insert(0, sys.argv[2]); activate_dependencies(Path(sys.argv[1])); "
        "import probe_package, importlib.util; print(probe_package.version); "
        "print(importlib.util.find_spec('base_only') is None)"
    )
    process = subprocess.run([sys.executable, "-c", code, str(root), str(site_of(base))],
                             env=dict(os.environ), text=True, capture_output=True, timeout=30, check=False)
    assert process.returncode == 0, process.stderr
    assert process.stdout.splitlines() == ["new", "True"]


def test_boot_puts_the_checkout_launcher_ahead_of_the_venvs_own_console_script(tmp_path, monkeypatch):
    """#124627: the venv's `hermes` console script is an editable install bound to the
    build-time source snapshot. A child resolving `hermes` off PATH must reach the
    checkout's own launcher, never that stale copy."""
    import os
    import subprocess
    import sys
    from pm import environments as runtime_paths

    root = tmp_path / "repo"
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    state = runtime_paths.install_state_dir(root)
    selected = state / "environments" / "new" / "venv"
    def site_of(venv):
        return venv / ("Lib/site-packages" if os.name == "nt" else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
    site_of(selected).mkdir(parents=True)
    (selected / "pyvenv.cfg").write_text("home = test")
    venv_bin = runtime_paths.venv_bin_dir(selected)
    venv_bin.mkdir(parents=True)
    checkout_bin = root / ".hermes" / "bin"
    checkout_bin.mkdir(parents=True)
    state.mkdir(parents=True, exist_ok=True)
    (state / "facts.json").write_text(json.dumps({"schema": 1, "packages": {
        "venv": {"environment": str(selected)}
    }}))
    code = (
        "import os, sys; from pathlib import Path; from pm.environments import activate_dependencies; "
        "activate_dependencies(Path(sys.argv[1])); print(os.environ.get('PATH', ''))"
    )
    process = subprocess.run([sys.executable, "-c", code, str(root)],
                             env=dict(os.environ), text=True, capture_output=True, timeout=30, check=False)
    assert process.returncode == 0, process.stderr
    entries = process.stdout.strip().split(os.pathsep)
    assert entries.index(str(checkout_bin)) < entries.index(str(venv_bin))


@pytest.mark.parametrize("command,allowed", [(["pm", "install", "--help"], True), (["pm", "doctor"], True),
    (["-p", "default", "pm", "repair"], True), (["chat"], False), (["chat", "pm", "install"], False)])
def test_broken_environment_keeps_explicit_repair_entry_reachable(tmp_path, monkeypatch, command, allowed):
    import os
    import subprocess
    import sys
    from pm.environments import OWN_PACKAGES_MARKER, runtime_facts_path

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    repo = Path(__file__).resolve().parents[2]
    record = runtime_facts_path(repo)
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"packages": {"venv": {"environment": str(tmp_path / "missing")}}}))
    code = "import sys; sys.argv = ['hermes', *sys.argv[1:]]; import hermes_bootstrap; print('bootstrap-ready')"
    # A launch, not a test-environment run: PM must take this child over (tests/conftest.py marks
    # every process it starts, and the boot leaves a marked one on its own packages).
    child_env = {k: v for k, v in os.environ.items() if k != OWN_PACKAGES_MARKER}
    result = subprocess.run([sys.executable, "-c", code, *command], env=child_env,
                            capture_output=True, text=True, timeout=30, check=False)
    assert (result.returncode == 0) is allowed, result.stderr
    if not allowed:
        assert "hermes pm repair" in result.stderr
        assert "Traceback" not in result.stderr


def test_manual_repair_bypasses_damaged_generation_activation(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    from pm.environments import install_state_dir, runtime_facts_path, site_packages

    repo = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    generation = install_state_dir(repo) / "environments" / "damaged"
    environment = generation / "venv"
    site_packages(environment).mkdir(parents=True)
    (environment / "pyvenv.cfg").write_text("home = test", encoding="utf-8")
    (generation / ".lease-managed").touch()
    damaged = install_state_dir(repo) / "leases" / "environments" / "damaged"
    damaged.parent.mkdir(parents=True)
    damaged.write_text("not a directory", encoding="utf-8")
    runtime_facts_path(repo).write_text(json.dumps({"schema": 1, "packages": {"venv": {
        "environment": str(environment), "extras": [], "stamp": "old",
    }}}), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(repo)}
    result = subprocess.run([sys.executable, "-S", "-m", "hermes_cli.main", "pm", "repair", "--help"],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert "hermes pm repair" in result.stdout


@pytest.mark.parametrize("interpreter", ["store", "venv"])
@pytest.mark.parametrize("with_state", [True, False])
def test_boot_never_activates_the_pre_pm_venv(tmp_path, monkeypatch, interpreter, with_state):
    """Nothing committed must not mean "load the in-tree venv": it was built for another
    interpreter, so PM's store Python lost every compiled module from it after an update."""
    import os
    import subprocess
    import sys
    from pm import environments as runtime_paths

    base_python = getattr(sys, "_base_executable", sys.executable)
    base_prefix = Path(sys.base_prefix).resolve()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    # The store interpreter is PM's: a non-venv Python living under the runtime dir.
    monkeypatch.setenv("HERMES_RUNTIME_DIR", str(base_prefix.parent))
    root = tmp_path / "repo"
    legacy = root / "venv"
    (legacy / "pyvenv.cfg").parent.mkdir(parents=True)
    (legacy / "pyvenv.cfg").write_text("home = test\n")
    runtime_paths.site_packages(legacy).mkdir(parents=True)
    (runtime_paths.site_packages(legacy) / "legacy_only.py").write_text("")
    if with_state:
        runtime_paths.install_state_dir(root).mkdir(parents=True)
    python = base_python
    if interpreter == "venv":
        subprocess.run([base_python, "-m", "venv", "--without-pip", str(tmp_path / "dev")], check=True, timeout=60)
        python = str(runtime_paths.venv_python(tmp_path / "dev"))
    repo = Path(__file__).resolve().parents[2]
    code = (
        "import sys, importlib.util; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
        "from pm.environments import activate_dependencies\n"
        "try:\n    activate_dependencies(Path(sys.argv[2]))\n"
        "except RuntimeError as exc:\n    print('refused:', exc); raise SystemExit(0)\n"
        "print('legacy importable:', importlib.util.find_spec('legacy_only') is not None)"
    )
    result = subprocess.run([python, "-I", "-c", code, str(repo), str(root)], env=dict(os.environ),
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    expected = ("refused: no dependency environment is committed" if interpreter == "store"
                else "legacy importable: False")
    assert result.stdout.strip().startswith(expected), result.stdout


def test_boot_leaves_a_foreign_venv_its_own_packages_and_interpreter(tmp_path, monkeypatch):
    """chk-n5va.91: the isolated test environment (and any child it starts, which inherits its
    ``OWN_PACKAGES_MARKER``) runs the checkout's code on the packages it booted with. Importing a
    boot module selected the committed generation for it anyway: ``prepare_launch`` re-exec'd the
    process into PM's store Python and ``activate_dependencies`` rewrote ``sys.path`` onto the
    generation, so ``importlib.metadata`` no longer found anything only the booted environment
    carried (pluggy's metadata killed every non-quiet pytest run — chk-n5va.90).
    """
    import os
    import subprocess
    import sys
    from pm import environments as runtime_paths

    repo = Path(__file__).resolve().parents[2]
    assert os.environ.get(runtime_paths.OWN_PACKAGES_MARKER), \
        "tests/conftest.py must mark the suite; this test reads that mark from the child env"
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    generation = runtime_paths.install_state_dir(repo) / "environments" / "g1" / "venv"
    generation_only = runtime_paths.site_packages(generation)
    generation_only.mkdir(parents=True)
    (generation / "pyvenv.cfg").write_text("home = test\n", encoding="utf-8")
    (generation_only / "generation_only.py").write_text("NAME = 'g1'\n", encoding="utf-8")
    runtime_paths.runtime_facts_path(repo).write_text(json.dumps({"schema": 1, "packages": {
        "venv": {"environment": str(generation), "extras": [], "stamp": "test"},
    }}), encoding="utf-8")

    foreign = tmp_path / "dev"
    subprocess.run([getattr(sys, "_base_executable", sys.executable), "-m", "venv",
                    "--without-pip", str(foreign)], check=True, timeout=120)
    own_packages = runtime_paths.site_packages(foreign)
    (own_packages / "own_package.py").write_text("NAME = 'own'\n", encoding="utf-8")
    dist_info = own_packages / "own_package-1.2.3.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: own-package\nVersion: 1.2.3\n", encoding="utf-8")
    code = (
        "import importlib.metadata as md, importlib.util, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import hermes_bootstrap\n"
        "print('version:', md.version('own-package'))\n"
        "print('generation selected:', importlib.util.find_spec('generation_only') is not None)\n"
        "print('relaunched:', getattr(sys, '_hermes_relaunched', False))\n"
        "print('prefix:', sys.prefix)\n"
    )
    result = subprocess.run([str(runtime_paths.venv_python(foreign)), "-c", code, str(repo)],
                            env={**os.environ, "PYTHONPATH": str(repo)},
                            capture_output=True, text=True, timeout=180, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "version: 1.2.3", "generation selected: False", "relaunched: False",
        f"prefix: {foreign}",
    ], result.stdout + result.stderr


@pytest.mark.parametrize("data", [[], {"packages": []}, {"packages": {"venv": []}}])
def test_malformed_selection_has_actionable_error(tmp_path, monkeypatch, data):
    from pm import environments as runtime_paths
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    record = runtime_paths.runtime_facts_path(tmp_path / "repo")
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps(data))
    with pytest.raises(RuntimeError, match="dependency environment"):
        runtime_paths.selected_venv(tmp_path / "repo")


@pytest.mark.parametrize("bad_path", ["outside", "missing"])
def test_invalid_selected_environment_never_silently_falls_back(tmp_path, monkeypatch, bad_path):
    from pm import environments as runtime_paths

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    root = tmp_path / "repo"
    (root / "venv").mkdir(parents=True)
    state = runtime_paths.install_state_dir(root)
    state.mkdir(parents=True)
    candidate = tmp_path / "outside" if bad_path == "outside" else state / "environments" / "missing"
    if bad_path == "outside":
        candidate.mkdir()
        (candidate / "pyvenv.cfg").write_text("home = test\n")
    (state / "facts.json").write_text(json.dumps({
        "schema": 1, "packages": {"venv": {"environment": str(candidate)}},
    }))
    with pytest.raises(RuntimeError, match="environment"):
        runtime_paths.selected_venv(root)


def _relaunch_fixture(tmp_path, monkeypatch):
    """A checkout with a base .venv and a recorded PM generation, plus a bare store python."""
    import pm
    from hermes_cli import _launchers, venv_sync
    from pm import environments as runtime_paths

    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_DISABLE_LAZY_INSTALLS", raising=False)
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("model: test\n", encoding="utf-8")
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname = 'example'\n", encoding="utf-8")
    (root / "install-stamp.json").write_text('{"updateMechanism": "self"}', encoding="utf-8")
    base_venv = root / ".venv"
    base_python = base_venv / "bin" / "python"
    base_python.parent.mkdir(parents=True)
    base_python.write_text("#!/bin/sh\n", encoding="utf-8")

    state = runtime_paths.install_state_dir(root)
    generation = state / "environments" / "g1" / "venv"
    gen_python = runtime_paths.venv_python(generation)
    gen_python.parent.mkdir(parents=True)
    gen_python.write_text("#!/bin/sh\n", encoding="utf-8")
    (generation / "pyvenv.cfg").write_text("home = test\n", encoding="utf-8")
    runtime_paths.runtime_facts_path(root).parent.mkdir(parents=True, exist_ok=True)
    runtime_paths.runtime_facts_path(root).write_text(json.dumps({
        "schema": 1, "packages": {"venv": {"environment": str(generation)}},
    }), encoding="utf-8")

    store_python = tmp_path / "tools" / "python-3.14.9" / "bin" / "python3"
    store_python.parent.mkdir(parents=True)
    store_python.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(pm, "venv_is_current", lambda **kw: True)
    monkeypatch.setattr(_launchers, "resolve_store_python", lambda *a, **k: store_python)
    published = []
    monkeypatch.setattr(venv_sync, "publish_launchers", lambda *a, **k: published.append(a))
    return root, base_venv, base_python, generation, gen_python, store_python, published


def test_launch_from_checkout_venv_relaunches_into_the_managed_environment(tmp_path, monkeypatch):
    """chk-q1lug: `.venv/bin/python -c 'import agent.agent_init'` died on ruamel.

    The in-tree `.venv` is the checkout's own venv (it carries the deps), but
    prepare_launch compared it to the bare PM store Python, saw a different
    sys.prefix, and re-exec'd into the store Python with `-I` — which carries
    no ruamel and never runs activation before the user's import. A launch
    from one of the checkout's own venvs must resolve the managed dependency
    environment's interpreter instead.
    """
    import sys
    from hermes_cli import venv_sync

    root, base_venv, base_python, _gen, gen_python, store_python, published = _relaunch_fixture(
        tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "prefix", str(base_venv))
    monkeypatch.setattr(sys, "executable", str(base_python))
    target = venv_sync.prepare_launch(root, [])
    assert target == gen_python, "the managed venv interpreter carries the dependencies"
    assert target != store_python
    assert published, "a different interpreter still publishes launchers once"


def test_launch_from_the_generation_venv_does_not_relaunch_again(tmp_path, monkeypatch):
    import sys
    from hermes_cli import venv_sync

    root, _base, _base_python, gen_venv, gen_python, _store, _published = _relaunch_fixture(
        tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "prefix", str(gen_venv))
    monkeypatch.setattr(sys, "executable", str(gen_python))
    assert venv_sync.prepare_launch(root, []) is None


def test_launch_from_a_foreign_interpreter_keeps_the_store_python(tmp_path, monkeypatch):
    import sys
    from hermes_cli import venv_sync

    root, _base, _base_python, _gen, _gen_python, store_python, _published = _relaunch_fixture(
        tmp_path, monkeypatch)
    foreign = tmp_path / "foreign" / "venv"
    foreign.mkdir(parents=True)
    (foreign / "bin").mkdir()
    foreign_python = foreign / "bin" / "python"
    foreign_python.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(foreign))
    monkeypatch.setattr(sys, "executable", str(foreign_python))
    assert venv_sync.prepare_launch(root, []) == store_python
