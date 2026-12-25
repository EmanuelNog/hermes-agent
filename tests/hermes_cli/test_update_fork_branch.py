"""`hermes update` on a fork checkout follows the branch that is checked out (br-63nd3).

The `main` channel means "this checkout's branch". A fork parked on `custom-main` was
offered upstream's own origin/main — months behind — so the downgrade guard refused the
update forever. resolve_source_target is the shared resolver behind `update` and
`update --check`; official installs default to `stable` and never take this path.
"""
import subprocess

from hermes_cli.source_releases import resolve_source_target


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _repo(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-b", "main")
    git(origin, "config", "user.name", "Fixture")
    git(origin, "config", "user.email", "fixture@example.invalid")
    git(origin, "config", "commit.gpgsign", "false")
    (origin / "f.txt").write_text("one")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "one")
    git(origin, "checkout", "-b", "custom-main")
    (origin / "f.txt").write_text("two")
    git(origin, "commit", "-am", "two")
    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", str(origin), str(checkout))
    return checkout


REPO = "EmanuelNog/hermes-agent"


def test_main_channel_follows_the_checked_out_fork_branch(tmp_path):
    checkout = _repo(tmp_path)
    git(checkout, "checkout", "custom-main")
    target = resolve_source_target("main", ["git"], checkout, repository=REPO)
    assert target.branch == "custom-main"
    assert target.commit is None


def test_main_channel_on_branch_main_is_unchanged(tmp_path):
    checkout = _repo(tmp_path)
    git(checkout, "checkout", "main")
    target = resolve_source_target("main", ["git"], checkout, repository=REPO)
    assert target.branch == "main"


def test_main_channel_detached_or_no_git_falls_back_to_main(tmp_path):
    checkout = _repo(tmp_path)
    git(checkout, "checkout", "--detach", "HEAD")
    assert resolve_source_target("main", ["git"], checkout, repository=REPO).branch == "main"
    assert resolve_source_target("main").branch == "main"
