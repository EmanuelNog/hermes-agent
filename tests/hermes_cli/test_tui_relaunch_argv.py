"""`/relaunch` (TUI exit code 43): the command that replaces the client with a fresh one on the
same session, so a rebuilt ui-tui bundle is what runs next.

``program_resume.resume_argv`` is the authority (launcher, profile, bypass flags). It declines a
home it cannot name for a FRESH environment; an in-place exec keeps the environment, so that case
still relaunches with a bare ``--tui --resume``. A named gateway (the dashboard's ``/chat``) has no
relaunch: a fresh launch would open this machine's store instead.
"""

import pytest


def test_uses_program_resume_when_it_can_name_the_launch(monkeypatch):
    from hermes_cli import main_tui_launch

    monkeypatch.setattr(
        "hermes_cli.program_resume.resume_argv",
        lambda sid, surface="cli", *flags: ("/opt/hermes/bin/hermes", "-p", "work", "--tui", "--resume", sid),
    )

    assert main_tui_launch.tui_relaunch_argv("sid-1") == [
        "/opt/hermes/bin/hermes",
        "-p",
        "work",
        "--tui",
        "--resume",
        "sid-1",
    ]


def test_a_named_gateway_has_no_relaunch(monkeypatch):
    from hermes_cli import main_tui_launch

    monkeypatch.setattr("hermes_cli.program_resume.resume_argv", lambda *args, **kwargs: None)
    monkeypatch.setenv("HERMES_TUI_GATEWAY_URL", "ws://gateway.test/api/ws")

    assert main_tui_launch.tui_relaunch_argv("sid-1") is None


def test_an_unnamable_home_still_relaunches_in_place(monkeypatch):
    from hermes_cli import main_tui_launch

    monkeypatch.delenv("HERMES_TUI_GATEWAY_URL", raising=False)
    monkeypatch.setattr("hermes_cli.program_resume.resume_argv", lambda *args, **kwargs: None)
    monkeypatch.setattr("hermes_cli.program_resume.bypass_flags", lambda *args, **kwargs: ())

    argv = main_tui_launch.tui_relaunch_argv("sid-1")

    assert argv is not None
    assert argv[-3:] == ["--tui", "--resume", "sid-1"]


def test_a_fresh_client_relaunches_without_resume(monkeypatch):
    from hermes_cli import main_tui_launch

    monkeypatch.setattr(
        "hermes_cli.program_resume.resume_argv", lambda sid, surface="cli", *flags: ("hermes", "--tui")
    )

    assert main_tui_launch.tui_relaunch_argv(None) == ["hermes", "--tui"]


@pytest.mark.platforms("posix")
def test_relaunch_argv_execs_the_given_command_line(monkeypatch):
    """``relaunch_argv`` is the full-argv twin of ``relaunch``: same housekeeping, then exec."""
    from hermes_cli import relaunch as relaunch_mod

    seen: dict[str, object] = {}
    monkeypatch.setattr(relaunch_mod.os, "execvp", lambda file, argv: seen.update(file=file, argv=argv))
    monkeypatch.setattr("hermes_cli.terminal_notify.restore_osc7577_token", lambda: None)
    monkeypatch.setattr("hermes_cli.cpu_profile.write_cpu_profile", lambda: None)
    monkeypatch.setattr("hermes_cli.observability.shared_metrics_startup.mark_in_place_relaunch", lambda: None)

    relaunch_mod.relaunch_argv(["/opt/hermes/bin/hermes", "--tui", "--resume", "sid-1"])

    assert seen == {
        "file": "/opt/hermes/bin/hermes",
        "argv": ["/opt/hermes/bin/hermes", "--tui", "--resume", "sid-1"],
    }
