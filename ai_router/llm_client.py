# Copyright (C) 2026 SiliconBrane Inc.
#
# This file is part of KiCad AI Router.
#
# KiCad AI Router is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# KiCad AI Router is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with KiCad AI Router. If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Minimal OpenAI-compatible chat client with tool calling.

Uses urllib only (no third-party deps inside KiCad's Python).
Falls back to parsing a JSON action object out of the message content when
the endpoint/model does not return native tool_calls (the Rev I lesson:
accept the model's native output format instead of idling)."""
import json, re, urllib.request, urllib.error

class LLMError(Exception):
    pass


def _tool_call(call_id, name, args):
    # RepeatGuard and the done handler expect an object before dispatch.
    call = {'id': call_id, 'name': name, 'args': args}
    if not isinstance(args, dict):
        call['args'] = {}
        call['invalid_args'] = True
    return call


class LLMClient:
    def __init__(self, endpoint, model, api_key='', timeout_s=600):
        self.endpoint = endpoint.rstrip('/')
        self.model = model
        self.api_key = api_key
        self.timeout_s = timeout_s

    def chat(self, messages, tools=None):
        body = {'model': self.model, 'messages': messages}
        if tools:
            body['tools'] = tools
            body['tool_choice'] = 'auto'
        req = urllib.request.Request(
            self.endpoint + '/chat/completions',
            data=json.dumps(body).encode('utf-8'),
            headers={'Content-Type': 'application/json',
                     'User-Agent': 'kicad-ai-router/1.0'})
        if self.api_key:
            req.add_header('Authorization', 'Bearer ' + self.api_key)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except urllib.error.URLError as e:
            raise LLMError('endpoint unreachable: %s' % e)
        except Exception as e:
            raise LLMError('request failed: %s' % e)
        try:
            msg = data['choices'][0]['message']
        except Exception:
            raise LLMError('unexpected response shape: %s' % json.dumps(data)[:300])
        calls = []
        for tc in (msg.get('tool_calls') or []):
            fn = tc.get('function') or {}
            args = fn.get('arguments', {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = None
            calls.append(_tool_call(tc.get('id', ''), fn.get('name', ''), args))
        content = msg.get('content') or ''
        if not calls and content:
            # JSON-action fallback: find {"tool": ..., "args"/"arguments": ...}
            m = re.search(r'\{.*\}', content, re.S)
            if m:
                try:
                    obj = json.loads(m.group(0))
                    if isinstance(obj, dict) and 'tool' in obj:
                        args = obj.get('args', {})
                        if not args and 'arguments' in obj:
                            args = obj['arguments']
                        call = _tool_call('fallback', obj['tool'], args)
                        call['from_text'] = True
                        calls.append(call)
                except Exception:
                    pass
        return {'content': content, 'tool_calls': calls, 'raw': msg}
