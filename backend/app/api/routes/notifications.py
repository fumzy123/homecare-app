from uuid import UUID
from fastapi import APIRouter, Depends
from app.services.notification_service import NotificationService
from app.api.deps import get_notification_service
from app.schemas.notification import NotificationListResponse

router = APIRouter(prefix="/notifications", tags=["Notifications"])


@router.get("", response_model=NotificationListResponse)
def list_notifications(
    notification_service: NotificationService = Depends(get_notification_service),
):
    return notification_service.list_for_current_admin()


@router.patch("/{notification_id}/read")
def mark_notification_read(
    notification_id: UUID,
    notification_service: NotificationService = Depends(get_notification_service),
):
    notification_service.mark_read(notification_id)
    return {"ok": True}


@router.patch("/{notification_id}/resolve")
def resolve_notification(
    notification_id: UUID,
    notification_service: NotificationService = Depends(get_notification_service),
):
    notification_service.mark_resolved(notification_id)
    return {"ok": True}
