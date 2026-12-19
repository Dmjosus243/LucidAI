"""Accès au LLM (Google Gemini) avec sortie JSON robuste."""
import json
import logging
import re

from config import config

logger = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    pass


def llm_available() -> bool:
    return bool(config.LLM_ENABLED and config.GEMINI_API_KEY)


def invoke_text(prompt: str) -> str:
    if not llm_available():
        raise LLMUnavailable("LLM désactivé ou clé absente")
    from langchain_core.messages import HumanMessage
    from langchain_google_genai import ChatGoogleGenerativeAI

    llm = ChatGoogleGenerativeAI(
        model=config.GEMINI_MODEL, api_key=config.GEMINI_API_KEY,
        temperature=0, timeout=60, max_retries=1,
    )
    content = llm.invoke([HumanMessage(content=prompt)]).content
    if isinstance(content, list):
        content = "\n".join(
            (b.get("text", "") if isinstance(b, dict) else getattr(b, "text", "")) for b in content
        )
    return str(content)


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
