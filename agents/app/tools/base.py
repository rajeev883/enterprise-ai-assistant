"""What a tool is, and the one place where tools are called."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from app.gateway import parse_object

if TYPE_CHECKING:
    from app.run import Run

Risk = Literal["low", "high"]


class Arguments(BaseModel):
    """Base for a tool's inputs. An unknown field is an error, not ignored."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


A = TypeVar("A", bound=Arguments)
M = TypeVar("M", bound=BaseModel)


class ToolError(Exception):
    """A failure the agent should read about and work around."""

    def __init__(self, message: str, kind: str = "failed") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Tool(Generic[A]):
    name: str
    description: str
    arguments: type[A]
    run: Callable[[Any, "Run"], Awaitable[dict[str, Any]]]
    risk: Risk = "low"
    timeout: float = 30
    # For tools whose action holds more than the model fills in. `prepare` builds the
    # action, which is what a person sees, may edit, and what `run` then gets.
    action: type[Arguments] | None = None
    prepare: Callable[[A, "Run"], dict[str, Any]] | None = None
    # Rules a schema can't express. Applied before a person is asked, and again to
    # what they send back.
    check: Callable[[Arguments], None] | None = None

    def schema(self) -> dict[str, Any]:
        """The tool as a model sees it, in OpenAI's format."""
        parameters = _without_titles(self.arguments.model_json_schema())
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }

    def parse(self, arguments: str) -> A:
        value = parse_object(arguments)
        if value is None:
            raise ToolError("The arguments must be a JSON object", "invalid_arguments")

        return _validated(self.arguments, value)

    def propose(self, arguments: A, run: "Run") -> dict[str, Any]:
        """The full action, ready to be shown to a person."""
        value = self.prepare(arguments, run) if self.prepare else arguments.model_dump()
        return self.validate_action(value).model_dump()

    def validate_action(self, value: dict[str, Any]) -> Arguments:
        action = _validated(self.action or self.arguments, value)
        if self.check:
            self.check(action)
        return action

    async def call(self, action: Arguments, run: "Run") -> dict[str, Any]:
        try:
            async with asyncio.timeout(self.timeout):
                return await self.run(action, run)
        except TimeoutError as exc:
            raise ToolError(f"No result after {self.timeout:.0f} s", "timeout") from exc


def _validated(model: type[M], value: dict[str, Any]) -> M:
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()
        )
        raise ToolError(problems, "invalid_arguments") from exc


def error_result(error: ToolError) -> dict[str, Any]:
    return {"error": {"type": error.kind, "message": str(error)}}


def _without_titles(schema: Any) -> Any:
    """Pydantic adds a title to everything. They cost tokens and say nothing."""
    if isinstance(schema, dict):
        return {
            key: _without_titles(value)
            for key, value in schema.items()
            # A property may be called "title". Then its value is a schema, not text.
            if not (key == "title" and isinstance(value, str))
        }
    if isinstance(schema, list):
        return [_without_titles(item) for item in schema]
    return schema
