from pydantic import JsonValue

from app.interfaces.ai.tool_handler import ToolContext
from app.schemas.ai.catalog import SearchShiftsArguments, AggregateShiftsArguments, DocumentationArguments
from app.services.visit_query_service import VisitQueryService
from app.services.ai.tools.handlers.results import check_scope, json_result


class SearchShiftsHandler:
    def __init__(self, visit_query_service: VisitQueryService):
        self.service = visit_query_service

    def execute(self, arguments: SearchShiftsArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        result = self.service.search(**arguments.model_dump())
        return json_result({**result, 'from_date': arguments.from_date, 'to_date': arguments.to_date,
                            'timezone': context.timezone, 'statuses': arguments.statuses})


class AggregateShiftsHandler:
    def __init__(self, visit_query_service: VisitQueryService):
        self.service = visit_query_service

    def execute(self, arguments: AggregateShiftsArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        result = self.service.aggregate(**arguments.model_dump())
        return json_result({**result, 'from_date': arguments.from_date, 'to_date': arguments.to_date,
                            'timezone': context.timezone, 'statuses': arguments.statuses})


class VisitDocumentationHandler:
    def __init__(self, visit_query_service: VisitQueryService):
        self.service = visit_query_service

    def execute(self, arguments: DocumentationArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        return json_result(self.service.documentation(**arguments.model_dump()))
