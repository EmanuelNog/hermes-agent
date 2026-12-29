"""Local TinyASR STT backend (TelegramMessenger/TinyASR INT4 Zipformer packs).

Drives the upstream C API of ``libtinyasr.so`` through ctypes: the engine loads one
``.tzf`` language pack plus the Silero VAD ONNX, and decodes 16 kHz mono float audio
in-process. Model pointers are cached per process for the life of the process (no idle
unload: a pack is ~37 MB and the library holds no GPU memory). ``ffmpeg`` decodes the
input to raw float PCM first. Configuration lives under ``stt.tinyasr``.
"""

from __future__ import annotations

import ctypes
import json
import logging
import subprocess
import threading
from array import array
from pathlib import Path
from typing import Any, Optional

from hermes_cli._subprocess_compat import windows_hide_flags
from hermes_constants import get_hermes_home
from speech.transcription.audio import _find_ffmpeg_binary
from speech.transcription.settings import (
    DEFAULT_TINYASR_BEAM, DEFAULT_TINYASR_LANGUAGE, DEFAULT_TINYASR_MODEL, DEFAULT_TINYASR_THREADS,
    DEFAULT_TINYASR_VAD, _config_number, _error_result, _log_prompt_unsupported, _ok_result)

# Log-record parity with the origin module.
logger = logging.getLogger("speech.transcription.transcriber")

_PCM_RATE = 16000
_PUSH_CHUNK = 4000  # samples (~0.25 s) per tinyasr_file_push call
_ERR_LEN = 512


class _TinyAsrCapi:
    """ctypes signatures for libtinyasr's C API (one per loaded library path)."""

    def __init__(self, path: Path):
        self.cdll = ctypes.CDLL(str(path))
        c = self.cdll
        c.tinyasr_version.restype = ctypes.c_uint32
        c.tinyasr_load_file.restype = ctypes.c_void_p
        c.tinyasr_load_file.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
        c.tinyasr_free.argtypes = [ctypes.c_void_p]
        c.tinyasr_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        c.tinyasr_lang_count.restype = ctypes.c_uint32
        c.tinyasr_lang_count.argtypes = [ctypes.c_void_p]
        c.tinyasr_lang.restype = ctypes.c_char_p
        c.tinyasr_lang.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        c.tinyasr_file_new.restype = ctypes.c_void_p
        c.tinyasr_file_new.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32,
                                       ctypes.c_char_p, ctypes.c_size_t]
        c.tinyasr_file_push.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_size_t]
        c.tinyasr_file_finish.argtypes = [ctypes.c_void_p]
        c.tinyasr_file_next.restype = ctypes.c_char_p
        c.tinyasr_file_next.argtypes = [ctypes.c_void_p]
        c.tinyasr_file_free.argtypes = [ctypes.c_void_p]


# Loaded libraries and model pointers, keyed by path; guarded by _models_lock.
_libraries: dict[str, _TinyAsrCapi] = {}
_models: dict[tuple[str, str, str, int], int] = {}
_models_lock = threading.Lock()


