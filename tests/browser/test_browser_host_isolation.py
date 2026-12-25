"""Host-isolation regressions for the browser launcher suites (chk-j3si.263).

Running the browser tests on a machine that is serving a live bu-chrome (or desktop
gateway browser) must not make every launcher scan trip the real-home I/O guard:
the process scan sees the host browser's ``--user-data-dir`` under the real
``~/.hermes`` and only needs to ignore it, not read it.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.mark.platforms("linux")
def test_live_host_browser_argv_is_hidden_from_launcher_scan(tmp_path):
    """A host process whose argv names a real-home profile is filtered out of the scan.

    Without the browser-conftest fixture, ``_pid_naming_dir`` would realpath the
    host process's ``--user-data-dir`` token and the real-home guard would fail the
    test even though the scan belongs to a temporary profile.
    """
    from browser import launcher

    real_home_profile = str(Path.home() / ".hermes" / "cache" / "browser-use" / "host-profile")
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)",
         f"--user-data-dir={real_home_profile}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Wait for the child to become visible in psutil's process list.
        import psutil
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if psutil.Process(proc.pid).cmdline():
                    break
            except psutil.Error:
                pass
            time.sleep(0.05)

        # The host path token is under the real home; scanning for a temporary profile
        # must skip it without resolving the real path (no AssertionError from the guard).
        assert launcher._pid_naming_dir(str(tmp_path / "profile")) is None
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_browser_runtime_executable_probe_does_not_read_real_install_store():
    """The browser runtime's pm probe must not stat the real home's installs dir."""
    from hermes_cli.browser_runtime import chromium_executable

    # No exception from the real-home I/O guard; None or a real path is both fine.
    exe = chromium_executable(allow_override=False)
    assert exe is None or isinstance(exe, str)
