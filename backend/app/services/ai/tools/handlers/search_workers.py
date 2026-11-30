from pydantic import JsonValue

from app.core.enums import OrgMemberRole
from app.core.exceptions import AppError
from app.interfaces.ai.tool_handler import ToolContext
from app.schemas.ai.tools import SearchWorkersArguments
from app.services.org_member_service import OrgMemberService


class SearchWorkersHandler:
    def __init__(self, org_member_service: OrgMemberService):
        # The dependency factory will supply the agency-scoped admin service.
        # Tests can supply a substitute without connecting to a database or LLM.
        self.org_member_service = org_member_service

    def execute(
        self,
        arguments: SearchWorkersArguments,
        context: ToolContext,
    ) -> dict[str, JsonValue]:
        # The dispatcher validates arguments before calling us. Context comes
        # from the backend, and must agree with the injected service's agency.
        if self.org_member_service.org_id != context.org_id:
            raise AppError(
                403, "FORBIDDEN",
                "Agency membership changed. Please try again.",
            )

        # Keep member-search rules in the existing service. The model cannot
        # broaden this worker tool to search owners or other staff roles.
        result = self.org_member_service.search_members(
            arguments.name,
            role=OrgMemberRole.home_support_worker,
            employment_status=arguments.employment_status,
            limit=arguments.limit,
            offset=arguments.offset,
        )

        # The service already returns only identity fields and safe AppErrors.
        # Preserve those errors; JSON mode converts UUIDs and enums for the model.
        return result.model_dump(mode="json")
