import json
from contextlib import aclosing

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from anyio import CancelScope

from app.schemas.ai.chat import ChatRequest, ChatResponse
from app.api.deps import get_assistant_service
from app.services.ai.assistant_service import AssistantService

router = APIRouter(prefix="/ai", tags=["AI"])


class AssistantStreamingResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Also close generators after a failed send (ASGI 2.4 disconnect),
            # before FastAPI releases the request's database session.
            with CancelScope(shield=True):
                await self.body_iterator.aclose()


@router.post("/chat", response_model=ChatResponse,
             responses={200: {'content': {'text/event-stream': {}}}})
async def chat(
    payload: ChatRequest,
    request: Request,
    assistant_service: AssistantService = Depends(get_assistant_service),
):
    if 'text/event-stream' in request.headers.get('accept', ''):
        async def events():
            async with aclosing(assistant_service.stream_chat(payload)) as stream:
                async for event in stream:
                    yield f'data: {json.dumps(event)}\n\n'
        return AssistantStreamingResponse(events(), media_type='text/event-stream', headers={
            'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no',
        })
    return await assistant_service.chat(payload)
