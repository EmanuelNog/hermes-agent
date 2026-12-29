"""TinyASR local STT provider: transcript envelope, config plumbing, local-family behaviour.

The engine is a native shared library; tests replace the ctypes seam with a fake exposing the
same C symbols (bytes in, bytes out) so the provider's argument handling and error mapping are
pinned without a real model file.
"""

import array
import json

import pytest

import speech.transcription.tinyasr as tiny
import speech.transcription.transcriber as tr
from speech.transcription import settings as stt_settings


class _FakeCapi:
    """Stand-in for libtinyasr.so's C symbols with ctypes-shaped arguments."""

    def __init__(self):
        self.calls = []
        self.langs = [b"en", b"es", b"it", b"pt"]
        self.fail_load: str | None = None
        self.fail_new: str | None = None
        self.segments = [
            [{"text": "hello", "start": 0.0, "end": 0.4}],
            [{"text": "world.", "start": 0.5, "end": 0.9}],
        ]
        self.pushed = 0
        self.finished = False
        self.freed = False

    # -- library metadata -------------------------------------------------
    def tinyasr_version(self):
        return 10

    def tinyasr_load_file(self, asr_path, vad_path, err, err_len):
        self.calls.append(("load_file", asr_path.decode(), vad_path.decode()))
        if self.fail_load:
            err.value = self.fail_load.encode()
            return None
        return 12345

    def tinyasr_set_threads(self, models, threads):
        self.calls.append(("set_threads", threads))

    def tinyasr_lang_count(self, models):
        return len(self.langs)

    def tinyasr_lang(self, models, index):
        return self.langs[index]

    # -- recognition ------------------------------------------------------
    def tinyasr_file_new(self, models, lang, beam, err, err_len):
        self.calls.append(("file_new", lang.decode(), beam))
        if self.fail_new:
            err.value = self.fail_new.encode()
            return None
        return 777

    def tinyasr_file_push(self, handle, pcm, n):
        self.pushed += n

    def tinyasr_file_finish(self, handle):
        self.finished = True

    def tinyasr_file_next(self, handle):
        if not self.finished or not self.segments:
            return None
        return json.dumps(self.segments.pop(0)).encode()

    def tinyasr_file_free(self, handle):
        self.freed = True

    def tinyasr_free(self, models):
        pass


class _FakeLibrary:
    def __init__(self, capi):
        self.cdll = capi


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A tinyasr-complete HERMES_HOME: engine library, pack, VAD and a tinyasr STT config."""
    hermes_home = tmp_path / ".hermes"
    (hermes_home / "tools" / "tinyasr").mkdir(parents=True)
    (hermes_home / "models" / "tinyasr").mkdir(parents=True)
    (hermes_home / "tools" / "tinyasr" / "libtinyasr.so").write_bytes(b"engine")
    (hermes_home / "models" / "tinyasr" / "en-es-it-pt.tzf").write_bytes(b"pack")
    (hermes_home / "models" / "tinyasr" / "silero_vad.onnx").write_bytes(b"vad")
    (hermes_home / "config.yaml").write_text(
        "stt:\n  provider: tinyasr\n  language: en\n  tinyasr:\n    model: en-es-it-pt\n")
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    return hermes_home


@pytest.fixture
def wav(tmp_path):
    """A minimal valid 16 kHz mono WAV the dispatcher's validation accepts."""
    import wave

    path = tmp_path / "voice.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\0\0" * 800)
    return str(path)


@pytest.fixture
def capi(home, monkeypatch):
    fake = _FakeCapi()
    monkeypatch.setattr(tiny, "_load_library", lambda _path: _FakeLibrary(fake))
    monkeypatch.setattr(tiny, "_libraries", {})
    monkeypatch.setattr(tiny, "_models", {})
    monkeypatch.setattr(tiny, "_decode_audio_to_pcm", lambda _path: array.array("f", [0.0] * 8000))
    return fake


def _sections():
    return tr._load_stt_config()


def test_transcribes_through_the_configured_engine(capi, home):
    result = tiny._transcribe_tinyasr("/tmp/voice.ogg", "en-es-it-pt")

    assert result == {"success": True, "transcript": "hello world.", "provider": "tinyasr"}
    model_dir = home / "models" / "tinyasr"
    assert ("load_file", str(model_dir / "en-es-it-pt.tzf"), str(model_dir / "silero_vad.onnx")) in capi.calls
    assert ("set_threads", 4) in capi.calls
    assert ("file_new", "en", 4) in capi.calls
    assert capi.pushed == 8000
    assert capi.finished and capi.freed


