from pydantic import JsonValue
from app.core.exceptions import AppError

from app.services.shift_service import ShiftService
from app.schemas.ai.tools import ScheduledVisitsArguments
from app.interfaces.ai.tool_handler import ToolContext

class ScheduledVisitsHandler:
    def __init__(self, shift_service: ShiftService):
        # Constructor injection lets the caller supply the authorized scheduling
        # service, or a controlled substitute when testing this adapter.
        self.shift_service = shift_service

    def execute(
        self,
        arguments: ScheduledVisitsArguments,
        context: ToolContext,
    ) -> dict[str, JsonValue]:
        # The caller validates model-supplied dates before execution and supplies
        # context from the authenticated request. The model cannot choose the agency.
        try:
            if self.shift_service.org_id != context.org_id:
                raise AppError(
                    403, "FORBIDDEN",
                    "Agency membership changed. Please try again.",
                )

            # Reuse scheduling's recurrence and modification rules. Calendar-window
            # mode includes effective overlap, such as moved visits and overnight carry-in.
            visits = self.shift_service.get_shifts(
                arguments.from_date,
                arguments.to_date,
                # The service applies this filter within its trusted agency scope.
                worker_id=arguments.worker_id,
                completion_statuses=["scheduled"],
                calendar_window=True,
            )
        except Exception as exc:
            # Keep scheduling/database details private by returning a safe error.
            # This existing broad catch also converts the agency-mismatch AppError above.
            raise AppError(
                503, "AI_VISITS_UNAVAILABLE",
                "Scheduled visits could not be retrieved. Please try again.",
            ) from exc

        # Exclude replaced occurrences and use stable tie-breakers when times match.
        visits = sorted(
            (visit for visit in visits if not visit.replacement_shift_id),
            key=lambda visit: (
                visit.start_time, str(visit.shift_id), visit.date
            ),
        )

        # Count the full filtered result before limiting model-visible rows to 100.
        # Explicit fields keep care notes, addresses, and emails out of the model input.
        return {
            "from_date": arguments.from_date.isoformat(),
            "to_date": arguments.to_date.isoformat(),
            "timezone": context.timezone,
            "status": "scheduled",
            "total_count": len(visits),
            "returned_count": min(len(visits), 100),
            "truncated": len(visits) > 100,
            "visits": [
                {
                    "shift_id": str(visit.shift_id),
                    # The original date identifies an occurrence even after a move.
                    "occurrence_date": visit.date.isoformat(),
                    "start_time": visit.start_time.isoformat(),
                    "end_time": visit.end_time.isoformat(),
                    "client_name": (
                        f"{visit.client.first_name} {visit.client.last_name}"
                    ),
                    "worker_name": (
                        f"{visit.worker.first_name} {visit.worker.last_name}"
                    ),
                }
                for visit in visits[:100]
            ],
        }
