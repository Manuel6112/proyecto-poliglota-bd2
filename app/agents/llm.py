"""Cliente mínimo de Google Gemini. La API key SOLO se lee de variables de entorno."""
import json
import re

from app.config import settings


class LLMUnavailable(RuntimeError):
    pass


_client = None


def _get_client():
    global _client
    if not settings.gemini_api_key or settings.gemini_api_key == "tu_api_key_aqui":
        raise LLMUnavailable("GEMINI_API_KEY no está configurada (revisa tu archivo .env).")
    if _client is None:
        from google import genai
        _client = genai.Client(api_key=settings.gemini_api_key)
    return _client


def generate(prompt: str, temperature: float = 0.1) -> str:
    from google.genai import types
    client = _get_client()
    resp = client.models.generate_content(
        model=settings.gemini_model,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=temperature),
    )
    return resp.text or ""


def extract_code_block(text: str, lang: str = "sql") -> str:
    m = re.search(rf"```(?:{lang})?\s*\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    return (m.group(1) if m else text).strip()


def generate_json(prompt: str):
    text = generate(prompt)
    raw = extract_code_block(text, "json")
    return json.loads(raw)
