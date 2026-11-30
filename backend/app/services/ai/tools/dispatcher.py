from typing import Any

from pydantic import BaseModel, JsonValue, ValidationError

from app.core.exceptions import AppError
from app.interfaces.ai.tool_handler import ToolContext
from app.services.ai.tools.registry import ToolDefinition, ToolRegistry


class ToolDispatcher:
    def __init__(self, tool_registry: ToolRegistry):
        # Receive the approved tools assembled for this request.
        self.tool_registry = tool_registry

    def _validate_tool_call(
        self,
        tool_call: dict,
    ) -> tuple[ToolDefinition[Any], BaseModel]:
        try:
            # Read the operation requested by the model.
            function = tool_call["function"]
            tool = self.tool_registry.get(function["name"])

            if tool is None:
                raise AppError(
                    502,
                    "AI_INVALID_TOOL_CALL",
                    "The AI requested an unavailable tool.",
                )

            # Use this tool's schema to validate and convert the inputs.
            arguments = tool.argument_schema.model_validate(
                function["arguments"]
            )

            return tool, arguments

        except (ValidationError, KeyError, TypeError, ValueError) as exc:
            # Malformed requests receive a safe error before any handler runs.
            raise AppError(
                502,
                "AI_INVALID_TOOL_CALL",
                "The AI could not form a valid tool request.",
            ) from exc

    def execute(
        self,
        tool_call: dict,
        context: ToolContext,
    ) -> dict[str, JsonValue]:
        # Validation returns the registered tool and its typed arguments.
        tool, arguments = self._validate_tool_call(tool_call)

        # Handler errors retain their existing application error codes.
        return tool.handler.execute(arguments, context)
