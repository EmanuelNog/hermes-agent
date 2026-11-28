"""Regression tests for dotted config key names (#84064 bug class).

Every issue in the family has a distinct repro shape, all rooted in the same
unescaped ``key.split(".")``:

* #84064 — ``providers.<name>.models.<model-with-dot>`` phantom siblings,
  plus read-path (``config get``) and unset-path breakage.
* #80006 — Matrix room IDs with dots under ``matrix.channel_prompts``.
* #91095 — creation targets under a ``custom_providers`` list index where the
  dotted model key already exists (``custom_providers.0.models.qwen3.5:4b``).
* #91607 — ``model_overrides.zai.glm-5.3`` via
  ``utils.files.atomic_roundtrip_yaml_update`` (a second split site).
* #99124 — dotted leaf keys (``glm-5.3-flash``) across set/get/unset.

Two complementary behaviors are covered:

1. Backslash escaping via ``_split_key_path`` (carrier PR #84152).
2. Greedy literal-key matching + loud phantom-sibling refusal, because dotted
   model IDs are the norm and users won't know the escape syntax exists.
"""

import argparse
import os
from unittest.mock import patch

import pytest
import hermes_yaml as yaml

from hermes_cli.config import (
    _MISSING,
    _get_nested,
    _set_nested,
    _unset_nested,
    config_command,
    set_config_value,
)


@pytest.fixture(autouse=True)
def _isolated_hermes_home(tmp_path):
    """Point HERMES_HOME at a temp dir so tests never touch real config."""
    env_file = tmp_path / ".env"
    env_file.touch()
    with patch.dict(os.environ, {"HERMES_HOME": str(tmp_path)}):
        yield tmp_path


def _write_config(tmp_path, data: dict):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(data, sort_keys=False))


def _read_config(tmp_path):
    return yaml.safe_load((tmp_path / "config.yaml").read_text())


PROVIDER_CONFIG = {
    "providers": {
        "myprov": {
            "name": "My Provider",
            "base_url": "https://example.invalid/v1",
            "default_model": "grok-4.6",
            "models": {
                "grok-4.6": {"context_length": 500000},
                "grok-4.5": {"context_length": 500000},
            },
        }
    }
}


# ---------------------------------------------------------------------------
# Unit level: helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# #84064 — provider model keys with dots: set / get / unset all address the
# real literal key WITHOUT any escaping (the common unescaped command).
# ---------------------------------------------------------------------------

class TestUnescapedDottedModelKeys:
    def test_set_hits_existing_literal_key_no_phantom(self, _isolated_hermes_home):
        _write_config(_isolated_hermes_home, PROVIDER_CONFIG)
        set_config_value("providers.myprov.models.grok-4.6.supports_vision", "true")
        saved = _read_config(_isolated_hermes_home)
        models = saved["providers"]["myprov"]["models"]
        assert models["grok-4.6"]["supports_vision"] is True
        assert "grok-4" not in models  # no phantom sibling

    def test_get_reads_real_dotted_key(self, _isolated_hermes_home, capsys):
        _write_config(_isolated_hermes_home, PROVIDER_CONFIG)
        args = argparse.Namespace(
            config_command="get",
            key="providers.myprov.models.grok-4.6.context_length",
            json=False,
        )
        config_command(args)
        assert capsys.readouterr().out.strip() == "500000"

    def test_unset_removes_real_dotted_key_field(self, _isolated_hermes_home):
        cfg = {
            "providers": {
                "myprov": {
                    "models": {
                        "grok-4.6": {
                            "context_length": 500000,
                            "supports_vision": True,
                        }
                    }
                }
            }
        }
        _write_config(_isolated_hermes_home, cfg)
        args = argparse.Namespace(
            config_command="unset",
            key="providers.myprov.models.grok-4.6.supports_vision",
        )
        config_command(args)
        saved = _read_config(_isolated_hermes_home)
        target = saved["providers"]["myprov"]["models"]["grok-4.6"]
        assert "supports_vision" not in target
        assert target["context_length"] == 500000

    def test_set_refuses_phantom_when_dotted_sibling_exists(
        self, _isolated_hermes_home, capsys
    ):
        """Soju06's suggestion on #84064: creating a NEW nested mapping that
        shadows an existing dotted literal key fails loudly instead of
        silently writing a phantom."""
        _write_config(_isolated_hermes_home, PROVIDER_CONFIG)
        with pytest.raises(SystemExit):
            set_config_value("providers.myprov.models.grok-4.7.context_length", "128000")
        err = capsys.readouterr().err
        assert "Refusing to create nested key" in err
        assert "grok-4" in err
        # Config untouched.
        saved = _read_config(_isolated_hermes_home)
        assert "grok-4" not in saved["providers"]["myprov"]["models"]

    def test_escaped_form_creates_new_dotted_key(self, _isolated_hermes_home):
        _write_config(_isolated_hermes_home, PROVIDER_CONFIG)
        set_config_value(
            "providers.myprov.models.grok-4\\.7.context_length", "128000"
        )
        saved = _read_config(_isolated_hermes_home)
        assert saved["providers"]["myprov"]["models"]["grok-4.7"] == {
            "context_length": 128000
        }


