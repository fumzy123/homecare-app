import asyncio
import json
from datetime import datetime
from contextlib import aclosing
from zoneinfo import ZoneInfo

from anyio import CancelScope
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from supabase_auth.types import User as SupabaseUser

from app.core.config import settings
from app.core.exceptions import AppError
from app.schemas.ai.chat import ChatRequest, ChatResponse
from app.services.org_service import OrgService
from app.repositories.organization_repository import OrganizationRepository
from app.interfaces.ai.llm_provider import LLMProvider
from app.services.ai.prompts import SYSTEM_MESSAGE
from app.interfaces.ai.tool_handler import ToolContext
from app.services.ai.tools.registry import ToolRegistry
from app.services.ai.tools.dispatcher import ToolDispatcher


async def _run_sync_read(function, *args):
    """Finish session work before cancellation permits request dependency cleanup."""
    # The database service is synchronous. A worker thread keeps its reads from
    # blocking the async event loop while model requests and other work continue.
    task = asyncio.create_task(run_in_threadpool(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Threads cannot be cancelled. Keep the request's session alive until the
        # read finishes, including when a deadline or repeated cancellation fires.
        with CancelScope(shield=True):
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
        if not task.cancelled():
            task.exception()  # Retrieve a failed read without replacing cancellation.
        raise


class AssistantService:
    def __init__(self, db: Session, current_user: SupabaseUser, provider: LLMProvider,
                 tool_registry: ToolRegistry, tool_dispatcher: ToolDispatcher):
        self.db = db
        self.current_user = current_user
        # Resolve agency membership from backend records for the authenticated user.
        self.org_id = OrgService.get_user_org_id(current_user, db)
        self.provider = provider
        self.tool_registry = tool_registry
        self.tool_dispatcher = tool_dispatcher
        self.org_repo = OrganizationRepository(db)

    def _agency_timezone(self) -> str:
        # Relative dates currently use the organization's billing timezone.
        org = self.org_repo.get_by_id(self.org_id)
        if not org:
            raise AppError(404, 'NOT_FOUND', 'Organization not found')
        return org.billing_timezone or 'America/St_Johns'

    async def stream_chat(self, payload: ChatRequest):
        """Keep tool planning private, then emit status/text/completion events."""
        try:
            async with asyncio.timeout(settings.ollama_timeout_seconds):
                yield {'type': 'status', 'stage': 'preparing'}
                timezone = await _run_sync_read(self._agency_timezone)
                today = datetime.now(ZoneInfo(timezone)).date().isoformat()
                messages = [
                    {'role': 'system', 'content': SYSTEM_MESSAGE + f' Agency timezone: {timezone}. Today: {today}.'},
                    {'role': 'user', 'content': payload.message},
                ]
                # Buffer the planning turn so provisional text/tool arguments cannot
                # reach the UI. Both lookup and no-lookup paths use two model turns.
                # Advertise the definitions assembled for this authorized request.
                reply = await self.provider.chat(
                    messages, tools=self.tool_registry.model_tools(),
                )
                if reply.tool_calls:
                    # The assistant owns the conversation's one-call budget.
                    # The dispatcher validates the selected call's name and arguments.
                    if len(reply.tool_calls) != 1:
                        raise AppError(502, 'AI_TOOL_LIMIT',
                                       'The AI requested too many lookups. Please try a single date range.')
                    tool_call = reply.tool_calls[0]
                    yield {'type': 'status', 'stage': 'looking_up_visits'}
                    # Keep trusted identity/agency values separate from the model's dates.
                    context = ToolContext(
                        user_id=str(self.current_user.id),
                        org_id=self.org_id,
                        timezone=timezone,
                    )
                    result = await _run_sync_read(
                        self.tool_dispatcher.execute, tool_call, context,
                    )
                    # Record the requested call, then its result, for the answering turn.
                    messages.append(reply.as_message())
                    # Execution succeeded, so this name has been validated by the dispatcher.
                    messages.append({'role': 'tool', 'tool_name': tool_call['function']['name'],
                                     'content': json.dumps(result)})
                yield {'type': 'status', 'stage': 'responding'}
                # Stream only the final answer after any authorized lookup has finished.
                async with aclosing(self.provider.stream(messages)) as chunks:
                    async for content in chunks:
                        yield {'type': 'delta', 'text': content}
                yield {'type': 'done'}
        except TimeoutError:
            yield {'type': 'error', 'code': 'AI_TIMEOUT'}
        except AppError as exc:
            yield {'type': 'error', 'code': exc.code}
        except Exception:
            # Stream headers may already be sent; send a safe terminal event.
            yield {'type': 'error', 'code': 'AI_UNAVAILABLE'}

    async def chat(self, payload: ChatRequest) -> ChatResponse:
        # JSON responses need a second model turn only when the first requests a tool.
        # Streaming above always uses separate planning and final-answer turns.
        timezone = await _run_sync_read(self._agency_timezone)
        today = datetime.now(ZoneInfo(timezone)).date().isoformat()
        messages = [
            {'role': 'system', 'content': SYSTEM_MESSAGE + f' Agency timezone: {timezone}. Today: {today}.'},
            {'role': 'user', 'content': payload.message},
        ]
        try:
            # One overall model deadline, one allowlisted read, at most two model calls.
            async with asyncio.timeout(settings.ollama_timeout_seconds):
                # Advertise the definitions assembled for this authorized request.
                reply = await self.provider.chat(
                    messages, tools=self.tool_registry.model_tools(),
                )
                if reply.tool_calls:
                    # The assistant owns the conversation's one-call budget.
                    # The dispatcher validates the selected call's name and arguments.
                    if len(reply.tool_calls) != 1:
                        raise AppError(502, 'AI_TOOL_LIMIT',
                                       'The AI requested too many lookups. Please try a single date range.')
                    tool_call = reply.tool_calls[0]
                    context = ToolContext(
                        user_id=str(self.current_user.id),
                        org_id=self.org_id,
                        timezone=timezone,
                    )
                    result = await _run_sync_read(
                        self.tool_dispatcher.execute, tool_call, context,
                    )
                    messages.append(reply.as_message())
                    # Execution succeeded, so this name has been validated by the dispatcher.
                    messages.append({'role': 'tool', 'tool_name': tool_call['function']['name'],
                                     'content': json.dumps(result)})
                    # Give the model the lookup result to summarize. Omitting tool
                    # descriptions closes tool selection for this final turn.
                    reply = await self.provider.chat(messages)
                    if reply.tool_calls:
                        raise AppError(502, 'AI_TOOL_LIMIT', 'The AI requested too many lookups. Please try a single date range.')
                return ChatResponse(reply=reply.content)
        except TimeoutError as exc:
            raise AppError(504, 'AI_TIMEOUT', 'The AI took too long to respond. Please try again.') from exc
