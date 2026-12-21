"""Unique point d'accès au LLM (Google Gemini), via le SDK officiel google-genai.

- Le modèle est lu dans la variable d'environnement GEMINI_MODEL : aucun nom de
  modèle n'est écrit dans le code. Sans GEMINI_MODEL, l'IA est indisponible.
- Toute erreur du fournisseur (modèle retiré ou inconnu, quota, clé invalide…) est
  convertie en LLMError avec un message explicite : elle n'est jamais masquée.
- invoke_json valide la réponse contre un schéma Pydantic (sortie JSON structurée).
"""
import json
import logging
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from config import config

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
TIMEOUT_MS = 60_000


class LLMUnavailable(RuntimeError):
    """IA non configurée (désactivée, clé ou modèle absent)."""


class LLMError(RuntimeError):
    """L'appel au modèle a échoué. Le message est destiné à l'utilisateur."""


def llm_available() -> bool:
    return bool(config.LLM_ENABLED and config.GEMINI_API_KEY and config.GEMINI_MODEL)


def _raison_indisponible() -> str:
    if not config.LLM_ENABLED:
        return "IA désactivée (LLM_ENABLED=false)"
    if not config.GEMINI_API_KEY:
        return "clé GEMINI_API_KEY absente"
    return "modèle GEMINI_MODEL non configuré"


def _client():
    from google import genai
    from google.genai import types

    return genai.Client(api_key=config.GEMINI_API_KEY, http_options=types.HttpOptions(timeout=TIMEOUT_MS))


def _generate(contents, *, json_schema: dict | None = None) -> str:
    if not llm_available():
        raise LLMUnavailable(_raison_indisponible())
    from google.genai import errors, types

    cfg = types.GenerateContentConfig(temperature=0)
    if json_schema is not None:
        cfg = types.GenerateContentConfig(
            temperature=0, response_mime_type="application/json", response_json_schema=json_schema,
        )
    model = config.GEMINI_MODEL
    try:
        response = _client().models.generate_content(model=model, contents=contents, config=cfg)
    except errors.ClientError as e:
        code = getattr(e, "code", None)
        if code == 404:
            raise LLMError(f"Le modèle « {model} » est introuvable ou retiré chez Google : "
                           "mettez à jour GEMINI_MODEL.") from e
        if code in (401, 403):
            raise LLMError("Accès à Gemini refusé : vérifiez GEMINI_API_KEY.") from e
        if code == 429:
            raise LLMError("Quota Gemini dépassé : réessayez plus tard.") from e
        raise LLMError(f"Requête refusée par Gemini (code {code}).") from e
    except errors.APIError as e:
        raise LLMError(f"Service Gemini indisponible (code {getattr(e, 'code', '?')}).") from e
    except Exception as e:  # réseau, délai dépassé…
        logger.warning("Appel Gemini en échec : %s", e)
        raise LLMError("Impossible de joindre le service Gemini (réseau ou délai dépassé).") from e
    text = getattr(response, "text", None)
    if not text:
        raise LLMError("Réponse vide du modèle (contenu bloqué ou non généré).")
    return str(text)


def invoke_text(prompt: str) -> str:
    return _generate(prompt)


def invoke_json(prompt: str, schema: type[T], *, attachments: list[tuple[bytes, str]] | None = None) -> T:
    """Appel à sortie JSON structurée, validée par `schema`.

    attachments : [(octets, type MIME)] pour les images / PDF."""
    contents: list = [prompt]
    if attachments:
        from google.genai import types

        contents = [types.Part.from_bytes(data=data, mime_type=mime) for data, mime in attachments] + [prompt]
    raw = _generate(contents, json_schema=schema.model_json_schema())
    try:
        return schema.model_validate(extract_json(raw))
    except (ValueError, ValidationError) as e:
        raise LLMError("Réponse du modèle non conforme au format attendu.") from e


def extract_json(text: str):
    """Extrait le JSON d'une réponse de LLM, même entourée de ```json ... ``` ou de texte."""
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        start, end = text.find(open_c), text.rfind(close_c)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("Réponse du LLM sans JSON exploitable")