# ---------------------------------------------------------------------------
# #80006 — Matrix room IDs with dots
# ---------------------------------------------------------------------------

class TestMatrixRoomIds:
    def test_set_existing_room_id_key(self, _isolated_hermes_home):
        _write_config(
            _isolated_hermes_home,
            {"matrix": {"channel_prompts": {"!TestRoom:example.org": "old"}}},
        )
        set_config_value("matrix.channel_prompts.!TestRoom:example.org", "be brief")
        saved = _read_config(_isolated_hermes_home)
        prompts = saved["matrix"]["channel_prompts"]
        assert prompts["!TestRoom:example.org"] == "be brief"
        assert "!TestRoom:example" not in prompts

    def test_escaped_creates_new_room_id_key(self, _isolated_hermes_home):
        _write_config(_isolated_hermes_home, {"matrix": {"channel_prompts": {}}})
        set_config_value(
            "matrix.channel_prompts.!TestRoom:example\\.org", "be brief"
        )
        saved = _read_config(_isolated_hermes_home)
        assert saved["matrix"]["channel_prompts"]["!TestRoom:example.org"] == "be brief"


# ---------------------------------------------------------------------------
# #91095 — dotted model key under a custom_providers LIST index
# ---------------------------------------------------------------------------

class TestCustomProvidersListIndex:
    def test_set_updates_existing_dotted_model_under_list_index(
        self, _isolated_hermes_home
    ):
        _write_config(
            _isolated_hermes_home,
            {
                "custom_providers": [
                    {
                        "name": "Local Ollama",
                        "models": {"qwen3.5:4b": {"context_length": 16384}},
                    }
                ]
            },
        )
        set_config_value(
            "custom_providers.0.models.qwen3.5:4b.context_length", "65536"
        )
        saved = _read_config(_isolated_hermes_home)
        models = saved["custom_providers"][0]["models"]
        assert models["qwen3.5:4b"]["context_length"] == 65536
        assert "qwen3" not in models

    def test_escaped_creates_absent_dotted_model_under_list_index(
        self, _isolated_hermes_home
    ):
        """#91095 follow-up: creation of a NOT-yet-existing dotted key must be
        possible via escaping, even under a list index."""
        _write_config(
            _isolated_hermes_home,
            {"custom_providers": [{"name": "Local Ollama", "models": {}}]},
        )
        set_config_value(
            "custom_providers.0.models.qwen3\\.5:4b.context_length", "65536"
        )
        saved = _read_config(_isolated_hermes_home)
        assert saved["custom_providers"][0]["models"]["qwen3.5:4b"] == {
            "context_length": 65536
        }


# ---------------------------------------------------------------------------
# #91607 — model_overrides via utils.atomic_roundtrip_yaml_update
# ---------------------------------------------------------------------------

