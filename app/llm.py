"""The only place that talks to LLM providers: Groq primary, Gemini fallback, retries on rate
limits, structured output.

Rate limits: the Groq SDK already retries 429s and 5xx twice, waiting as long as Groq's
`retry-after` header asks (up to 60 s; groq/_base_client.py). If Groq still fails, the same
request goes to Gemini.
"""

import logging
from typing import Any, TypeVar
from uuid import UUID

import groq
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from pydantic import BaseModel

from app.config import settings

logger = logging.getLogger(__name__)

SchemaT = TypeVar("SchemaT", bound=BaseModel)

# Errors worth trying the other provider for. Others (a 400 for a bad schema) are bugs: raise.
GROQ_UNAVAILABLE = (groq.RateLimitError, groq.APIConnectionError, groq.InternalServerError)

RETRY_PROMPT = (
    "Your previous answer did not match the required JSON schema. Validation error:\n{error}\n"
    "Return the complete answer again as valid JSON that matches the schema."
)


class LLMError(Exception):
    """No valid answer: both providers unavailable, or invalid output twice."""


async def structured_call(
    schema: type[SchemaT],
    system_prompt: str,
    user_prompt: str,
    *,
    model: str | None = None,
    session_id: UUID | None = None,
) -> SchemaT:
    """Ask for an answer shaped like `schema` and validate it with Pydantic. An invalid answer
    gets one retry with the validation error; a second failure raises LLMError."""
    messages: list[BaseMessage] = [SystemMessage(system_prompt), HumanMessage(user_prompt)]
    for attempt in (1, 2):
        result = await _invoke_with_fallback(schema, messages, model, session_id)
        if result["parsed"] is not None:
            return result["parsed"]
        error = result["parsing_error"] or "empty answer"
        logger.warning(
            "session=%s invalid %s (attempt %d): %s", session_id, schema.__name__, attempt, error
        )
        raw_text = str(result["raw"].text) if result.get("raw") is not None else ""
        messages = [*messages, AIMessage(raw_text), HumanMessage(RETRY_PROMPT.format(error=error))]
    raise LLMError(f"invalid {schema.__name__} after retry")


async def _invoke_with_fallback(
    schema: type[BaseModel],
    messages: list[BaseMessage],
    model: str | None,
    session_id: UUID | None,
) -> dict[str, Any]:
    """One structured request: Groq first, Gemini if Groq is unavailable.
    Returns LangChain's include_raw dict: {"raw", "parsed", "parsing_error"}."""
    groq_model = model or settings.llm_main_model
    try:
        return await _groq_chat(groq_model, schema).ainvoke(messages)
    except GROQ_UNAVAILABLE as error:
        if not settings.gemini_api_key.get_secret_value():
            raise LLMError("Groq unavailable and no Gemini key configured") from error
        logger.warning(
            "session=%s Groq unavailable (%s); falling back to Gemini", session_id, error
        )
    try:
        return await _gemini_chat(schema).ainvoke(messages)
    except Exception as error:
        # Boundary: Google SDK errors vary by version; any failure here means "no answer".
        logger.exception("session=%s Gemini fallback failed", session_id)
        raise LLMError("both LLM providers unavailable") from error


def _groq_chat(model: str, schema: type[BaseModel]) -> Any:
    chat = ChatGroq(model=model, api_key=settings.groq_api_key, max_retries=2)
    # strict=True: Groq constrains decoding to the schema (supported on the gpt-oss models).
    return chat.with_structured_output(schema, method="json_schema", strict=True, include_raw=True)


def _gemini_chat(schema: type[BaseModel]) -> Any:
    chat = ChatGoogleGenerativeAI(
        model=settings.llm_fallback_model, api_key=settings.gemini_api_key, max_retries=2
    )
    return chat.with_structured_output(schema, method="json_schema", include_raw=True)
