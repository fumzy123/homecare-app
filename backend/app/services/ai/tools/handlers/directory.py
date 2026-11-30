from pydantic import JsonValue

from app.core.enums import OrgMemberRole
from app.core.exceptions import AppError
from app.schemas.ai.catalog import WorkerArguments, ClientArguments, SearchClientsArguments
from app.interfaces.ai.tool_handler import ToolContext
from app.services.org_member_service import OrgMemberService
from app.services.client_service import ClientService
from app.services.query_results import fields
from app.services.ai.tools.handlers.results import check_scope, json_result


class WorkerDetailsHandler:
    def __init__(self, org_member_service: OrgMemberService):
        self.service = org_member_service

    def execute(self, arguments: WorkerArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        worker = self.service.get_member(arguments.worker_id)
        if worker['role'] != OrgMemberRole.home_support_worker:
            raise AppError(404, 'NOT_FOUND', 'Worker not found')
        # Identity and operational planning only; exclude pay, address and contacts.
        return json_result(fields(worker, 'id', 'first_name', 'last_name', 'employment_status',
                                  'employment_type', 'hire_date', 'max_hours_per_week', 'has_vehicle',
                                  'languages', 'on_standby', 'next_shift_at'))


class SearchClientsHandler:
    def __init__(self, client_service: ClientService):
        self.service = client_service

    def execute(self, arguments: SearchClientsArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        return json_result(self.service.search_clients(**arguments.model_dump()))


class ClientDetailsHandler:
    def __init__(self, client_service: ClientService):
        self.service = client_service

    def execute(self, arguments: ClientArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        client = self.service.get_client(arguments.client_id)
        # Care requirements have a separate tool; do not send clinical/contact fields.
        return json_result(fields(client, 'id', 'first_name', 'last_name', 'status'))
