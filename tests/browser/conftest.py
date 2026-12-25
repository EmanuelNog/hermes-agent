"""Shared fixtures for tests/browser/.

These tests lived in tests/tools/ and ran under its autouse fixtures, which keep the host's Chromium download,
browser-harness install, shared socket dirs and Bot Desktop out of every test. pytest registers the fixtures this
module imports, so both folders share one definition.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.tools.conftest import (
    _clear_web_result_cache,
    _materialize_mcp_sdk_symbols,
    _no_chromium_download,
    _no_host_bot_desktop_autostart,
    _no_host_browser_use_cli,
    _no_shared_temp_socket_dirs,
)

# The real Hermes home(s) this checkout's live host services use (bu-chrome, a desktop
# gateway, ...). A test that scans live processes must not trip the real-home I/O guard on
# the argv of one of those processes — hide them from the scan instead of reading their
# config/profile paths. Captured at import (before any test patches Path.home/HERMES_HOME).
_REAL_HERMES_ROOTS = tuple(sorted({
    os.path.normcase(os.path.abspath(str(Path.home() / ".hermes"))),
    *(
        [os.path.normcase(os.path.abspath(os.path.expanduser(v)))]
        if (v := os.environ.get("HERMES_HOME", "")).strip() else []
    ),
}))


def _is_real_home_browser_arg(arg: str) -> bool:
    """True when a ``--user-data-dir=`` token names a profile under a real Hermes home."""
    if not arg.startswith("--user-data-dir="):
        return False
    value = arg.split("=", 1)[1].strip()
    if not value:
        return False
    candidate = os.path.normcase(os.path.abspath(os.path.expanduser(value)))
    return any(candidate == root or candidate.startswith(root + os.sep)
               for root in _REAL_HERMES_ROOTS)


@pytest.fixture(autouse=True)
def _no_host_browser_processes(monkeypatch):
    """Hide the host's running Chromium/bu-chrome processes from launcher process scans.

    ``browser.launcher._pid_naming_dir`` walks every process's argv and realpaths the
    ``--user-data-dir=`` each one names. When the host runs bu-chrome (or any Hermes-hosted
    browser) under the real ``~/.hermes``, that read-only path resolution trips the
    real-home I/O guard even though the test is scanning for its own temporary profile.
    Filter those processes out of ``psutil.process_iter`` so tests still see their own
    fake browsers while never resolving the host's live profile paths.
    """
    try:
        import psutil
    except Exception:
        yield
        return

    original = psutil.process_iter

    def _host_browser(proc) -> bool:
        try:
            args = proc.cmdline()
        except Exception:
            return False
        return any(_is_real_home_browser_arg(tok) for tok in args)

    def process_iter(attrs=None, ad_value=None):
        iterator = (
            original(attrs=attrs, ad_value=ad_value) if attrs is not None or ad_value is not None
            else original()
        )
        for proc in iterator:
            if not _host_browser(proc):
                yield proc

    monkeypatch.setattr(psutil, "process_iter", process_iter)
    yield


@pytest.fixture(autouse=True)
def _no_host_install_probe(monkeypatch):
    """Keep ``pm``'s install-store probe off the real home when the checkout lives inside it.

    ``owning_home_root`` probes ``<checkout parent>/installs/<key>/facts.json``. On a default
    install the checkout is ``~/.hermes/hermes-agent``, so that probe stats the real guarded
    home before the test's isolated HERMES_HOME applies. Browser tests never need the host's
    pm store: answer "no separate owning root" so the isolated default root is used.
    """
    try:
        from pm import environments as pm_environments
    except Exception:
        yield
        return
    monkeypatch.setattr(pm_environments, "owning_home_root", lambda _root: None)
    yield
