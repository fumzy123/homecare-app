from fastapi import APIRouter, Depends, Request
from slowapi.util import get_remote_address
from app.schemas.organization import RegisterOrganizationSchema, OrganizationUpdateSchema, OrganizationResponseSchema
from app.api.deps import get_org_admin_service, get_org_owner_service, get_org_user_service
from app.services.org_service import OrgService
from app.core.limiter import limiter

router = APIRouter(prefix="/organization", tags=["Organization"])


# ─────────────────────────────────────────
# 1. Register a new organization + owner
# Authenticated — frontend creates the Supabase user first,
# then calls this endpoint with the JWT to set up the org
# ─────────────────────────────────────────
@router.post("", response_model=None)
@limiter.limit("5/minute", key_func=get_remote_address)
def register_organization(
    request: Request,
    payload: RegisterOrganizationSchema,
    org_service: OrgService = Depends(get_org_user_service),
):
    return org_service.register_organization(payload)


# ─────────────────────────────────────────
# 2. Get current user's organization
# Any admin in the org can view it
# ─────────────────────────────────────────
@router.get("", response_model=OrganizationResponseSchema)
def get_organization(
    org_service: OrgService = Depends(get_org_admin_service),
):
    return org_service.get_organization()


# ─────────────────────────────────────────
# 3. Update organization (owner only)
# ─────────────────────────────────────────
@router.patch("", response_model=OrganizationResponseSchema)
def update_organization(
    payload: OrganizationUpdateSchema,
    org_service: OrgService = Depends(get_org_owner_service),
):
    return org_service.update_organization(payload)


# ─────────────────────────────────────────
# 4. Deactivate organization (owner only)
# Sets is_active = False — not a hard delete
# ─────────────────────────────────────────
@router.delete("")
def delete_organization(
    org_service: OrgService = Depends(get_org_owner_service),
):
    return org_service.delete_organization()
