from dataclasses import dataclass, field
from collections.abc import AsyncIterator
from typing import NotRequired, Protocol, TypedDict


# TypedDict describes the keys in an ordinary message dictionary for type checkers.
# The provider validates incoming model responses at runtime.
class ChatMessage(TypedDict):
    role: str
    content: str
    tool_calls: NotRequired[list[dict]]
    tool_name: NotRequired[str]


@dataclass
class LLMReply:
    content: str = ''
    tool_calls: list[dict] = field(default_factory=list)

    def as_message(self) -> ChatMessage:
        # Include the model's requested call in the conversation before appending
        # our tool result, so the next model turn can associate the two.
        return {'role': 'assistant', 'content': self.content, 'tool_calls': self.tool_calls}


# AssistantService uses this contract. Concrete providers own HTTP and translate
# their responses into LLMReply objects or streamed text chunks.
class LLMProvider(Protocol):
    async def chat(self, messages: list[ChatMessage], tools: list[dict] | None = None) -> LLMReply: ...

    def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str]: ...
