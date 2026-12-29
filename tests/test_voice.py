"""Offline tests for voice transcription helpers (no network, no audio device).

Run from the project root:
    python tests/test_voice.py
or with pytest:
    python -m pytest tests/test_voice.py -q
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend import voice  # noqa: E402

ENV_KEYS = (
    "GROQ_API_KEY",
    "GROK_API_KEY",
    "SARVAM_API_KEY",
    "OPENAI_API_KEY",
    "DEEPGRAM_API_KEY",
    "BROWZY_STT_PROVIDER",
    "BROWZY_STT_MODEL",
    "BROWZY_STT_LANGUAGE",
    "BROWZY_WHISPER_MODEL",
)


@contextmanager
def clean_env(**values: Optional[str]):
    saved = {key: os.environ.get(key) for key in ENV_KEYS}
    for key in ENV_KEYS:
        os.environ.pop(key, None)
    for key, value in values.items():
        if value is not None:
            os.environ[key] = value
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@contextmanager
def patched_env_paths(paths):
    original_paths = voice.ENV_PATHS
    original_loaded = voice.ENV_LOADED
    voice.ENV_PATHS = list(paths)
    try:
        yield
    finally:
        voice.ENV_PATHS = original_paths
        voice.ENV_LOADED = original_loaded


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def test_clean_normalises_whitespace_and_noise():
    assert voice._clean("  play\u200b lofi\nnow\ufeff ") == "play lofi now"
    assert voice._clean("\u2014, play lofi") == "play lofi"
    assert voice._clean("") == ""
    assert voice._clean("   ") == ""
    assert voice._clean("...") == ""
    assert voice._clean("\u266a") == ""


def test_clean_drops_known_whisper_hallucinations():
    assert voice._clean("Thank you.") == ""
    assert voice._clean("thanks for watching!") == ""
    assert voice._clean("Please subscribe") == ""
    assert voice._clean("Subtitles by the Amara.org community") == ""
    # Real commands are kept.
    assert voice._clean("open youtube and play lofi") == "open youtube and play lofi"


def test_clean_strips_noise_markers_and_repeated_hallucinations():
    assert voice._clean("[Music]") == ""
    assert voice._clean("(music) play lofi [Applause]") == "play lofi"
    assert voice._clean("Thank you. Thank you.") == ""
    assert voice._clean("thanks for watching! please subscribe.") == ""
    assert voice._clean("thank you, play lofi") == "thank you, play lofi"


def test_normalize_language_maps_aliases_and_auto():
    assert voice._normalize_language(None) is None
    assert voice._normalize_language("") is None
    assert voice._normalize_language("auto") is None
    assert voice._normalize_language("unknown") is None
    assert voice._normalize_language("detect") is None
    assert voice._normalize_language("hi") == "hi-IN"
    assert voice._normalize_language("Hindi") == "hi-IN"
    assert voice._normalize_language("mr") == "mr-IN"
    assert voice._normalize_language("en") == "en-IN"
    assert voice._normalize_language("hi-IN") == "hi-IN"


def test_normalize_language_accepts_underscores_and_mixed_case():
    assert voice._normalize_language("   ") is None
    assert voice._normalize_language(" auto ") is None
    assert voice._normalize_language(" HI ") == "hi-IN"
    assert voice._normalize_language("hi_IN") == "hi-IN"
    assert voice._normalize_language("MR-in") == "mr-IN"
    assert voice._normalize_language("en_us") == "en-US"
    assert voice._normalize_language("fr") == "fr"


def test_iso639_extracts_primary_language():
    assert voice._iso639("hi-IN") == "hi"
    assert voice._iso639("MR-in") == "mr"
    assert voice._iso639(None) is None


def test_provider_detection_order_and_explicit_override():
    with clean_env():
        assert voice._provider() is None
    with clean_env(GROQ_API_KEY="gsk_test"):
        assert voice._provider() == "groq"
    with clean_env(GROK_API_KEY="gsk_alias"):
        assert voice._provider() == "groq"
    with clean_env(BROWZY_STT_PROVIDER="grok", GROQ_API_KEY="gsk_test"):
        assert voice._provider() == "groq"
    with clean_env(BROWZY_WHISPER_MODEL="small"):
        assert voice._provider() == "local"
    with clean_env(BROWZY_STT_PROVIDER="bogus"):
        assert voice._provider() == "bogus"
    with clean_env(GROQ_API_KEY="gsk_test", SARVAM_API_KEY="s"):
        # Groq is preferred before the other configured providers.
        assert voice._provider() == "groq"


def test_model_defaults_and_override():
    with clean_env():
        assert voice._model_for("groq") == "whisper-large-v3"
        assert voice._model_for("sarvam") == "saaras:v4"
        assert voice._model_for("openai") == "whisper-1"
        assert voice._model_for("deepgram") == "nova-3"
        assert voice._model_for("local") == "small"
    with clean_env(BROWZY_STT_MODEL="custom-model"):
        assert voice._model_for("groq") == "custom-model"


def test_missing_message_names_the_required_key():
    assert "GROQ_API_KEY" in voice._missing_message()
    assert "GROQ_API_KEY" in voice._missing_message("groq")
    assert "SARVAM_API_KEY" in voice._missing_message("sarvam")
    assert "BROWZY_STT_PROVIDER" in voice._missing_message("bogus")


def test_provider_status_reports_unconfigured_voice():
    with tempfile.TemporaryDirectory() as tmp:
        missing = [Path(tmp) / ".env"]
        with clean_env(), patched_env_paths(missing):
            status = voice.provider_status()
    assert status["ready"] is False
    assert status["provider"] is None
    assert "GROQ_API_KEY" in status["message"]


def test_provider_status_reports_configured_groq():
    with tempfile.TemporaryDirectory() as tmp:
        missing = [Path(tmp) / ".env"]
        with clean_env(GROQ_API_KEY="gsk_test"), patched_env_paths(missing):
            status = voice.provider_status()
    assert status["ready"] is True
    assert status["provider"] == "groq"
    assert status["model"] == "whisper-large-v3"
    assert "groq" in status["message"].lower()


def test_provider_status_marks_explicit_provider_without_key_as_not_ready():
    with tempfile.TemporaryDirectory() as tmp:
        missing = [Path(tmp) / ".env"]
        with clean_env(BROWZY_STT_PROVIDER="groq"), patched_env_paths(missing):
            status = voice.provider_status()
        assert status["ready"] is False
        assert status["provider"] == "groq"
        assert "GROQ_API_KEY" in status["message"]

        with clean_env(BROWZY_STT_PROVIDER="sarvam"), patched_env_paths(missing):
            status = voice.provider_status()
        assert status["ready"] is False
        assert "SARVAM_API_KEY" in status["message"]


def test_provider_status_rejects_unknown_provider_and_xai_key():
    with tempfile.TemporaryDirectory() as tmp:
        missing = [Path(tmp) / ".env"]
        with clean_env(BROWZY_STT_PROVIDER="bogus"), patched_env_paths(missing):
            status = voice.provider_status()
        assert status["ready"] is False
        assert "Unknown BROWZY_STT_PROVIDER" in status["message"]

        with clean_env(GROQ_API_KEY="xai-test"), patched_env_paths(missing):
            status = voice.provider_status()
        assert status["ready"] is False
        assert "xAI" in status["message"]
        assert "console.groq.com/keys" in status["message"]


def test_error_detail_handles_common_payload_shapes():
    assert voice._error_detail(FakeResponse(payload={"error": {"message": "bad key"}})) == "bad key"
    assert voice._error_detail(FakeResponse(payload={"error": "nope"})) == "nope"
    assert voice._error_detail(FakeResponse(payload={"message": "oops"})) == "oops"
    assert voice._error_detail(FakeResponse(payload={"detail": "missing"})) == "missing"
    assert (
        voice._error_detail(FakeResponse(payload=ValueError("not json"), text="plain failure"))
        == "plain failure"
    )


def test_json_payload_rejects_malformed_provider_responses():
    assert voice._json_payload(FakeResponse(payload={"text": "hi"}), "Groq") == {"text": "hi"}
    for response in (
        FakeResponse(payload=[1, 2]),
        FakeResponse(payload=ValueError("not json")),
    ):
        try:
            voice._json_payload(response, "Groq")
        except voice.VoiceError as exc:
            assert "Groq" in str(exc)
        else:  # pragma: no cover - assertion helper
            raise AssertionError("malformed payload should raise VoiceError")


def test_friendly_maps_status_codes_to_actionable_messages():
    unauthorized = voice._friendly("Groq", FakeResponse(401, {"error": {"message": "bad"}}))
    assert "rejected the API key" in str(unauthorized)
    limited = voice._friendly("Groq", FakeResponse(429, {"error": {"message": "slow"}}))
    assert "rate limit" in str(limited)
    failed = voice._friendly("Groq", FakeResponse(503, {"error": {"message": "down"}}))
    assert "could not transcribe" in str(failed)


def test_transcribe_validates_audio_before_touching_the_provider():
    for data, expected in (("", "No audio"), (b"x" * (voice.MAX_BYTES + 1), "too long")):
        try:
            asyncio.run(voice.transcribe(data))
        except voice.VoiceError as exc:
            assert expected in str(exc)
        else:  # pragma: no cover - assertion helper
            raise AssertionError("transcribe should reject invalid audio")


def test_load_env_reads_missing_keys_without_overwriting_existing():
    key = "BROWZY_TEST_ENV_KEY_UNIQUE"
    os.environ.pop(key, None)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(f"{key}=from-file\n", encoding="utf-8")
            with patched_env_paths([env_file]):
                voice._load_env()
                assert os.environ.get(key) == "from-file"
                os.environ[key] = "already-set"
                voice._load_env()
                assert os.environ.get(key) == "already-set"
    finally:
        os.environ.pop(key, None)


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failed else 0)
