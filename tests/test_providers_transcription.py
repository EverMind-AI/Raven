"""Tests for the Groq transcription provider's result contract."""

import asyncio

import httpx
from loguru import logger

from raven.providers.transcription import (
    _INVALID_KEY_DIAGNOSIS,
    _NO_KEY_DIAGNOSIS,
    GroqTranscriptionProvider,
    TranscriptionResult,
    transcription_api_key,
)


def _captured_warnings() -> tuple[list[str], int]:
    said: list[str] = []
    sink_id = logger.add(lambda message: said.append(message.record["message"]), level="WARNING")
    return said, sink_id


def _response(status: int, payload: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        json=payload,
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/audio/transcriptions"),
    )


def _client_returning(response: httpx.Response):
    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def post(self, *args, **kwargs):
            return response

    return _Client


def test_a_missing_key_returns_a_diagnosis_naming_the_fix(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    provider = GroqTranscriptionProvider(api_key=None)

    said, sink_id = _captured_warnings()
    try:
        result = asyncio.run(provider.transcribe("/no/such/audio.ogg"))
    finally:
        logger.remove(sink_id)

    assert result == TranscriptionResult(diagnosis=_NO_KEY_DIAGNOSIS)
    assert _NO_KEY_DIAGNOSIS.startswith("Groq API key not configured for transcription.")
    assert said == [_NO_KEY_DIAGNOSIS]


def test_a_rejected_key_returns_a_diagnosis_naming_the_fix(monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    audio = tmp_path / "audio.ogg"
    audio.write_bytes(b"audio")
    provider = GroqTranscriptionProvider(api_key="bad")

    monkeypatch.setattr("raven.providers.transcription.httpx.AsyncClient", _client_returning(_response(401)))
    said, sink_id = _captured_warnings()
    try:
        result = asyncio.run(provider.transcribe(audio))
    finally:
        logger.remove(sink_id)

    assert result == TranscriptionResult(diagnosis=_INVALID_KEY_DIAGNOSIS)
    assert _INVALID_KEY_DIAGNOSIS.startswith("Groq rejected the API key for transcription.")
    assert said == [_INVALID_KEY_DIAGNOSIS]


def test_a_transcript_is_returned_as_text(monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    audio = tmp_path / "audio.ogg"
    audio.write_bytes(b"audio")
    provider = GroqTranscriptionProvider(api_key="k")

    monkeypatch.setattr(
        "raven.providers.transcription.httpx.AsyncClient",
        _client_returning(_response(200, {"text": "hello"})),
    )

    assert asyncio.run(provider.transcribe(audio)) == TranscriptionResult(text="hello")


def test_a_server_error_still_returns_empty(monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    audio = tmp_path / "audio.ogg"
    audio.write_bytes(b"audio")
    provider = GroqTranscriptionProvider(api_key="k")

    monkeypatch.setattr("raven.providers.transcription.httpx.AsyncClient", _client_returning(_response(500)))
    said, sink_id = _captured_warnings()
    try:
        result = asyncio.run(provider.transcribe(audio))
    finally:
        logger.remove(sink_id)

    assert result == TranscriptionResult()
    assert not any("rejected the API key" in message for message in said)


def test_a_configured_key_still_reports_a_missing_file_as_empty(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    provider = GroqTranscriptionProvider(api_key="k")

    said, sink_id = _captured_warnings()
    try:
        result = asyncio.run(provider.transcribe("/no/such/audio.ogg"))
    finally:
        logger.remove(sink_id)

    assert result == TranscriptionResult()
    assert not any("not configured" in message for message in said)


def test_the_env_key_counts_as_configured(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "env-key")
    provider = GroqTranscriptionProvider(api_key=None)

    assert asyncio.run(provider.transcribe("/no/such/audio.ogg")) == TranscriptionResult()


def test_the_configured_provider_key_is_the_one_channels_transcribe_with():
    class _Groq:
        api_key = "cfg-key"

    class _Config:
        providers = {"groq": _Groq()}

    assert transcription_api_key(_Config()) == "cfg-key"


def _capturing_client(response: httpx.Response, captured: list[dict]):
    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def post(self, *args, **kwargs):
            captured.append(kwargs.get("headers") or {})
            return response

    return _Client


def test_whitespace_only_explicit_key_falls_back_to_stripped_env_key(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "  env-key  ")
    audio = tmp_path / "audio.ogg"
    audio.write_bytes(b"audio")
    captured: list[dict] = []
    monkeypatch.setattr(
        "raven.providers.transcription.httpx.AsyncClient",
        _capturing_client(_response(200, {"text": "hello"}), captured),
    )

    provider = GroqTranscriptionProvider(api_key="   ")
    result = asyncio.run(provider.transcribe(audio))

    assert result == TranscriptionResult(text="hello")
    assert captured == [{"Authorization": "Bearer env-key"}]


def test_whitespace_only_keys_return_no_key_diagnosis(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", " \t ")
    provider = GroqTranscriptionProvider(api_key="  \n ")

    result = asyncio.run(provider.transcribe("/no/such/audio.ogg"))

    assert result == TranscriptionResult(diagnosis=_NO_KEY_DIAGNOSIS)


def test_whitespace_only_env_key_without_explicit_key_returns_no_key_diagnosis(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "   ")
    provider = GroqTranscriptionProvider(api_key=None)

    result = asyncio.run(provider.transcribe("/no/such/audio.ogg"))

    assert result == TranscriptionResult(diagnosis=_NO_KEY_DIAGNOSIS)


def test_padded_explicit_key_is_stripped_in_authorization_header(monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    audio = tmp_path / "audio.ogg"
    audio.write_bytes(b"audio")
    captured: list[dict] = []
    monkeypatch.setattr(
        "raven.providers.transcription.httpx.AsyncClient",
        _capturing_client(_response(200, {"text": "hello"}), captured),
    )

    provider = GroqTranscriptionProvider(api_key="  explicit-key  ")
    result = asyncio.run(provider.transcribe(audio))

    assert result == TranscriptionResult(text="hello")
    assert captured == [{"Authorization": "Bearer explicit-key"}]


def test_transcription_api_key_strips_whitespace():
    class _PaddedGroq:
        api_key = "  cfg-key  "

    class _BlankGroq:
        api_key = "   "

    class _PaddedConfig:
        providers = {"groq": _PaddedGroq()}

    class _BlankConfig:
        providers = {"groq": _BlankGroq()}

    assert transcription_api_key(_PaddedConfig()) == "cfg-key"
    assert transcription_api_key(_BlankConfig()) == ""


def test_transcribe_audio_with_blank_config_key_falls_back_to_env_key(monkeypatch, tmp_path):
    from raven.channels.transcribe import transcribe_audio

    class _BlankGroq:
        api_key = "   "

    class _Config:
        providers = {"groq": _BlankGroq()}

    monkeypatch.setenv("GROQ_API_KEY", "env-key")
    audio = tmp_path / "audio.ogg"
    audio.write_bytes(b"audio")
    captured: list[dict] = []
    monkeypatch.setattr(
        "raven.providers.transcription.httpx.AsyncClient",
        _capturing_client(_response(200, {"text": "hello"}), captured),
    )

    key = transcription_api_key(_Config())
    result = asyncio.run(transcribe_audio(audio, key, channel="telegram"))

    assert result == TranscriptionResult(text="hello")
    assert captured == [{"Authorization": "Bearer env-key"}]