class TestAtomicRoundtripYamlUpdate:
    def test_existing_dotted_model_id_not_split(self, tmp_path):
        from utils import atomic_roundtrip_yaml_update

        path = tmp_path / "config.yaml"
        path.write_text(
            "model_overrides:\n"
            "  zai:\n"
            "    glm-5.3:\n"
            "      supports_reasoning: false\n"
        )
        atomic_roundtrip_yaml_update(
            path, "model_overrides.zai.glm-5.3.supports_reasoning", True
        )
        saved = yaml.safe_load(path.read_text())
        overrides = saved["model_overrides"]["zai"]
        assert overrides["glm-5.3"]["supports_reasoning"] is True
        assert "glm-5" not in overrides

    def test_escaped_dotted_key_created(self, tmp_path):
        from utils import atomic_roundtrip_yaml_update

        path = tmp_path / "config.yaml"
        path.write_text("model_overrides: {}\n")
        atomic_roundtrip_yaml_update(
            path, "model_overrides.zai.glm-5\\.3.supports_reasoning", True
        )
        saved = yaml.safe_load(path.read_text())
        assert saved["model_overrides"]["zai"]["glm-5.3"]["supports_reasoning"] is True

    def test_plain_paths_unchanged(self, tmp_path):
        from utils import atomic_roundtrip_yaml_update

        path = tmp_path / "config.yaml"
        path.write_text("# keep this comment\ndisplay:\n  personality: default\n")
        atomic_roundtrip_yaml_update(path, "display.personality", "hacker")
        text = path.read_text()
        assert "# keep this comment" in text
        saved = yaml.safe_load(text)
        assert saved["display"]["personality"] == "hacker"


# ---------------------------------------------------------------------------
# #99124 — dotted LEAF keys (glm-5.3-flash) round-trip through set/get/unset
# ---------------------------------------------------------------------------

class TestDottedLeafKeys:
    CFG = {
        "providers": {
            "Bai": {"models": {"glm-5.3-flash": {"context_length": 128000}}}
        }
    }

    def test_set_leaf_parent_is_dotted(self, _isolated_hermes_home):
        _write_config(_isolated_hermes_home, self.CFG)
        set_config_value("providers.Bai.models.glm-5.3-flash.context_length", "1000000")
        saved = _read_config(_isolated_hermes_home)
        models = saved["providers"]["Bai"]["models"]
        assert models["glm-5.3-flash"]["context_length"] == 1000000
        assert "glm-5" not in models

    def test_get_dotted_leaf_mapping(self, _isolated_hermes_home, capsys):
        _write_config(_isolated_hermes_home, self.CFG)
        args = argparse.Namespace(
            config_command="get", key="providers.Bai.models.glm-5.3-flash", json=True
        )
        config_command(args)
        assert "128000" in capsys.readouterr().out

    def test_unset_dotted_leaf(self, _isolated_hermes_home):
        _write_config(_isolated_hermes_home, self.CFG)
        args = argparse.Namespace(
            config_command="unset", key="providers.Bai.models.glm-5.3-flash"
        )
        config_command(args)
        saved = _read_config(_isolated_hermes_home)
        assert "glm-5.3-flash" not in saved.get("providers", {}).get("Bai", {}).get(
            "models", {}
        )


# ---------------------------------------------------------------------------
# chk-n5va.176 — a KEY that contains a dot inside a flat scalar mapping
# (``compression.model_thresholds.<model-id>``) must not be split: the split
# stores a nested dict where every reader does ``float(v)`` and crashes
# agent_init at the next start.
# ---------------------------------------------------------------------------

