"""Provider-neutral conversation messages."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class TextBlock(_Frozen):
    type: Literal["text"] = "text"
    text: str


class ToolCallBlock(_Frozen):
    type: Literal["tool_call"] = "tool_call"
    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    invalid_json: str | None = None
    """The raw arguments when the model sent something that is not a JSON object."""


class ToolResultBlock(_Frozen):
    type: Literal["tool_result"] = "tool_result"
    call_id: str
    content: str
    is_error: bool = False


class OpaqueBlock(_Frozen):
    """Provider data that must be sent back unchanged, such as a thinking block.

    Adapters skip blocks that belong to another provider.
    """

    type: Literal["opaque"] = "opaque"
    provider: str
    data: dict[str, Any]


Block = Annotated[
    TextBlock | ToolCallBlock | ToolResultBlock | OpaqueBlock, Field(discriminator="type")
]


class Message(_Frozen):
    role: Literal["user", "assistant"]
    blocks: tuple[Block, ...]

    @classmethod
    def user(cls, text: str) -> Message:
        return cls(role="user", blocks=(TextBlock(text=text),))

    @classmethod
    def assistant(cls, text: str) -> Message:
        return cls(role="assistant", blocks=(TextBlock(text=text),))

    @property
    def text(self) -> str:
        return "".join(b.text for b in self.blocks if isinstance(b, TextBlock))

    @property
    def tool_calls(self) -> tuple[ToolCallBlock, ...]:
        return tuple(b for b in self.blocks if isinstance(b, ToolCallBlock))


class Usage(_Frozen):
    """Token counts. `input_tokens` excludes tokens read from or written to the cache."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def context_tokens(self) -> int:
        """Tokens this exchange occupies in the context window."""
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )

    @property
    def sent_tokens(self) -> int:
        """Everything the model read, also what came from the cache."""
        return self.context_tokens - self.output_tokens

    def since(self, earlier: Usage) -> Usage:
        """What was used after an earlier total."""
        return Usage(**{k: v - getattr(earlier, k) for k, v in self.model_dump().items()})

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
        )
