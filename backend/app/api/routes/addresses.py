from fastapi import APIRouter, Depends, Response

from app.api.deps import get_address_service
from app.schemas.address import AddressSearch, AddressSearchResponse
from app.services.address_service import AddressService

router = APIRouter(prefix="/addresses", tags=["Addresses"])


@router.post("/autocomplete", response_model=AddressSearchResponse)
async def autocomplete(
    payload: AddressSearch,
    response: Response,
    address_service: AddressService = Depends(get_address_service),
):
    # POST keeps typed addresses out of routine access-log URLs.
    response.headers["Cache-Control"] = "no-store"
    return await address_service.search(payload.text)
