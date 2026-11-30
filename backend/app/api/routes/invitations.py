from uuid import UUID
from fastapi import APIRouter, Depends, Request
from app.schemas.invitation import CreateInvitationSchema
from app.api.deps import get_invitation_service
from app.services.invitation_service import InvitationService
from app.core.limiter import limiter

router = APIRouter(prefix="/invitations", tags=["Invitations"])


# ─────────────────────────────────────────
# 1. Send an invitation
# Writes to invitations table + sends email
# Only owners and admins can do this
# ─────────────────────────────────────────
@router.post("")
@limiter.limit("20/hour")
def create_invitation(
    request: Request,
    payload: CreateInvitationSchema,
    invitation_service: InvitationService = Depends(get_invitation_service),
):
    return invitation_service.create_invitation(payload)


# ─────────────────────────────────────────
# 2. List all invitations for the org
# Returns pending and accepted
# ─────────────────────────────────────────
@router.get("")
def list_invitations(
    invitation_service: InvitationService = Depends(get_invitation_service),
):
    return invitation_service.list_invitations()


# ─────────────────────────────────────────
# 3. Resend an invitation
# Refreshes invited_at and resends the email
# ─────────────────────────────────────────
@router.post("/{invitation_id}/resend")
@limiter.limit("20/hour")
def resend_invitation(
    request: Request,  # noqa: ARG001 — required by slowapi rate limiter
    invitation_id: UUID,
    invitation_service: InvitationService = Depends(get_invitation_service),
):
    return invitation_service.resend_invitation(invitation_id)


# ─────────────────────────────────────────
# 4. Revoke an invitation
# ─────────────────────────────────────────
@router.delete("/{invitation_id}")
def revoke_invitation(
    invitation_id: UUID,
    invitation_service: InvitationService = Depends(get_invitation_service),
):
    return invitation_service.revoke_invitation(invitation_id)
