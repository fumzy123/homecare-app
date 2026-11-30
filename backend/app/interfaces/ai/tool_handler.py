from dataclasses import dataclass
from typing import Protocol, TypeVar
from uuid import UUID

from pydantic import BaseModel, JsonValue


# The backend supplies these values after authorization. Freezing the container
# prevents accidental reassignment; authorization establishes their trust.
@dataclass(frozen=True)
class ToolContext:
    """Request context supplied by the backend after admin authorization."""

    user_id: str
    org_id: UUID
    timezone: str


# Each handler chooses a Pydantic input type, such as ScheduledVisitsArguments.
# Contravariance allows a handler accepting every BaseModel to stand in for one
# accepting a particular model, because it can also handle that narrower input.
Arguments = TypeVar('Arguments', bound=BaseModel, contravariant=True)


# Protocol describes the method a handler must provide. A class with a matching
# method satisfies it without inheriting from ToolHandler. Type checkers verify
# this contract; the caller must still validate arguments at runtime.
class ToolHandler(Protocol[Arguments]):
    def execute(self, arguments: Arguments, context: ToolContext) -> dict[str, JsonValue]:
        """Run a read-only lookup with validated arguments and return a JSON object."""
        ...
