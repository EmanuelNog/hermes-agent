"""Guards for ``hermes config set`` writes that would be unreadable once on disk: a single-segment
key overwriting a whole config section, and a dotted KEY split inside a flat scalar mapping.

Split out of :mod:`hermes_cli.config` (code-health size ratchet); ``set_config_value`` and
``_set_nested`` late-import it.
"""

from __future__ import annotations

import sys
from typing import Any, Dict, Optional

from hermes_cli.config_defaults import DEFAULT_CONFIG

# Free-form mappings whose READERS convert every value (``{str(k): float(v) for ... .items()}``,
# agent/agent_init.py): one entry per user-chosen KEY, dots included. The key is the verbatim model
# id, so a dot there is never a nesting separator and a mapping value is a document no reader can
# parse — both are refused instead of written (chk-n5va.176).
_SCALAR_VALUED_MAPPINGS = {"compression.model_thresholds": "float"}

# Container roots absent from DEFAULT_CONFIG whose shape is nonetheless fixed by their readers,
# so the guardrail holds before anything is on disk (#114471: `model.aliases notamap`).
KNOWN_CONTAINER_TYPES = {
    "custom_providers": "list",
    "providers": "mapping",
    "model.aliases": "mapping",
    "model_aliases": "mapping",
    # Omitted from DEFAULT_CONFIG on purpose (an empty default would clobber a user allow-list),
    # so without these rows `config set plugins.enabled foo` stored a string every reader ignored.
    "plugins.enabled": "list",
    "plugins.disabled": "list",
    "model_catalog.excluded_providers": "list",
}
# List slots whose readers go through ``parse_config_string_list``: a bare name is one entry.
SCALAR_AS_ONE_ITEM_LIST_KEYS = frozenset({"agent.disabled_toolsets", "skills.disabled"})


def _expected_container_type(key: str, user_config: dict[str, Any]) -> Optional[str]:
    """``"list"`` / ``"mapping"`` when the schema (``DEFAULT_CONFIG``, the known-container table,
    or the value already on disk) fixes *key* to a container; ``None`` for scalars and open paths.
    A single-segment key that is a mapping *section* in the schema skips the lookup: replacing a
    whole section is ``_guard_section_overwrite``'s call (``--force``, the bare ``model`` shorthand)."""
    from hermes_cli.config import _get_nested, _split_key_path, cfg_get

    parts = _split_key_path(key)
    schema_node = cfg_get(DEFAULT_CONFIG, *parts)
    if len(parts) == 1 and isinstance(schema_node, dict):
        schema_node = None
    existing = _get_nested(user_config, key)
    for node in (schema_node, KNOWN_CONTAINER_TYPES.get(key), existing):
        if isinstance(node, dict) or node == "mapping":
            return "mapping"
        if isinstance(node, list) or node == "list":
            return "list"
    return None


def refuse_container_type_mismatch(key: str, value: Any, user_config: dict[str, Any], force: bool) -> Any:
    """Hard guardrail: never store a value of the wrong shape where the schema wants a list or a
    mapping — every reader would ignore it while ``config get`` echoed it back. ``--force`` keeps
    its documented meaning (replace a whole mapping section); a non-list in a list slot is never
    readable, so it has no override. Returns the value to store: a bare name for a
    ``parse_config_string_list``-read slot becomes a one-item list."""
    from hermes_cli.config import _exit_invalid

    expected = _expected_container_type(key, user_config)
    if expected is None:
        return value
    if expected == "list" and isinstance(value, str) and key in SCALAR_AS_ONE_ITEM_LIST_KEYS:
        return [value]
    ok = isinstance(value, list) if expected == "list" else isinstance(value, dict)
    if ok or (expected == "mapping" and force):
        return value
    got = type(value).__name__ if not isinstance(value, str) else "string"
    literal = "[item, ...]" if expected == "list" else "{key: value}"
    _exit_invalid(
        f"✗ Cannot set '{key}': it must be a {expected}, got a {got} — nothing was written.\n"
        f"  Pass a YAML/JSON literal, e.g.:\n    hermes config set {key} '{literal}'\n"
        "  or edit config.yaml directly.")


