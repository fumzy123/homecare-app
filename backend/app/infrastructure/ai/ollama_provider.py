import asyncio
import json
from collections.abc import AsyncIterator

import httpx

from app.core.exceptions import AppError
from app.interfaces.ai.llm_provider import ChatMessage, LLMReply


class OllamaProvider:
    def __init__(self, base_url: str, model: str, timeout_seconds: float,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip('/')
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.transport = transport

    def _use_thinking(self, messages: list[ChatMessage]) -> bool:
        # Gemma 4 can stop with an empty answer after a tool result when thinking
        # is disabled (ollama/ollama#18861; reproduced locally on 0.40.16).
        # Keep this compatibility workaround here, outside business orchestration.
        # We still expose only content, never the provider's thinking field.
        model_name = self.model.rsplit('/', 1)[-1].split(':', 1)[0]
        return model_name == 'gemma4' and bool(messages) and messages[-1]['role'] == 'tool'

    async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str]:
        """Stream final-answer text only; tool selection is a separate bounded turn."""
        has_text = False
        size = 0
        try:
            async with asyncio.timeout(self.timeout_seconds):
                async with httpx.AsyncClient(timeout=self.timeout_seconds,
                                             transport=self.transport, trust_env=False) as client:
                    async with client.stream('POST', f'{self.base_url}/api/chat', json={
                        'model': self.model, 'messages': messages, 'stream': True,
                        'think': self._use_thinking(messages), 'options': {'num_predict': 512},
                    }) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if not line.strip():
                                continue
                            if len(line) > 65536:
                                raise ValueError('Oversized provider frame')
                            data = json.loads(line)
                            if not isinstance(data, dict) or data.get('error'):
                                raise ValueError('Provider stream error')
                            message = data.get('message', {})
                            if (not isinstance(message, dict)
                                    or message.get('role') != 'assistant'
                                    or not isinstance(data.get('done'), bool)):
                                raise ValueError('Invalid stream frame')
                            if message.get('tool_calls'):
                                raise AppError(502, 'AI_TOOL_LIMIT', 'The AI requested too many lookups. Please try a single date range.')
                            content = message.get('content', '')
                            if not isinstance(content, str):
                                raise ValueError('Invalid content')
                            size += len(content)
                            if size > 32000:
                                raise ValueError('Oversized answer')
                            has_text = has_text or bool(content.strip())
                            if content:
                                yield content
                            if data['done']:
                                if not has_text:
                                    raise ValueError('Empty answer')
                                return
                        raise ValueError('Stream ended without completion')
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise AppError(504, 'AI_TIMEOUT', 'The AI took too long to respond. Please try again.') from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise AppError(503, 'AI_MODEL_UNAVAILABLE', 'The configured AI model is unavailable.') from exc
            raise AppError(502, 'AI_PROVIDER_ERROR', 'The AI service could not complete the request.') from exc
        except httpx.RequestError as exc:
            raise AppError(503, 'AI_UNAVAILABLE', 'The AI service is unavailable. Please try again later.') from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise AppError(502, 'AI_INVALID_RESPONSE', 'The AI service returned an invalid response.') from exc

    async def chat(self, messages: list[ChatMessage], tools: list[dict] | None = None) -> LLMReply:
        # Send tool descriptions with the conversation so Ollama can propose a call.
        # AssistantService receives the proposal and controls its validation/execution.
        try:
            async with asyncio.timeout(self.timeout_seconds):
                async with httpx.AsyncClient(timeout=self.timeout_seconds,
                                             transport=self.transport, trust_env=False) as client:
                    response = await client.post(f'{self.base_url}/api/chat', json={
                        'model': self.model, 'messages': messages, 'stream': False,
                        'think': self._use_thinking(messages), 'options': {'num_predict': 512},
                        **({'tools': tools} if tools else {}),
                    })
                    response.raise_for_status()
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise AppError(504, 'AI_TIMEOUT', 'The AI took too long to respond. Please try again.') from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise AppError(503, 'AI_MODEL_UNAVAILABLE', 'The configured AI model is unavailable.') from exc
            raise AppError(502, 'AI_PROVIDER_ERROR', 'The AI service could not complete the request.') from exc
        except httpx.RequestError as exc:
            raise AppError(503, 'AI_UNAVAILABLE', 'The AI service is unavailable. Please try again later.') from exc

        try:
            data = response.json()
            message = data['message']
            reply = message.get('content', '')
            calls = message.get('tool_calls', [])
            if (data.get('done') is not True or message.get('role') != 'assistant'
                    or not isinstance(reply, str) or not isinstance(calls, list)
                    or (not calls and not reply.strip())):
                raise ValueError('Invalid chat response')
            if calls:
                # Check the provider's message structure here. The application then
                # checks the approved tool name and validates its argument values.
                if not tools or len(calls) != 1:
                    raise ValueError('Unexpected tool calls')
                function = calls[0]['function']
                if not isinstance(function['name'], str) or not isinstance(function['arguments'], dict):
                    raise ValueError('Invalid tool call')
                # Keep only supported protocol fields, never thinking output.
                calls = [{'function': {'name': function['name'], 'arguments': function['arguments']}}]
            return LLMReply(content=reply.strip(), tool_calls=calls)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise AppError(502, 'AI_INVALID_RESPONSE', 'The AI service returned an invalid response.') from exc