class TestFlatScalarMappingDottedKey:
    """``model_thresholds`` maps one model id to one float; dots belong to the id."""

    MODEL = "Qwen3.6-35B-A3B-UD-IQ4_XS-MTP"
    CFG = {"compression": {"model_thresholds": {"Inkling-mini": 0.5}}}

    def test_unescaped_dotted_key_is_refused_and_nothing_written(self, _isolated_hermes_home, capsys):
        _write_config(_isolated_hermes_home, self.CFG)
        with pytest.raises(SystemExit):
            set_config_value(f"compression.model_thresholds.{self.MODEL}", "0.4")
        assert _read_config(_isolated_hermes_home) == self.CFG  # unchanged, no landmine
        err = capsys.readouterr().err
        assert "escape" in err.lower()

    def test_split_shape_breaks_the_threshold_resolver(self):
        """The guard exists because the nested shape is unreadable: ``float(<dict>)`` raises in
        the model-threshold resolver, and agent_init's type filter silently DROPS the override."""
        from agent.context_compressor import resolve_model_threshold

        nested = {"Inkling-mini": 0.5, "Qwen3": {"6-35B-A3B-UD-IQ4_XS-MTP": 0.4}}
        with pytest.raises(TypeError):
            resolve_model_threshold(self.MODEL, nested, 0.4)

    def test_escaped_dotted_key_lands_literal(self, _isolated_hermes_home):
        _write_config(_isolated_hermes_home, self.CFG)
        set_config_value(f"compression.model_thresholds.{self.MODEL.replace('.', chr(92) + '.')}", "0.4")
        thresholds = _read_config(_isolated_hermes_home)["compression"]["model_thresholds"]
        assert thresholds == {"Inkling-mini": 0.5, self.MODEL: 0.4}
        assert all(isinstance(v, float) for v in thresholds.values())
        # The real reader now applies the override instead of falling back to the global.
        from agent.context_compressor import resolve_model_threshold

        assert resolve_model_threshold(self.MODEL, thresholds, 0.9) == 0.4

    def test_empty_mapping_still_refuses_the_split(self, _isolated_hermes_home):
        """No sibling on disk: the schema declares the free-form mapping, so refuse too."""
        _write_config(_isolated_hermes_home, {"compression": {"model_thresholds": {}}})
        with pytest.raises(SystemExit):
            set_config_value(f"compression.model_thresholds.{self.MODEL}", "0.4")

    def test_mapping_value_in_scalar_slot_refused(self, _isolated_hermes_home, capsys):
        _write_config(_isolated_hermes_home, self.CFG)
        with pytest.raises(SystemExit):
            set_config_value("compression.model_thresholds.inkling", "{ratio: 0.5}")
        assert _read_config(_isolated_hermes_home) == self.CFG
        assert "float" in capsys.readouterr().err

    def test_schema_populated_section_still_nests(self, _isolated_hermes_home):
        """Regression on the guard's shape: ``display`` is a populated schema section whose
        user file can hold scalars only — nesting there is legitimate."""
        _write_config(_isolated_hermes_home, {"display": {"personality": "pirate"}})
        set_config_value("display.platforms.telegram.streaming", "false")
        saved = _read_config(_isolated_hermes_home)
        assert saved["display"]["platforms"]["telegram"]["streaming"] is False


# ---------------------------------------------------------------------------
# Backward compatibility: plain dotted paths with no dotted-key collision
# split exactly as before.
# ---------------------------------------------------------------------------

class TestBackwardCompatibility:
    def test_plain_nested_set(self, _isolated_hermes_home):
        set_config_value("terminal.backend", "docker")
        saved = _read_config(_isolated_hermes_home)
        assert saved["terminal"]["backend"] == "docker"

    def test_plain_nested_get_and_unset_helpers(self):
        cfg = {"a": {"b": {"c": 1}}}
        assert _get_nested(cfg, "a.b.c") == 1
        assert _unset_nested(cfg, "a.b.c") is True
        assert _get_nested(cfg, "a.b.c") is _MISSING

    def test_list_index_navigation_unchanged(self):
        cfg = {"custom_providers": [{"name": "p1"}]}
        _set_nested(cfg, "custom_providers.0.name", "p2")
        assert cfg["custom_providers"][0]["name"] == "p2"
