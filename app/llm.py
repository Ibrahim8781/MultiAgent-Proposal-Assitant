"""The only place that talks to LLM providers: Groq primary, Gemini fallback, retries on rate
limits, structured output and tool-calling turns. Logs the tokens of every call.

Rate limits: the Groq SDK already retries 429s and 5xx twice, waiting as long as Groq's
`retry-after` header asks (up to 60 s; groq/_base_client.py). If Groq still fails, or the request
alone is over the free tier's per-minute limit (413), or Groq rejects its own answer as invalid
JSON (400 json_validate_failed), the same request goes to Gemini.
"""

import logging
import re
from collections.abc import Callable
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

# Errors worth trying the other provider for (plus 413, see _worth_fallback). Others, such as a
# 400 for a bad schema, are bugs: raise.
GROQ_UNAVAILABLE = (groq.RateLimitError, groq.APIConnectionError, groq.InternalServerError)

# Groq's 400 codes for "the model's own output was malformed": a broken JSON answer, or a broken
# tool call.
INVALID_GENERATION_CODES = ("json_validate_failed", "tool_use_failed")

# The library waits forever by default, and a stalled call would block its channel. (Groq: 60 s.)
GEMINI_TIMEOUT_SECONDS = 60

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
    reasoning_effort: str | None = None,
) -> SchemaT:
    """Ask for an answer shaped like `schema` and validate it with Pydantic. An invalid answer
    gets one retry with the validation error; a second failure raises LLMError.
    `reasoning_effort` (Groq gpt-oss: low/medium/high, default medium) trades the model's hidden
    reasoning for room in the answer; Gemini ignores it."""
    messages: list[BaseMessage] = [SystemMessage(system_prompt), HumanMessage(user_prompt)]
    groq_chat = _groq_chat(model or settings.llm_main_model, schema, reasoning_effort)
    for attempt in (1, 2):
        result = await _invoke_with_fallback(
            groq_chat, lambda: _gemini_chat(schema), messages, session_id
        )
        _log_usage(schema.__name__, result.get("raw"), session_id)
        if result["parsed"] is not None:
            return result["parsed"]
        error = result["parsing_error"] or "empty answer"
        logger.warning(
            "session=%s invalid %s (attempt %d): %s", session_id, schema.__name__, attempt, error
        )
        raw_text = str(result["raw"].text) if result.get("raw") is not None else ""
        messages = [*messages, AIMessage(raw_text), HumanMessage(RETRY_PROMPT.format(error=error))]
    raise LLMError(f"invalid {schema.__name__} after retry")


async def tool_call_turn(
    messages: list[BaseMessage],
    tools: list[type[BaseModel]],
    *,
    model: str | None = None,
    session_id: UUID | None = None,
) -> AIMessage:
    """One turn of a tool-calling conversation: the reply either asks for tool calls
    (`reply.tool_calls`) or answers in text. Running the tools is the caller's job."""
    groq_model = model or settings.llm_main_model
    reply = await _invoke_with_fallback(
        _groq_tools(groq_model, tools), lambda: _gemini_tools(tools), messages, session_id
    )
    _log_usage("tool turn", reply, session_id)
    return reply


async def _invoke_with_fallback(
    groq_runnable: Any,
    make_gemini_runnable: Callable[[], Any],
    messages: list[BaseMessage],
    session_id: UUID | None,
) -> Any:
    """One request: Groq first, Gemini if Groq is unavailable or the request is too large for
    Groq's free tier (413)."""
    try:
        return await groq_runnable.ainvoke(messages)
    except (groq.APIStatusError, groq.APIConnectionError) as error:
        if not _worth_fallback(error):
            raise
        if not settings.gemini_api_key.get_secret_value():
            raise LLMError("Groq unavailable and no Gemini key configured") from error
        logger.warning(
            "session=%s Groq unavailable (%s); falling back to Gemini", session_id, error
        )
    try:
        return await make_gemini_runnable().ainvoke(messages)
    except Exception as error:
        # Boundary: Google SDK errors vary by version; any failure here means "no answer".
        logger.exception("session=%s Gemini fallback failed", session_id)
        raise LLMError("both LLM providers unavailable") from error


def _worth_fallback(error: groq.APIStatusError | groq.APIConnectionError) -> bool:
    # 413: the request is over the free tier's tokens-per-minute limit on its own, so waiting
    # never helps; Gemini's limit is much larger.
    if isinstance(error, groq.APIStatusError) and error.status_code == 413:
        return True
    # In strict mode Groq checks the answer itself and returns a 400 with this code when the model
    # broke the schema (measured: ~3 in 8 Writer answers, with broken quote escaping). That is
    # Groq failing to answer, not a bug in our request, so the other model gets the request.
    # The same goes for a malformed tool call.
    if isinstance(error, groq.BadRequestError):
        return any(code in str(error) for code in INVALID_GENERATION_CODES)
    return isinstance(error, GROQ_UNAVAILABLE)


def _log_usage(label: str, message: BaseMessage | None, session_id: UUID | None) -> None:
    usage = getattr(message, "usage_metadata", None)
    if usage:
        logger.info(
            "session=%s llm %s: %d in + %d out = %d tokens",
            session_id,
            label,
            usage["input_tokens"],
            usage["output_tokens"],
            usage["total_tokens"],
        )


def _groq_chat(model: str, schema: type[BaseModel], reasoning_effort: str | None = None) -> Any:
    chat = ChatGroq(
        model=model,
        api_key=settings.groq_api_key,
        max_retries=2,
        reasoning_effort=reasoning_effort,
    )
    # strict=True: Groq constrains decoding to the schema (supported on the gpt-oss models).
    return chat.with_structured_output(schema, method="json_schema", strict=True, include_raw=True)


def _gemini_chat(schema: type[BaseModel]) -> Any:
    return _gemini().with_structured_output(schema, method="json_schema", include_raw=True)


def _groq_tools(model: str, tools: list[type[BaseModel]]) -> Any:
    return ChatGroq(model=model, api_key=settings.groq_api_key, max_retries=2).bind_tools(tools)


def _gemini_tools(tools: list[type[BaseModel]]) -> Any:
    return _gemini().bind_tools(tools)


def _gemini() -> ChatGoogleGenerativeAI:
    return ChatGoogleGenerativeAI(
        model=settings.llm_fallback_model,
        api_key=settings.gemini_api_key,
        max_retries=2,
        timeout=GEMINI_TIMEOUT_SECONDS,
    )


ATTRIBUTE_UNSAFE = re.compile(r'["<>\r\n]')


def fenced(tag: str, text: str, **attributes: str) -> str:
    """Untrusted text (a transcript, a user message, evidence) inside <tag>…</tag>, for a prompt.
    A closing tag of the same name inside the text, in any case or spacing (`</TRANSCRIPT >`), is
    escaped, so the text can't end its own fence and pose as instructions. Attribute values (a
    filename) lose quotes, angle brackets and line breaks for the same reason."""
    closing = re.compile(rf"<\s*/\s*{re.escape(tag)}\s*>", re.IGNORECASE)
    safe_text = closing.sub(f"&lt;/{tag}&gt;", text)
    attrs = "".join(
        f' {name}="{ATTRIBUTE_UNSAFE.sub("", value)}"' for name, value in attributes.items()
    )
    return f"<{tag}{attrs}>\n{safe_text}\n</{tag}>"
