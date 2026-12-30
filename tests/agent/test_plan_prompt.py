"""Tests for the built-in /plan command (formerly the bundled `plan` skill).

Covers the shared prompt builder (agent.plan_prompt.build_plan_prompt) and the
registry wiring that makes /plan a first-class command on every surface —
CLI, gateway messengers, and TUI. The skill-to-builtin move exists precisely
so /plan survives the Telegram/Discord command-menu caps that trimmed it as
an alphabetical skill entry.
"""

from agent.plan_prompt import build_plan_prompt
from session_rules.prompt_commands import typed_prompt_command

class TestBuildPlanPrompt:
    def test_task_is_included_verbatim(self):
        task = "migrate the auth provider to OIDC with zero downtime"
        prompt = build_plan_prompt(task)
        assert task in prompt

    def test_plan_is_bound_to_a_project_and_saved_in_that_repo(self):
        prompt = build_plan_prompt("add a cache to the image loader")
        # It must tell the agent to FIND the project folder and save the plan there…
        assert "A plan is bound to ONE project" in prompt
        assert "seek the project folder" in prompt
        assert "docs/planning/YYYY-MM-DD-slug.md" in prompt
        # …without asking when the project is already known (workspace IS the repo, or one match)…
        assert "If the project is already known, use it WITHOUT asking" in prompt
        assert "you are already working on it" in prompt
        # …and never silently pick a folder when the owner is ambiguous.
        assert "Otherwise — the workspace is not a project repo" in prompt
        assert "clarify tool" in prompt
        assert "a NEW project (and what is its name)" in prompt
        # The old central-only deliverable is gone (the config repo stays the one exception).
        assert "saved inside the active workspace under" not in prompt
        assert "~/.hermes/plans/YYYY-MM-DD_<slug>.md" in prompt

    def test_the_rewritten_prompt_still_projects_back_to_the_typed_command(self):
        # Transcripts read the /plan turn back as what the user typed.
        prompt = build_plan_prompt("add a cache\n\nto the image loader")
        assert typed_prompt_command(prompt) == "/plan add a cache\n\nto the image loader"
        assert typed_prompt_command(build_plan_prompt("")) == "/plan"

class TestPlanRegistryWiring:
    def test_plan_is_registered_and_resolves(self):
        from hermes_cli.commands import resolve_command

        cmd = resolve_command("plan")
        assert cmd is not None
        assert cmd.name == "plan"
