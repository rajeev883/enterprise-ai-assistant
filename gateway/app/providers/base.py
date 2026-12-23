"""The internal request/response format and the interface every adapter implements."""

import json
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

import httpx

Role = Literal["system", "user", "assistant", "tool"]
FinishReason = Literal["stop", "length", "content_filter", "tool_calls"]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A model asking for one tool to be run. In a stream it is sent whole, because
    half of its arguments are no use to anyone."""

    id: str
    name: str
    arguments: str  # JSON, as the model wrote it
    # What Gemini needs back with the call, passed through the caller untouched.
    extra_content: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]  # a JSON schema


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str
    tool_calls: tuple[ToolCall, ...] = ()  # on assistant messages
    tool_call_id: str = ""  # on tool messages: the call this is the result of


@dataclass(frozen=True, slots=True)
class CompletionRequest:
    messages: list[Message]
    max_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    stop: list[str] = field(default_factory=list)
    tools: list[Tool] = field(default_factory=list)
    tool_choice: Literal["auto", "none"] = "auto"
    extra_body: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class CompletionResult:
    text: str
    finish_reason: FinishReason
    usage: Usage
    tool_calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class StreamEnd:
    """Always the last event of a successful stream."""

    finish_reason: FinishReason
    usage: Usage


StreamEvent = TextDelta | ToolCall | StreamEnd


class ProviderError(Exception):
    """A provider call failed. Subclasses say whether trying again could help."""

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(message)
        self.provider = provider
        self.message = message


class ProviderTimeout(ProviderError):
    """No response in time."""


class ProviderUnavailable(ProviderError):
    """Connection error, 5xx, or a response that was cut off or unreadable."""


class ProviderRejected(ProviderError):
    """The provider answered with a 4xx. Sending the same request again won't help."""

    def __init__(
        self, provider: str, message: str, status: int, retry_after: str | None = None
    ) -> None:
        super().__init__(provider, message)
        self.status = status
        self.retry_after = retry_after


class Provider(ABC):
    """Translates the internal format to and from one provider's HTTP API."""

    supports_sampling: ClassVar[bool] = True
    timeout_seconds: float | None = None  # None leaves the client's own limit

    def __init__(
        self, name: str, client: httpx.AsyncClient, base_url: str, api_key: str | None = None
    ) -> None:
        self.name = name
        self._client = client
        self._base_url = base_url
        self._api_key = api_key

    @abstractmethod
    async def complete(self, model: str, request: CompletionRequest) -> CompletionResult:
        """Return the whole answer."""

    @abstractmethod
    def stream(self, model: str, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        """Yield TextDelta and ToolCall events as they arrive, then one StreamEnd.

        Raises ProviderError if the stream fails or ends without finishing.
        """

    # --- helpers shared by the adapters ---

    async def _post_json(
        self, path: str, body: dict[str, Any], headers: dict[str, str] | None = None
    ) -> Any:
        with self._translate_errors():
            response = await self._client.post(
                self._base_url + path, json=body, headers=headers, timeout=self._timeout()
            )
            self._raise_for_status(response)
            return response.json()

    @asynccontextmanager
    async def _post_stream(
        self, path: str, body: dict[str, Any], headers: dict[str, str] | None = None
    ) -> AsyncIterator[httpx.Response]:
        with self._translate_errors():
            async with self._client.stream(
                "POST",
                self._base_url + path,
                json=body,
                headers=headers,
                timeout=self._timeout(),
            ) as response:
                if response.is_error:
                    await response.aread()
                    self._raise_for_status(response)
                yield response

    def _timeout(self) -> httpx.Timeout:
        if self.timeout_seconds is None:
            return self._client.timeout
        return httpx.Timeout(self.timeout_seconds, connect=self._client.timeout.connect)

    @contextmanager
    def _translate_errors(self) -> Iterator[None]:
        try:
            yield
        except httpx.TimeoutException as exc:
            raise ProviderTimeout(self.name, f"{self.name} timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(
                self.name, f"Could not reach {self.name}: {type(exc).__name__}"
            ) from exc
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderUnavailable(
                self.name, f"{self.name} sent a response the gateway could not read"
            ) from exc

    def _raise_for_status(self, response: httpx.Response) -> None:
        if not response.is_error:
            return
        status = response.status_code
        detail = _error_detail(response)
        if status >= 500:
            raise ProviderUnavailable(self.name, f"{self.name} returned HTTP {status}: {detail}")
        if status in (401, 403):
            # Providers can echo part of the key in this message, so don't pass it on.
            detail = "the gateway's credentials were refused"
        raise ProviderRejected(
            self.name,
            f"{self.name} returned HTTP {status}: {detail}",
            status,
            response.headers.get("retry-after"),
        )

    def _cut_off(self) -> ProviderUnavailable:
        return ProviderUnavailable(self.name, f"{self.name} ended the stream before finishing")


def new_tool_call_id() -> str:
    """For providers that don't name their calls."""
    return f"call_{uuid.uuid4().hex[:24]}"


def function_schema(tool: Tool) -> dict[str, Any]:
    """OpenAI's way to describe a tool, which Ollama shares."""
    function = {
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.parameters,
    }
    return {"type": "function", "function": function}


def _error_detail(response: httpx.Response) -> str:
    """OpenAI and Anthropic send {"error": {"message": ...}}, Ollama {"error": "..."},
    Cloudflare {"errors": [{"message": ...}]}, Mistral {"message": ...}, NVIDIA {"detail": ...}.
    """
    try:
        body = response.json()
        if isinstance(body, list):  # Gemini wraps the error in a list
            body = body[0]
        if errors := body.get("errors"):
            body = {"error": errors[0]}
        error = body.get("error") or body.get("message") or body["detail"]
        return str(error["message"] if isinstance(error, dict) else error)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return "no details given"


async def iter_lines(response: httpx.Response) -> AsyncIterator[str]:
    """Yield lines split on newlines only.

    httpx's aiter_lines() also splits on characters such as U+2028, which are
    legal inside JSON strings, so it can cut a model's token in half.
    """
    buffer = b""
    async for chunk in response.aiter_bytes():
        *lines, buffer = (buffer + chunk).split(b"\n")
        for line in lines:
            yield line.rstrip(b"\r").decode()
    if buffer:
        yield buffer.decode()


async def iter_sse_data(response: httpx.Response) -> AsyncIterator[str]:
    """Yield the payload of each `data:` line of a server-sent event stream."""
    async for line in iter_lines(response):
        if line.startswith("data:"):
            yield line[5:].strip()


async def iter_ndjson(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    async for line in iter_lines(response):
        if line.strip():
            yield json.loads(line)