def _tinyasr_section(stt_config: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The ``stt.tinyasr`` config block (empty mapping when unset)."""
    if stt_config is None:
        from speech.transcription import transcriber  # health: allow PLC0415 -- transcriber imports this module
        stt_config = transcriber._load_stt_config()
    section = stt_config.get("tinyasr") if isinstance(stt_config, dict) else None
    return section if isinstance(section, dict) else {}


def _default_library_path() -> Path:
    return get_hermes_home() / "tools" / "tinyasr" / "libtinyasr.so"


def _default_model_dir() -> Path:
    return get_hermes_home() / "models" / "tinyasr"


def _resolve_paths(model_name: Optional[str], cfg: dict[str, Any]) -> tuple[Path, Path, Path]:
    """``(library, model_pack, vad)`` paths from config, defaulting to the hermes-home layout."""
    library = Path(str(cfg.get("library") or "").strip() or _default_library_path()).expanduser()
    model_dir = Path(str(cfg.get("model_dir") or "").strip() or _default_model_dir()).expanduser()
    pack = str(model_name or DEFAULT_TINYASR_MODEL).strip() or DEFAULT_TINYASR_MODEL
    if pack.endswith(".tzf") or "/" in pack or "\\" in pack:
        model_path = Path(pack).expanduser()
    else:
        model_path = model_dir / f"{pack}.tzf"
    vad_name = str(cfg.get("vad") or DEFAULT_TINYASR_VAD).strip() or DEFAULT_TINYASR_VAD
    vad_path = Path(vad_name).expanduser() if ("/" in vad_name or "\\" in vad_name) else model_dir / vad_name
    return library, model_path, vad_path


def tinyasr_unavailable_reason(stt_config: Optional[dict[str, Any]] = None,
                               model_name: Optional[str] = None) -> Optional[str]:
    """Why the TinyASR engine can't run (missing artifact), or None when its files exist."""
    cfg = _tinyasr_section(stt_config)
    library, model_path, vad_path = _resolve_paths(model_name or str(cfg.get("model") or ""), cfg)
    missing = [str(path) for path in (library, model_path, vad_path) if not path.is_file()]
    if not missing:
        return None
    return (f"TinyASR can't run: missing {', '.join(missing)}. Build libtinyasr.so from "
            "github.com/dkaraush/tinyasr and fetch the language pack + silero_vad.onnx, or point "
            "stt.tinyasr.library / stt.tinyasr.model_dir at them.")


def tinyasr_available(stt_config: Optional[dict[str, Any]] = None) -> bool:
    """Passive: are the TinyASR library, pack and VAD file all present?"""
    return tinyasr_unavailable_reason(stt_config) is None


def _load_library(library_path: Path) -> _TinyAsrCapi:
    """Load libtinyasr.so (seam replaced in tests)."""
    return _TinyAsrCapi(library_path)


def _get_library(library_path: Path) -> _TinyAsrCapi:
    key = str(library_path)
    library = _libraries.get(key)
    if library is None:
        library = _load_library(library_path)
        _libraries[key] = library
    return library


def _get_models(library: _TinyAsrCapi, library_path: Path, model_path: Path, vad_path: Path,
                threads: int) -> int:
    """Cached model pointer for (library, pack, vad, threads); loads under the lock on first use."""
    key = (str(library_path), str(model_path), str(vad_path), threads)
    with _models_lock:
        models = _models.get(key)
        if models:
            return models
        err = ctypes.create_string_buffer(b"", _ERR_LEN)
        models = library.cdll.tinyasr_load_file(str(model_path).encode(), str(vad_path).encode(), err, _ERR_LEN)
        if not models:
            raise RuntimeError(f"libtinyasr could not load {model_path.name}: "
                               f"{err.value.decode('utf-8', 'replace') or 'unknown error'}")
        library.cdll.tinyasr_set_threads(models, threads)
        _models[key] = models
        return models


def _model_languages(library: _TinyAsrCapi, models: int) -> list[str]:
    count = int(library.cdll.tinyasr_lang_count(models))
    languages: list[str] = []
    for index in range(count):
        raw = library.cdll.tinyasr_lang(models, index)
        if raw:
            languages.append(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw))
    return languages


def _match_model_language(library: _TinyAsrCapi, models: int, requested: str) -> Optional[str]:
    """The pack's own code for *requested* (exact, then base-tag match), else None."""
    want = requested.strip().casefold()
    languages = _model_languages(library, models)
    for code in languages:
        if code.casefold() == want:
            return code
    base = want.split("-", 1)[0]
    for code in languages:
        folded = code.casefold()
        if folded == base or folded.split("-", 1)[0] == base:
            return code
    return None


def _decode_audio_to_pcm(file_path: str) -> array:
    """Decode *file_path* to 16 kHz mono float32 PCM via ffmpeg."""
    ffmpeg = _find_ffmpeg_binary()
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to decode audio for TinyASR but was not found")
    command = [ffmpeg, "-v", "error", "-nostdin", "-y", "-i", file_path,
               "-f", "f32le", "-ar", str(_PCM_RATE), "-ac", "1", "-"]
    proc = subprocess.run(command, capture_output=True, timeout=300, stdin=subprocess.DEVNULL,
                          check=False, creationflags=windows_hide_flags())
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip() or f"ffmpeg exited {proc.returncode}"
        raise RuntimeError(f"failed to decode audio for TinyASR: {detail}")
    pcm = array("f")
    pcm.frombytes(proc.stdout[: len(proc.stdout) - (len(proc.stdout) % 4)])
    return pcm


def _drain_segments(cdll: Any, handle: int, texts: list[str]) -> None:
    """Consume ready ``tinyasr_file_next`` pieces (JSON arrays of word objects)."""
    while True:
        raw = cdll.tinyasr_file_next(handle)
        if not raw:
            return
        payload = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        for segment in json.loads(payload):
            text = str(segment.get("text") or "").strip()
            if text:
                texts.append(text)


