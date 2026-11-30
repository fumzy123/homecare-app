"""Tool-boundary checks and explicit JSON projections, not business queries."""
from fastapi.encoders import jsonable_encoder
from app.core.exceptions import AppError


def check_scope(service, context):
    if service.org_id != context.org_id:
        raise AppError(403, 'FORBIDDEN', 'Agency membership changed. Please try again.')


def json_result(value):
    # Callers supply explicit dictionaries, never entire ORM objects.
    return jsonable_encoder(value)
