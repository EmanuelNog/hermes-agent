"""``/plan`` — build the plan-mode prompt: a saved markdown implementation plan, no execution.

A first-class built-in with no engine and no model-tool footprint: every surface
feeds :func:`build_plan_prompt` to the agent as a normal turn (like ``/learn``),
so system prompt and history stay untouched (prompt-cache safe).
"""

from __future__ import annotations

# Ground rules + authoring craft (writing-craft adapted from obra/superpowers).
_PLAN_MODE_RULES = """\
For this turn, you are in PLAN MODE — planning only.

- Do not implement code.
- Do not edit project files except the plan markdown file itself.
- Do not run mutating terminal commands, commit, push, or perform external
  actions.
- You may inspect the repo or other context with read-only commands/tools
  when needed.
- A plan is bound to ONE project. Before writing, seek the project folder the
  plan belongs to: a project is the repo the plan will change — on this fleet
  a repo under `~/Projects/<name>`, identified by its folder name, README.md
  and AGENTS.md — or the active workspace itself when that workspace IS that
  repo. Match the task's own words against those folders first.
- If the project is already known, use it WITHOUT asking: the active workspace
  IS that project repo (you are already working on it), or the task names
  exactly one existing project.
- Otherwise — the workspace is not a project repo, no existing project
  matches, more than one could own the task, or it sounds like something new
  — ASK the user with the clarify tool BEFORE writing anything: does this
  plan belong to <the concrete candidate project(s), with their paths> or is
  it a NEW project (and what is its name)? Never pick a folder silently.
- Your deliverable is a markdown plan saved WITH that project repo, at
  `docs/planning/YYYY-MM-DD-slug.md` inside it (create the directory if
  needed; Hermes file tools are backend-aware, so the relative path keeps
  the plan with its repo on local, docker, ssh, modal, and daytona
  backends). Only when the plan is Hermes-config or fleet work owned by the
  Hermes config repo does it go to `~/.hermes/plans/YYYY-MM-DD_<slug>.md`. If
  the runtime provides a specific target path, use that exact path instead.
"""

_PLAN_CRAFT = """\
Write the plan for an implementer with zero context for the codebase and
questionable taste. A good plan makes implementation obvious — if someone has
to guess, the plan is incomplete.

Structure (include the sections that are relevant):
- Goal — one sentence.
- Current context / assumptions.
- Architecture / proposed approach — 2-3 sentences.
- Step-by-step tasks. Each task is bite-sized (2-5 minutes of focused work),
  names exact file paths (`src/models/user.py`, not "the model file"),
  includes complete copy-pasteable code where code is needed, and exact
  commands with expected output for verification.
- Tests / validation — for code tasks, follow the TDD cycle per task: write
  the failing test, run it to verify failure, implement minimally, run to
  verify pass, commit.
- Risks, tradeoffs, and open questions.

Principles: DRY, YAGNI, TDD, frequent commits. Avoid vague tasks ("add
authentication"), incomplete code ("add validation here"), and unverifiable
steps ("test it works" — instead: the exact command and its expected output).

Interaction style:
- If the request is clear enough, write the plan directly.
- If it is genuinely underspecified, ask a brief clarifying question instead
  of guessing.
- After saving the plan, reply briefly with what you planned and the saved
  path, and offer to execute it (e.g. via subagent-driven development) —
  but do not start executing in this turn.
"""


def build_plan_prompt(task: str = "") -> str:
    """Build the plan-mode prompt; empty *task* asks the agent to infer it from conversation context.

    See #36821.
    """
    task = (task or "").strip()
    task_block = f"Task to plan:\n{task}\n" if task else (
        "No explicit task was given with /plan — infer the task from the "
        "current conversation context (the thing we have been discussing "
        "or working toward). If the conversation does not imply a task, ask a brief clarifying question.\n"
    )
    return "[/plan — plan mode]\n\n" + _PLAN_MODE_RULES + "\n" + task_block + "\n" + _PLAN_CRAFT