def _recognize(library: _TinyAsrCapi, models: int, pcm: array, lang: str, beam: int) -> str:
    """Run one full-context pass over *pcm* and return the joined transcript."""
    cdll = library.cdll
    err = ctypes.create_string_buffer(b"", _ERR_LEN)
    handle = cdll.tinyasr_file_new(models, lang.encode(), beam, err, _ERR_LEN)
    if not handle:
        raise RuntimeError(f"TinyASR could not start recognition: "
                           f"{err.value.decode('utf-8', 'replace') or 'unknown error'}")
    texts: list[str] = []
    try:
        for start in range(0, len(pcm), _PUSH_CHUNK):
            chunk = pcm[start:start + _PUSH_CHUNK]
            buffer = (ctypes.c_float * len(chunk)).from_buffer_copy(chunk)
            cdll.tinyasr_file_push(handle, buffer, len(chunk))
            _drain_segments(cdll, handle, texts)
        cdll.tinyasr_file_finish(handle)
        _drain_segments(cdll, handle, texts)
    finally:
        cdll.tinyasr_file_free(handle)
    return " ".join(texts).strip()


def warm_models(stt_config: Optional[dict[str, Any]] = None,
                model_name: Optional[str] = None) -> bool:
    """Load the configured model now so the next transcription starts hot; True when already cached."""
    cfg = _tinyasr_section(stt_config)
    pack = model_name or str(cfg.get("model") or "") or DEFAULT_TINYASR_MODEL
    reason = tinyasr_unavailable_reason(stt_config, pack)
    if reason:
        raise RuntimeError(reason)
    library_path, model_path, vad_path = _resolve_paths(pack, cfg)
    threads = max(_config_number(cfg, "threads", DEFAULT_TINYASR_THREADS, int), 1)
    key = (str(library_path), str(model_path), str(vad_path), threads)
    with _models_lock:
        cached = key in _models
    library = _get_library(library_path)
    _get_models(library, library_path, model_path, vad_path, threads)
    return cached


def _transcribe_tinyasr(
    file_path: str, model_name: str, *, language: Optional[str] = None, prompt: Optional[str] = None
) -> dict[str, Any]:
    """Transcribe using the in-process TinyASR engine."""
    if prompt:
        _log_prompt_unsupported("STT provider 'tinyasr'")
    from speech.transcription import transcriber  # health: allow PLC0415 -- transcriber imports this module
    from speech.transcription.local import _normalize_local_stt_language  # health: allow PLC0415 -- shared code normalizer

    stt_config = transcriber._load_stt_config()
    reason = tinyasr_unavailable_reason(stt_config, model_name)
    if reason:
        return _error_result(reason, provider="tinyasr")
    cfg = _tinyasr_section(stt_config)
    library_path, model_path, vad_path = _resolve_paths(model_name, cfg)
    threads = max(_config_number(cfg, "threads", DEFAULT_TINYASR_THREADS, int), 1)
    beam = max(_config_number(cfg, "beam", DEFAULT_TINYASR_BEAM, int), 0)
    requested = language or transcriber._resolve_stt_language("tinyasr", stt_config)
    normalized = _normalize_local_stt_language(requested) or DEFAULT_TINYASR_LANGUAGE
    try:
        pcm = _decode_audio_to_pcm(file_path)
        library = _get_library(library_path)
        models = _get_models(library, library_path, model_path, vad_path, threads)
        lang = _match_model_language(library, models, normalized)
        if lang is None:
            available = ", ".join(_model_languages(library, models)) or "none"
            return _error_result(
                f"TinyASR pack '{model_path.stem}' has no language '{normalized}' (available: {available}).",
                provider="tinyasr")
        transcript = _recognize(library, models, pcm, lang, beam)
    except Exception as exc:  # health: allow BLE001 -- every engine/decode failure becomes the error envelope
        logger.error("TinyASR transcription failed for %s: %s", file_path, exc, exc_info=True)
        return _error_result(f"TinyASR transcription failed: {exc}", provider="tinyasr")
    logger.info("Transcribed %s via tinyasr (%s, lang=%s, %.1fs audio)",
                Path(file_path).name, model_path.stem, lang, len(pcm) / _PCM_RATE)
    return _ok_result(transcript, "tinyasr")
