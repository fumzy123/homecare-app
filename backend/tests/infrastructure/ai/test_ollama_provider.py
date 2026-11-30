import asyncio
import json

import httpx
import pytest

from app.core.exceptions import AppError
from app.infrastructure.ai.ollama_provider import OllamaProvider


MESSAGES = [{'role': 'user', 'content': 'Hello'}]


def run(handler):
    provider = OllamaProvider('http://ollama.test/', 'gemma4:e4b', 1,
                              transport=httpx.MockTransport(handler))
    return asyncio.run(provider.chat(MESSAGES))


def test_non_streaming_request_and_reply():
    def handler(request):
        assert str(request.url) == 'http://ollama.test/api/chat'
        body = json.loads(request.content)
        assert body['model'] == 'gemma4:e4b'
        assert body['messages'] == MESSAGES
        assert body['stream'] is False
        assert 'tools' not in body
        return httpx.Response(200, json={'done': True, 'message': {
            'role': 'assistant', 'content': ' Hello back ', 'thinking': 'private'}})
    assert run(handler).content == 'Hello back'


@pytest.mark.parametrize('status,code', [(404, 'AI_MODEL_UNAVAILABLE'),
    (500, 'AI_PROVIDER_ERROR'), (429, 'AI_PROVIDER_ERROR')])
def test_http_failures(status, code):
    with pytest.raises(AppError) as error:
        run(lambda request: httpx.Response(status, text='sensitive provider details'))
    assert error.value.code == code
    assert 'sensitive' not in error.value.message


@pytest.mark.parametrize('exception,code', [(httpx.ConnectError, 'AI_UNAVAILABLE'),
    (httpx.ReadTimeout, 'AI_TIMEOUT')])
def test_transport_failures(exception, code):
    def handler(request):
        raise exception('private details', request=request)
    with pytest.raises(AppError) as error:
        run(handler)
    assert error.value.code == code


@pytest.mark.parametrize('body', [None, [], {}, {'done': False},
    {'done': True, 'message': {'role': 'assistant', 'content': ''}},
    {'done': True, 'message': {'role': 'assistant', 'content': 42}},
    {'done': True, 'message': {'role': 'assistant', 'content': 'hi', 'tool_calls': [{}]}}])
def test_invalid_responses(body):
    with pytest.raises(AppError) as error:
        run(lambda request: httpx.Response(200, json=body))
    assert error.value.code == 'AI_INVALID_RESPONSE'


def test_total_deadline():
    async def handler(request):
        await asyncio.sleep(1)
    provider = OllamaProvider('http://ollama.test', 'gemma4:e4b', .01,
                              transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as error:
        asyncio.run(provider.chat(MESSAGES))
    assert error.value.code == 'AI_TIMEOUT'


def test_tool_protocol_round_trip():
    calls = [{'function': {'name': 'get_scheduled_visits',
                          'arguments': {'from_date': '2026-11-10', 'to_date': '2026-11-10'}}}]
    tools = [{'type': 'function', 'function': {'name': 'get_scheduled_visits'}}]
    requests = []
    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            assert body['tools'] == tools
            assert body['think'] is False
            return httpx.Response(200, json={'done': True, 'message': {
                'role': 'assistant', 'tool_calls': calls, 'thinking': 'hidden'}})
        assert body['messages'][1]['tool_calls'] == calls
        assert body['messages'][2]['tool_name'] == 'get_scheduled_visits'
        assert 'tools' not in body
        assert body['think'] is True
        return httpx.Response(200, json={'done': True, 'message': {
            'role': 'assistant', 'content': 'No visits.'}})
    async def exercise():
        provider = OllamaProvider('http://ollama.test', 'gemma4:e4b', 1,
                                  transport=httpx.MockTransport(handler))
        first = await provider.chat(MESSAGES, tools=tools)
        assert first.tool_calls == calls
        final = await provider.chat([*MESSAGES, first.as_message(), {
            'role': 'tool', 'tool_name': 'get_scheduled_visits', 'content': '{"total_count": 0}'}])
        assert final.content == 'No visits.'
    asyncio.run(exercise())


@pytest.mark.parametrize('calls', [[{}], [{'function': {'name': 'x', 'arguments': '{}'}}],
                                  [{'function': {'name': 'x', 'arguments': {}}}] * 2])
def test_malformed_tool_calls(calls):
    provider = OllamaProvider('http://ollama.test', 'gemma4:e4b', 1,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            'done': True, 'message': {'role': 'assistant', 'tool_calls': calls}})))
    with pytest.raises(AppError) as error:
        asyncio.run(provider.chat(MESSAGES, tools=[{'type': 'function'}]))
    assert error.value.code == 'AI_INVALID_RESPONSE'


