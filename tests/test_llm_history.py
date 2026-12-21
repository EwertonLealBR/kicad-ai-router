# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the second request through the real chat client and RepeatGuard (refs #339)."""
import io
import json
import urllib.request

from ai_router import orchestrator


class _Pipe:
    board_path = 'example.kicad_pcb'

    def tool_finish_leg(self, net):
        return {'net': net}

    def finalize(self):
        return 'board'

    def tool_gate(self, board=None):
        return {}


def _exchange(monkeypatch, first):
    requests, logs = [], []

    def endpoint(req, timeout):
        requests.append(json.loads(req.data))
        reply = first if len(requests) == 1 else {'content': 'Finished'}
        return io.BytesIO(json.dumps({'choices': [{'message': reply}]}).encode())

    monkeypatch.setattr(urllib.request, 'urlopen', endpoint)
    orchestrator.run_llm({'endpoint': 'https://example.invalid', 'model': 'test'},
                         _Pipe(), logs.append)
    assert len(requests) == 2
    return requests[1]['messages'][-2:], logs


def _native(arguments):
    # A provider can use "fallback" as a real call ID.
    return {'tool_calls': [{'id': 'fallback', 'type': 'function',
                            'function': {'name': 'finish_leg', 'arguments': arguments}}]}


def test_text_action_returns_observation_without_orphan_tool(monkeypatch):
    text = '{"tool":"finish_leg","arguments":{"net":"ABC"}}'
    (assistant, result), _ = _exchange(monkeypatch, {'content': text})
    assert assistant == {'role': 'assistant', 'content': text}
    assert result == {'role': 'user', 'content': 'Tool finish_leg result: {"net": "ABC"}'}


def test_native_result_keeps_its_call_id(monkeypatch):
    first = _native('{"net":"ABC"}')
    (assistant, result), _ = _exchange(monkeypatch, first)
    assert assistant['tool_calls'] == first['tool_calls']
    assert result == {'role': 'tool', 'tool_call_id': 'fallback', 'content': '{"net": "ABC"}'}


def test_native_non_object_arguments_reach_guard_as_empty_dict(monkeypatch):
    for raw in ('[1,2]', '"word"', 'null', '42', 'false', '{bad'):
        (_, result), logs = _exchange(monkeypatch, _native(raw))
        assert result['role'] == 'tool'
        assert json.loads(result['content']) == {'net': ''}
        assert any('non-object arguments' in line for line in logs)


def test_text_action_non_object_arguments_do_not_crash(monkeypatch):
    for key in ('args', 'arguments'):
        text = json.dumps({'tool': 'finish_leg', key: [1, 2]})
        (_, result), logs = _exchange(monkeypatch, {'content': text})
        assert result == {'role': 'user', 'content': 'Tool finish_leg result: {"net": ""}'}
        assert any('non-object arguments' in line for line in logs)


def test_text_action_preserves_alternate_arguments(monkeypatch):
    text = '{"tool":"finish_leg","args":{},"arguments":{"net":"ABC"}}'
    (_, result), logs = _exchange(monkeypatch, {'content': text})
    assert result['content'] == 'Tool finish_leg result: {"net": "ABC"}'
    assert all('non-object arguments' not in line for line in logs)