def test_config_overrides_model_language_beam_and_threads(capi, home, monkeypatch):
    (home / "config.yaml").write_text(
        "stt:\n"
        "  provider: tinyasr\n"
        "  language: en\n"
        "  tinyasr:\n"
        "    model: fr-de\n"
        "    language: pt-BR\n"
        "    beam: 1\n"
        "    threads: 2\n")
    (home / "models" / "tinyasr" / "fr-de.tzf").write_bytes(b"pack")

    result = tiny._transcribe_tinyasr("/tmp/voice.ogg", "fr-de")

    assert result["success"] is True
    assert ("load_file", str(home / "models" / "tinyasr" / "fr-de.tzf"),
            str(home / "models" / "tinyasr" / "silero_vad.onnx")) in capi.calls
    assert ("set_threads", 2) in capi.calls
    assert ("file_new", "pt", 1) in capi.calls  # pt-BR normalizes to the pack's base code


def test_missing_engine_reports_the_missing_path(home, monkeypatch):
    (home / "tools" / "tinyasr" / "libtinyasr.so").unlink()

    result = tiny._transcribe_tinyasr("/tmp/voice.ogg", "en-es-it-pt")

    assert result["success"] is False
    assert result["provider"] == "tinyasr"
    assert "libtinyasr.so" in result["error"]
    assert tr._resolve_explicit_tinyasr() == "none"


def test_explicit_tinyasr_without_engine_names_the_reason(home, wav, monkeypatch):
    (home / "models" / "tinyasr" / "en-es-it-pt.tzf").unlink()

    result = tr.transcribe_audio(wav)

    assert result["success"] is False
    assert "TinyASR can't run" in result["error"]
    assert "en-es-it-pt.tzf" in result["error"]


def test_engine_load_failure_surfaces_its_message(capi, home):
    capi.fail_load = "not a valid tzf model"

    result = tiny._transcribe_tinyasr("/tmp/voice.ogg", "en-es-it-pt")

    assert result["success"] is False
    assert "not a valid tzf model" in result["error"]


def test_recognition_start_failure_surfaces_its_message(capi, home):
    capi.fail_new = "boom"

    result = tiny._transcribe_tinyasr("/tmp/voice.ogg", "en-es-it-pt")

    assert result["success"] is False
    assert "boom" in result["error"]
    assert capi.finished is False  # no handle was started, so nothing ran or leaked


def test_language_missing_from_the_pack_lists_available_codes(capi, home):
    (home / "config.yaml").write_text(
        "stt:\n  provider: tinyasr\n  tinyasr:\n    language: de\n")

    result = tiny._transcribe_tinyasr("/tmp/voice.ogg", "en-es-it-pt")

    assert result["success"] is False
    assert "de" in result["error"]
    assert "en, es, it, pt" in result["error"]
    assert not any(call[0] == "file_new" for call in capi.calls)


def test_dispatch_routes_tinyasr_to_the_handler(capi, home, wav):
    route = ("tinyasr", tr._load_stt_config())

    result = tr._transcribe_prepared_audio(wav, route=route)

    assert result["success"] is True
    assert result["provider"] == "tinyasr"


def test_default_resolution_prefers_tinyasr_when_the_engine_exists(home, monkeypatch):
    monkeypatch.setattr(tr, "_HAS_FASTER_WHISPER", True)
    monkeypatch.setattr(tr, "_has_local_command", lambda: True)

    assert tr._detect_local_backend() == "tinyasr"


def test_default_resolution_falls_back_to_local_without_the_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "empty-home"))
    monkeypatch.setattr(tr, "_HAS_FASTER_WHISPER", True)

    assert tr._detect_local_backend() == "local"


def test_tinyasr_is_a_local_provider():
    assert tr._is_local_stt_provider("tinyasr") is True
    assert "tinyasr" in stt_settings.BUILTIN_STT_PROVIDERS
    assert "tinyasr" not in stt_settings.CLOUD_STT_PROVIDERS
    assert stt_settings.stt_provider_label("tinyasr") == "TinyASR"
    from speech.transcription import preview
    assert "tinyasr" in preview.LOCAL_PROVIDERS


def test_warm_models_loads_once_and_reports_cached(capi, home):
    assert tiny.warm_models(_sections()) is False
    assert tiny.warm_models(_sections()) is True
    assert sum(1 for call in capi.calls if call[0] == "load_file") == 1


def test_desktop_warmup_lease_loads_tinyasr(capi, home):
    from speech.transcription.lease import warm_stt_provider

    first = warm_stt_provider(_sections())
    second = warm_stt_provider(_sections())

    assert first["provider"] == "tinyasr" and first["warmed"] is True and first["action"] == "loaded"
    assert second["action"] == "cached"


def test_streaming_does_not_open_for_tinyasr(capi, home):
    from speech.transcription.streaming import open_streaming_session

    config = {"enabled": True, "provider": "tinyasr", "streaming": True, "voice": {"streaming_stt": True}}

    assert open_streaming_session(stt_config=config) is None


def test_tools_picker_offers_the_provider(capi, home):
    from hermes_cli.tools_config import TOOL_CATEGORIES

    rows = TOOL_CATEGORIES["stt"]["providers"]
    row = next(r for r in rows if r.get("stt_provider") == "tinyasr")
    assert row["name"] == "TinyASR"
