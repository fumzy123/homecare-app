from uuid import UUID
from fastapi import APIRouter, Depends
from app.schemas.assignment import EndAssignments
from app.api.deps import get_assignment_service
from app.services.assignment_service import AssignmentService

router = APIRouter(prefix='/assignments', tags=['Assignments'])


@router.get('')
def list_assignments(worker_id: UUID | None = None, client_id: UUID | None = None,
                     assignment_service: AssignmentService = Depends(get_assignment_service)):
    return assignment_service.list_assignments(worker_id, client_id)


@router.post('/end-review')
def review_end(payload: EndAssignments, assignment_service: AssignmentService = Depends(get_assignment_service)):
    return assignment_service.review_end(payload)


@router.post('/end')
def end_assignments(payload: EndAssignments, assignment_service: AssignmentService = Depends(get_assignment_service)):
    return assignment_service.end_assignments(payload)
