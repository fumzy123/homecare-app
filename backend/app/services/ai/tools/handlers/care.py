from pydantic import JsonValue

from app.interfaces.ai.tool_handler import ToolContext
from app.schemas.ai.catalog import (AssignmentArguments, CareNeedArguments, CoverageArguments,
                                    CareRequestsArguments, CareRequestArguments)
from app.services.assignment_service import AssignmentService
from app.services.weekly_care_need_service import WeeklyCareNeedService
from app.services.placement_service import PlacementService
from app.services.query_results import fields, page
from app.services.ai.tools.handlers.results import check_scope, json_result
from app.core.exceptions import AppError


class SearchAssignmentsHandler:
    def __init__(self, assignment_service: AssignmentService):
        self.service = assignment_service

    def execute(self, arguments: AssignmentArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        result = self.service.list_assignments(arguments.worker_id, arguments.client_id)
        rows = [r for r in result['assignments'] if arguments.status is None or r['status'] == arguments.status]
        # Assignment status and periods are computed by the existing service.
        rows = [fields(r, 'id', 'worker_id', 'worker_name', 'client_id', 'client_name', 'care_slot_id',
                       'placement_id', 'day_of_week', 'start_time', 'end_time', 'starts_on',
                       'stops_from', 'revision_ends_on', 'status', 'end_reason') for r in rows]
        return json_result({'today': result['today'], **page(rows, limit=arguments.limit, offset=arguments.offset)})


class ClientCareNeedHandler:
    def __init__(self, care_need_service: WeeklyCareNeedService):
        self.service = care_need_service

    def execute(self, arguments: CareNeedArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        rows = self.service.get_for_client(arguments.client_id)
        if arguments.version is not None:
            rows = [r for r in rows if r.version == arguments.version]
            if not rows:
                raise AppError(404, 'NOT_FOUND', 'Care revision not found')
        # Return revision boundaries so future drafts cannot be mistaken for active care.
        result = page(rows, limit=10, key='revisions')
        result['revisions'] = [{**fields(r, 'id', 'version', 'effective_from', 'scheduled_from',
                                        'activated_at', 'ends_on', 'imported'),
                               'care_slots': [fields(s, 'id', 'day_of_week', 'start_time', 'end_time')
                                              for s in r.care_slots]} for r in result['revisions']]
        return json_result(result)


class CoverageGapsHandler:
    def __init__(self, care_need_service: WeeklyCareNeedService):
        self.service = care_need_service

    def execute(self, arguments: CoverageArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        rows = self.service.attention_items()
        if arguments.client_id:
            rows = [r for r in rows if r['client_id'] == str(arguments.client_id)]
        return json_result({**page(rows, limit=arguments.limit, offset=arguments.offset),
                            'basis': 'Outstanding coverage in latest care revisions, including proposals; not a date-window count of unfilled visits.'})


def request_row(record):
    return fields(record, 'id', 'client_id', 'client_first_name', 'client_last_name', 'status',
                  'start_date', 'scheduled_from', 'weekly_care_need_id', 'covered_count',
                  'interest_count', 'transition_applied')


class SearchCareRequestsHandler:
    def __init__(self, placement_service: PlacementService):
        self.service = placement_service

    def execute(self, arguments: CareRequestsArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        rows = self.service.list_placements(arguments.status)
        rows = [request_row(r) for r in rows if arguments.client_id is None or r.client_id == arguments.client_id]
        rows.sort(key=lambda r: str(r['id']))
        return json_result(page(rows, limit=arguments.limit, offset=arguments.offset))


class CareRequestDetailsHandler:
    def __init__(self, placement_service: PlacementService):
        self.service = placement_service

    def execute(self, arguments: CareRequestArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        record = self.service.get_placement(arguments.placement_id)
        # Free-text requirements, addresses and interest notes are not needed here.
        slots = [fields(s, 'id', 'day_of_week', 'start_time', 'end_time', 'worker_id',
                        'worker_name', 'replacement_from') for s in record.care_slots]
        interests = [fields(i, 'employment_id', 'first_name', 'last_name', 'care_slot_ids') for i in record.interests]
        return json_result({**request_row(record), 'slots': page(slots), 'interests': page(interests)})
