from fastapi import APIRouter, Depends, Query
from app.api.deps import get_credential_service
from app.services.credential_service import CredentialService
from app.schemas.worker_profile import ExpiringCredentialResponse

router = APIRouter(prefix="/credentials", tags=["Compliance"])


@router.get("/expiring", response_model=list[ExpiringCredentialResponse])
def get_expiring_credentials(
    within_days: int = Query(default=30, ge=1, le=365),
    credential_service: CredentialService = Depends(get_credential_service),
):
    return credential_service.get_expiring(within_days)
