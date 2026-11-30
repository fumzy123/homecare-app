from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from app.interfaces.ai.tool_handler import ToolHandler
from app.schemas.ai.tools import ScheduledVisitsArguments, SearchWorkersArguments


Arguments = TypeVar("Arguments", bound=BaseModel)


# Generic links the schema and handler to the same input type. For example,
# ToolDefinition[ScheduledVisitsArguments] pairs that schema with a compatible handler.
@dataclass(frozen=True)
class ToolDefinition(Generic[Arguments]):
    name: str
    description: str
    # Store the Pydantic class so we can generate its JSON schema and later
    # validate a model's proposed arguments into an instance of that class.
    argument_schema: type[Arguments]
    handler: ToolHandler[Arguments]


class ToolRegistry:
    def __init__(self, definitions: list[ToolDefinition[Any]]):
        # Different tools accept different input types, hence Any in this collection.
        # Each entry retains its schema for runtime validation. Handlers carry
        # request-scoped services, so build the registry for that request.
        self._definitions: dict[str, ToolDefinition[Any]] = {}

        for definition in definitions:
            # Reject a collision before it silently replaces a registered handler.
            if definition.name in self._definitions:
                raise ValueError(
                    f"Duplicate tool name: {definition.name}"
                )

            self._definitions[definition.name] = definition

    def get(self, name: str) -> ToolDefinition[Any] | None:
        # Return the complete backend entry. The caller must reject None before execution.
        return self._definitions.get(name)

    def model_tools(self) -> list[dict]:
        # Build JSON-compatible descriptions in the format our provider accepts.
        # The Pydantic class becomes a JSON schema; handler objects stay in the backend.
        # This advertises available operations. Execution happens after a model request.
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.argument_schema.model_json_schema(),
                },
            }
            for tool in self._definitions.values()
        ]


def create_scheduled_visits_tool(
    scheduled_visits_handler: ToolHandler[ScheduledVisitsArguments],
) -> ToolDefinition[ScheduledVisitsArguments]:
    # Bundle metadata with the supplied, agency-scoped handler. Constructing this
    # entry is separate from registering it with ToolRegistry([entry]).
    return ToolDefinition(
        name="get_scheduled_visits",
        description=(
            "Read scheduled-status visits overlapping an inclusive "
            "agency-local date range. Optionally filter by worker_id "
            "(a worker employment ID). Omit worker_id for agency-wide visits. "
            "At most 31 days. Returns the exact matching count and first "
            "100 matching visits. Excludes completed, no-show, dropped "
            "and cancelled visits."
        ),
        argument_schema=ScheduledVisitsArguments,
        handler=scheduled_visits_handler,
    )


def create_search_workers_tool(
    search_workers_handler: ToolHandler[SearchWorkersArguments],
) -> ToolDefinition[SearchWorkersArguments]:
    # Describe the capability for the model and pair it with its validated input
    # type and backend handler. The dependency factory registers this entry later.
    return ToolDefinition(
        name="search_workers",
        description=(
            "Find, list or count workers in the authorized agency. Omit name to list/count all, "
            "optionally filter employment_status. Case-insensitive "
            "partial matching: every supplied word must match the first or last "
            "name. Excludes deleted memberships; includes workers on leave. "
            "Returns a bounded page (10 by default, at most 100) of worker IDs, names and employment "
            "status, plus exact total_count, returned_count, offset and truncated. Use total_count "
            "for counts, not the length of the page. Advance offset for more records. Worker IDs are employment "
            "IDs used by scheduling. When identifying a specific person, ask which one if multiple "
            "workers match; never choose arbitrarily. A list request does not require disambiguation. "
            "This read-only lookup does not retrieve visits."
        ),
        argument_schema=SearchWorkersArguments,
        handler=search_workers_handler,
    )