def frame(content='', done=False, **extra):
    return (json.dumps({'message': {'role': 'assistant', 'content': content, **extra},
                        'done': done}) + '\n').encode()


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize('streaming', [False, True])
@pytest.mark.parametrize('model,after_tool,expected_thinking', [
    ('gemma4:e4b', True, True),
    ('library/gemma4:e4b', True, True),
    ('gemma4:e4b', False, False),
    ('another-model:latest', True, False),
])
def test_tool_result_thinking_workaround_keeps_reasoning_private(
        streaming, model, after_tool, expected_thinking):
    messages = [*MESSAGES]
    if after_tool:
        messages.extend([
            {'role': 'assistant', 'content': '', 'tool_calls': [
                {'function': {'name': 'search_workers', 'arguments': {'name': 'James'}}},
            ]},
            {'role': 'tool', 'tool_name': 'search_workers',
             'content': '{"members": [{"first_name": "James"}]}'},
        ])
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body['think'] is expected_thinking
        assert body['messages'] == messages
        assert body['options']['num_predict'] == 512
        assert 'tools' not in body
        if streaming:
            # Reasoning-only frames must not become visible answer chunks.
            return httpx.Response(200, stream=Stream([
                frame(thinking='private reasoning'),
                frame('Found James.', done=True),
            ]))
        return httpx.Response(200, json={'done': True, 'message': {
            'role': 'assistant', 'content': 'Found James.', 'thinking': 'private reasoning',
        }})

    async def exercise():
        provider = OllamaProvider('http://ollama.test', model, 1,
                                  transport=httpx.MockTransport(handler))
        if streaming:
            assert [chunk async for chunk in provider.stream(messages)] == ['Found James.']
        else:
            reply = await provider.chat(messages)
            assert reply.as_message() == {
                'role': 'assistant', 'content': 'Found James.', 'tool_calls': [],
            }

    asyncio.run(exercise())
    assert len(requests) == 1  # The workaround adds no retry or extra model turn.


def test_stream_yields_before_provider_finishes_and_closes_on_cancel():
    async def exercise():
        release = asyncio.Event()

        class PausedStream(Stream):
            async def __aiter__(self):
                yield frame('Hello ', thinking='private reasoning')
                await release.wait()
                yield frame('world', done=True)

        upstream = PausedStream([])
        def handler(request):
            body = json.loads(request.content)
            assert body['stream'] is True and body['think'] is False
            assert 'tools' not in body
            return httpx.Response(200, stream=upstream)
        provider = OllamaProvider('http://ollama.test', 'gemma4:e4b', 1,
                                  transport=httpx.MockTransport(handler))
        stream = provider.stream(MESSAGES)
        assert await anext(stream) == 'Hello '
        assert not release.is_set() and not upstream.closed
        await stream.aclose()
        assert upstream.closed
    asyncio.run(exercise())


@pytest.mark.parametrize('chunks,code', [
    ([frame('partial')], 'AI_INVALID_RESPONSE'),
    ([b'not json\n'], 'AI_INVALID_RESPONSE'),
    ([b'{"error":"private details"}\n'], 'AI_INVALID_RESPONSE'),
    ([frame(done=True)], 'AI_INVALID_RESPONSE'),
    ([frame('partial'), frame(tool_calls=[{'function': {}}])], 'AI_TOOL_LIMIT'),
    ([frame('x' * 32001, done=True)], 'AI_INVALID_RESPONSE'),
])
def test_bad_stream_never_reports_success(chunks, code):
    upstream = Stream(chunks)
    provider = OllamaProvider('http://ollama.test', 'gemma4:e4b', 1,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=upstream)))
    async def consume():
        return [chunk async for chunk in provider.stream(MESSAGES)]
    with pytest.raises(AppError) as error:
        asyncio.run(consume())
    assert error.value.code == code
    assert 'private' not in error.value.message
    assert upstream.closed


def test_stream_preserves_whitespace_and_split_utf8():
    body = frame(' Hello\n') + frame('Renée 🏠', done=True)
    upstream = Stream([body[i:i+1] for i in range(len(body))])
    provider = OllamaProvider('http://ollama.test', 'gemma4:e4b', 1,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=upstream)))
    async def consume():
        return ''.join([chunk async for chunk in provider.stream(MESSAGES)])
    assert asyncio.run(consume()) == ' Hello\nRenée 🏠'
    assert upstream.closed
