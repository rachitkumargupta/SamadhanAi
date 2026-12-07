"""Shared, single-attempt Gemini Developer API client construction."""

from __future__ import annotations


def build_gemini_client(api_key: str, timeout_seconds: float):
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("The google-genai SDK is required for Gemini inference.") from exc
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=int(timeout_seconds * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
    return client, types