def _guard_section_overwrite(key: str, value: Any, user_config: dict[str, Any], force: bool) -> str:
    """Refuse (or with ``force`` allow) a single-segment key overwriting a mapping with a scalar.
    Bare ``model`` is a documented shorthand — redirected to ``model.default`` so siblings survive;
    a list (or a mapping over an existing section) under it is refused without ``force``.
    Returns the (possibly redirected) key."""
    from hermes_cli.config import _exit_invalid
    existing = user_config.get(key)
    kind = "mapping" if isinstance(value, dict) else "list"
    # Containers under the model-id shorthand have no reader slot (#131435).
    if key == "model" and not force and (
            isinstance(value, list) or (isinstance(value, dict) and isinstance(existing, dict))):
        _exit_invalid(
            f"✗ Cannot set 'model' to a {kind} — "
            "the bare 'model' shorthand takes a model id, and a container value has no "
            "slot there.\n"
            "  Set the section's keys individually instead:\n"
            "    hermes config set model.provider <provider>\n"
            "    hermes config set model.default <model-id>\n"
            "  Or replace the whole section deliberately:\n"
            "    hermes config set --force model '{provider: <provider>, default: <model-id>}'")
    if "." in key or not isinstance(existing, dict):
        return key
    if key == "model":
        if force:
            what = f"the given {kind}" if isinstance(value, (dict, list)) else "a scalar"
            print(
                f"⚠ Replacing entire 'model' section with {what} "
                f"(discarding {len(existing)} existing sub-key(s))")
            return key
        print(
            f"✓ Redirecting bare 'model' to 'model.default' "
            f"(preserving {len(existing)} existing model sub-key(s))")
        return "model.default"
    if force:
        return key
    sub = [k for k in existing if isinstance(k, str)]
    err = [
        f"✗ Cannot set '{key}' to a scalar — '{key}' is a "
        f"configuration section with {len(sub)} sub-key(s)."]
    if sub:
        err.append(f"  Sub-keys: {', '.join(sub[:8])}")
        if len(sub) > 8:
            err.append(f"  ... and {len(sub) - 8} more")
    err += [
        "  Use a dotted path to set a specific leaf key:",
        f"    hermes config set {key}.<sub-key> <value>",
        "  Or use --force to replace the entire section:",
        f"    hermes config set --force {key} {value!r}"]
    print("\n".join(err), file=sys.stderr)
    sys.exit(1)


def _schema_declares_free_form(path: list) -> bool:
    """True when ``DEFAULT_CONFIG`` reaches *path* and declares ``{}`` there — a mapping whose keys
    are the user's own, so the schema can say nothing about them."""
    node: Any = DEFAULT_CONFIG
    for seg in path:
        if not isinstance(node, dict) or seg not in node:
            return False
        node = node[seg]
    return node == {}


def flat_scalar_mapping(path: list, container: dict) -> Optional[str]:
    """What a reader expects per key when *container* — reached at dotted *path* — holds ONE scalar
    per free-form key, else None. Two proofs, either one is enough: the reader's declared contract
    (``_SCALAR_VALUED_MAPPINGS``), and a mapping the schema declares free-form that already holds
    scalars only on disk.

    Such a key is the user's own name and may contain a dot
    (``compression.model_thresholds.Qwen3.6-35B-A3B-UD-IQ4_XS-MTP``), so splitting it writes a
    nested dict where every reader iterates ``.items()`` expecting one scalar per key: the resolver
    raises on ``float(<dict>)``, and agent_init's type filter drops the override silently — the user
    "set" a threshold that never applies (chk-n5va.176). A populated schema section is exempt:
    nesting under it is exactly how its sub-keys are set.
    """
    declared = _SCALAR_VALUED_MAPPINGS.get(".".join(path))
    if declared:
        return declared
    if not path or not container:
        return None
    if not _schema_declares_free_form(path):
        return None
    if all(not isinstance(v, (dict, list)) for v in container.values()):
        return "value"
    return None


def flat_mapping_split_refusal(dotted_key: str, path: list, remaining: list, expected: str) -> ValueError:
    """The refusal for a write that would split a dotted KEY inside a flat scalar mapping."""
    parent = ".".join(path)
    leaf = ".".join(remaining)
    escaped = "\\.".join(remaining)
    return ValueError(
        f"Refusing to split {dotted_key!r}: '{parent}' maps one key to one {expected}, so "
        f"'{leaf}' is a single key containing a dot — not a nested path. Written nested it stores "
        f"a mapping where every reader expects a {expected}, so the value would never apply.\n"
        f"  Escape the dots: {parent}.{escaped}")


def refuse_mapping_in_scalar_slot(key: str, value: Any) -> None:
    """A ``_SCALAR_VALUED_MAPPINGS`` entry takes one scalar per user-chosen key, so a mapping or
    list value there is unreadable (``float({'ratio': 0.5})``) — refuse before writing
    (chk-n5va.176). The dotted-key split of such a key is refused in ``_set_nested``."""
    from hermes_cli.config import _exit_invalid, _split_key_path

    parent = ".".join(_split_key_path(key)[:-1])
    expected = _SCALAR_VALUED_MAPPINGS.get(parent)
    if expected and isinstance(value, (dict, list)):
        _exit_invalid(
            f"✗ Cannot set '{key}': '{parent}' maps one key to one {expected} — "
            f"got a {type(value).__name__}, nothing was written.\n"
            f"  Pass a single {expected} value (escape a '.' that belongs to the key).")
