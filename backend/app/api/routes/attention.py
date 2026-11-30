from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, Query
from app.schemas.attention import AttentionResponse
from app.api.deps import get_activity_service, get_attention_service
from app.schemas.activity import ActivityPage, ReadActivity

router = APIRouter(tags=['Attention'])


@router.get('/attention-items', response_model=AttentionResponse)
def attention_items(attention_service=Depends(get_attention_service)):
    return attention_service.list_items()


@router.get('/activity', response_model=ActivityPage)
def activity(scope: Literal['mine', 'agency'] = 'agency', day: date | None = None,
             situation: str | None = Query(None, max_length=200), cursor: str | None = Query(None, max_length=150),
             limit: int = Query(30, ge=1, le=100), kind: Literal['all', 'completed', 'update'] = 'all',
             activity_service=Depends(get_activity_service)):
    return activity_service.list_entries(scope, day, situation, cursor, limit, kind)


@router.patch('/activity/read')
def read_activity(payload: ReadActivity, activity_service=Depends(get_activity_service)):
    activity_service.mark_read(payload)
    return {'ok': True}
