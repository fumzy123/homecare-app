from uuid import UUID
from fastapi import APIRouter, Depends, Response
from app.schemas.push_device import PushDeviceProof, PushDeviceRegistration
from app.api.deps import get_push_device_cleanup_service, get_push_device_service

router = APIRouter(tags=["Worker — Push devices"])
cleanup_router = APIRouter(tags=["Worker — Push devices"])


@router.put("/me/push-devices/{installation_id}", status_code=204)
def register_device(installation_id: UUID, payload: PushDeviceRegistration,
                    push_device_service=Depends(get_push_device_service)):
    push_device_service.register(installation_id, payload)
    return Response(status_code=204)


@cleanup_router.post("/push-devices/{installation_id}/revoke", status_code=204)
def revoke_device(installation_id: UUID, payload: PushDeviceProof,
                  push_device_service=Depends(get_push_device_cleanup_service)):
    push_device_service.revoke(installation_id, payload)
    return Response(status_code=204)
