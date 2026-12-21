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

"""Orchestrator: drives the deterministic pipeline tools, either with an
LLM (OpenAI-compatible endpoint) making the strategy decisions, or with a
deterministic AUTO policy that encodes the same playbook as rules.

The LLM never emits geometry. It only chooses among verified tool moves;
constraints (layer law, clearances) are enforced inside the tools."""
import json
try:
    from .llm_client import LLMClient, LLMError
except ImportError:
    from llm_client import LLMClient, LLMError
try:
    from .pipeline import Pipeline, cost_tail, fault_count, parse_layer_cost, starved_delta, _final_key, _unc_key
except ImportError:
    from pipeline import Pipeline, cost_tail, fault_count, parse_layer_cost, starved_delta, _final_key, _unc_key
try:
    from .config import DEFAULTS as _CFG_DEFAULTS
except Exception:
    try:
        from config import DEFAULTS as _CFG_DEFAULTS
    except Exception:
        _CFG_DEFAULTS = {}

PLAYBOOK = """You are the strategy layer of a PCB routing pipeline. Read the
board's actual stackup from board_summary (copper_layers, pour_nets): on the
4-layer test board that is F.Cu / B.Cu signal, In1.Cu GND plane, and an In2.Cu
+3V3 plane that IS routable unless the run's layer law bans it (no_tracks_on).
A deterministic
router (TraceMaker) and scripted finishers do ALL geometry. You never draw
tracks; you decide priorities and which tool runs next, using tool results.

Procedure (measured on real boards; follow it):
1. Call board_summary and scorecard first to orient.
2. Call route with first_nets = the RF net plus the main power nets
   (e.g. GNSS_RF_IN, +5V, V_BAT+). first_nets route first and other nets
   may not rip them.
3. Call gate after every route. Judge by: signal_items / split_signal_nets =
   real failures; pour_items = GND pour fragmentation (NOT signal
   failures; they are handled at the end by stitch_gnd).
4. Triage: if a pass leaves failed signal connections, promote the failed
   nets into first_nets (keep the earlier ones) and route again from the
   clean base. Do at most 4 route passes.
5. If the SAME net fails on two passes, stop re-running the whole board:
   call finish_leg for that net (it displaces one blocking net locally,
   routes the leg, and re-bridges the displaced net).
5b. If finish_leg cannot close a net whose fragments sit far apart,
   call long_finish for that net: a large-window hard A* over several
   anchor pairs. It displaces nothing -- it draws only when a fully
   legal path exists, so a no_path there means genuine congestion.
5c. If several signal nets in the same area stay split after that,
   call ilp_repair with the group: it prices every net's displacement
   candidates and picks a joint, conflict-free set (0-1 ILP). A group
   that comes back unrouted is congestion-bound; report it as such.
6. When signal failures reach zero, call stitch_gnd once, then gate.
7. Call done when the gate shows 0 unconnected, or when no tool can make
   further progress. Report the final numbers honestly.

Rules: never put GND or 3V3 in first_nets -- they are plane nets, served
by the pours, and are never track-routed. Prefer route from the clean
base (from_current=false) for triage passes. When you call done, quote
the LAST gate result's exact numbers; never claim a net is resolved
unless the gate after the fix shows it.
Never ask to route on In1.Cu (the GND plane); the tools enforce
this anyway. Do not repeat a tool call with identical arguments. If a
tool errors, read the error and adapt; do not retry it verbatim."""

TOOLS = [
    {'type': 'function', 'function': {'name': 'board_summary', 'description': 'Board orientation: nets, pad counts, split nets (pads in >1 component), track/via counts.', 'parameters': {'type': 'object', 'properties': {}}}},
    {'type': 'function', 'function': {'name': 'scorecard', 'description': 'Physics scorecard: worst decoupling caps by distance to nearest same-net pad.', 'parameters': {'type': 'object', 'properties': {}}}},
    {'type': 'function', 'function': {'name': 'skeleton', 'description': 'Pour skeletons (#63): per-pour pad components, severed spanning-tree edges, and the reserved-corridor intrusion census of the current board.', 'parameters': {'type': 'object', 'properties': {}}}},
    {'type': 'function', 'function': {'name': 'fix_violations', 'description': 'Repair router-added copper faults on connected nets (#155): diff DRC faults against the base board, rip the offending net within 3 mm, re-close exactly. Gate-verified; reverts if faults do not strictly drop.', 'parameters': {'type': 'object', 'properties': {}}}},
    {'type': 'function', 'function': {'name': 'route', 'description': 'One TraceMaker pass. From the clean base unless from_current is true.', 'parameters': {'type': 'object', 'properties': {'first_nets': {'type': 'array', 'items': {'type': 'string'}}, 'work': {'type': 'integer'}, 'from_current': {'type': 'boolean'}}}}},
    {'type': 'function', 'function': {'name': 'gate', 'description': 'KiCad DRC gate with zone refill: unconnected decomposed into pour vs signal, violation classes, split nets.', 'parameters': {'type': 'object', 'properties': {}}}},
    {'type': 'function', 'function': {'name': 'finish_leg', 'description': 'Scripted in-place finisher for one net: grid A*, single-net displacement if blocked, re-bridge of the displaced net.', 'parameters': {'type': 'object', 'properties': {'net': {'type': 'string'}}, 'required': ['net']}}},
    {'type': 'function', 'function': {'name': 'long_finish', 'description': 'Large-window hard-A* finisher for one split signal net: tries several cross-cluster anchor pairs over a board-scale window, no displacement. For far-apart fragments finish_leg cannot reach.', 'parameters': {'type': 'object', 'properties': {'net': {'type': 'string'}}, 'required': ['net']}}},
    {'type': 'function', 'function': {'name': 'ilp_repair', 'description': 'Joint 0-1 ILP repair for a group of split signal nets in the same area: prices each net\'s displacement candidates, builds the exact conflict graph, and executes a jointly compatible set of legs.', 'parameters': {'type': 'object', 'properties': {'nets': {'type': 'array', 'items': {'type': 'string'}}}, 'required': ['nets']}}},
    {'type': 'function', 'function': {'name': 'stitch_gnd', 'description': 'Find floating GND pad clusters (pour islands) and stitch each to the plane with a via.', 'parameters': {'type': 'object', 'properties': {}}}},
    {'type': 'function', 'function': {'name': 'heal', 'description': 'Rejoin split pour-net (plane) fragments with additive bridges, including a via hunt through the fragment plane island when its pads sit in a copper pocket. Gate-verified.', 'parameters': {'type': 'object', 'properties': {}}}},
    {'type': 'function', 'function': {'name': 'prune', 'description': 'Remove dead copper islands (track/via components touching no pad and no zone). Self-verified; cannot change pad connectivity.', 'parameters': {'type': 'object', 'properties': {}}}},
    {'type': 'function', 'function': {'name': 'done', 'description': 'End the run with a summary note.', 'parameters': {'type': 'object', 'properties': {'note': {'type': 'string'}}}}},
]

def _dispatch(pipe, name, args):
    if name == 'board_summary': return pipe.tool_board_summary()
    if name == 'scorecard': return pipe.tool_scorecard()
    if name == 'skeleton': return pipe.tool_skeleton()
    if name == 'fix_violations': return pipe.tool_fix_violations()
    if name == 'route': return pipe.tool_route(args.get('first_nets') or [], args.get('work'), bool(args.get('from_current')))
    if name == 'gate': return pipe.tool_gate()
    if name == 'finish_leg': return pipe.tool_finish_leg(args.get('net', ''))
    if name == 'long_finish': return pipe.tool_long_finish(args.get('net', ''))
    if name == 'ilp_repair': return pipe.tool_ilp_repair(args.get('nets') or [])
    if name == 'stitch_gnd': return pipe.tool_stitch()
    if name == 'heal': return pipe.tool_heal()
    if name == 'prune': return pipe.tool_prune()
    raise ValueError('unknown tool ' + name)

def _trim(result, limit=3500):
    s = json.dumps(result)
    return s if len(s) <= limit else s[:limit] + '...[trimmed]'

def _cfg_int(cfg, key, default):
    """Config int with a forgiving read (#138 (B13) smaller
    item): a non-numeric max_tool_calls used to crash an
    LLM-mode job outright at int(...); fall back to the default
    instead.  (The backend's S6 clamps in run_job cover job
    overrides; this covers every other config source.)"""
    try:
        return int(cfg.get(key, default))
    except (TypeError, ValueError):
        return default


# Pre-Exam Polish (plan.md Section C): two-tier target-keyed
# RepeatGuard for run_llm. Tier 1 (repeat): an identical call
# (same tool, same canonicalised args) that keeps failing -- or
# keeps returning the exact payload the model already saw, i.e.
# no progress -- is refused after REPEAT_LIMIT executions.
# Tier 2 (streak): consecutive failures against the same target
# entity are refused after STREAK_LIMIT executions, however the
# other parameters are dithered. The target entity is the call's
# net/nets/ref/refs argument; on this toolset route's first_nets
# is its target argument and is keyed the same way. Progress
# (a payload carrying new information) resets the counters of
# the call that made it -- its repeat key and its (tool,
# target) streak key -- and no others (#239). A refusal is
# handed back as a tool payload carrying an explicit
# strategy-switch hint; the run itself continues.
REPEAT_LIMIT = 2
STREAK_LIMIT = 4


def _guard_call_key(name, args):
    return (name, json.dumps(args or {}, sort_keys=True, default=str))


def _guard_target_key(name, args):
    # #239 (6b): the streak key carries the TOOL name. The
    # refusal hint advises switching tools on the same target;
    # keyed on the target alone, the advised switch was itself
    # refused the moment one tool had tripped the streak.
    args = args or {}
    for k in ('net', 'ref'):
        v = args.get(k)
        if isinstance(v, str) and v:
            return (name, k, v)
    for k in ('nets', 'refs', 'first_nets'):
        v = args.get(k)
        if isinstance(v, (list, tuple)) and v:
            return (name, 'nets', tuple(sorted(str(x) for x in v)))
    return None


# #239 (6a): the pipeline tools report failure as STATUS
# dicts ({'status': 'reverted_faults'}, {'status': 'failed'},
# {'status': 'no_board'}, ...) with no 'error' key -- the old
# error-only test never counted a real routing failure, so
# neither tier ever armed outside the exception path.
_FAIL_STATUSES = frozenset(['failed', 'no_board', 'no_path',
                             'reverted', 'reverted_faults', 'error'])


def _payload_failed(parsed):
    if not isinstance(parsed, dict):
        return False
    if parsed.get('error'):
        return True
    st = parsed.get('status')
    if st in _FAIL_STATUSES:
        return True
    # A route-family 'done' that routed nothing made no
    # progress against its target: count it as a failure.
    if st in ('done', 'ok') and 'routed' in parsed \
            and not parsed.get('routed'):
        return True
    return False


class RepeatGuard(object):
    def __init__(self):
        self._repeat = {}        # call key -> consecutive fail/no-progress count
        self._streak = {}        # target key -> consecutive failure count
        self._last_payload = {}  # call key -> last payload the model saw

    def check(self, name, args):
        """Refusal payload dict if this call must not execute, else None."""
        ck = _guard_call_key(name, args)
        if self._repeat.get(ck, 0) >= REPEAT_LIMIT:
            return self._refusal(name, args, 'repeat', self._repeat[ck])
        tk = _guard_target_key(name, args)
        if tk is not None and self._streak.get(tk, 0) >= STREAK_LIMIT:
            return self._refusal(name, args, 'streak', self._streak[tk])
        return None

    def _refusal(self, name, args, tier, count):
        tk = _guard_target_key(name, args)
        if tier == 'repeat':
            why = ('this exact %s call has already failed or made no '
                   'progress %d times' % (name, count))
        else:
            why = ('%s calls have failed %d times in a row against '
                   'target %r' % (name, count, tk[-1] if tk else None))
        hint = ('STOP repeating this call. Switch strategy: use a '
                'different tool for the target (finish_leg / '
                'long_finish / ilp_repair), promote the failing net '
                'into first_nets and re-route from the clean base, '
                'or call done and report the target as '
                'congestion-bound.')
        return {'error': 'RepeatGuard refused the call: %s.' % why,
                'strategy_switch_hint': hint,
                'repeat_guard': {'tier': tier, 'tool': name,
                                 'target': list(tk) if tk else None,
                                 'count': count}}

    def record(self, name, args, payload):
        """Feed back the payload of an EXECUTED call."""
        ck = _guard_call_key(name, args)
        failed = False
        try:
            parsed = json.loads(payload)
            failed = _payload_failed(parsed)
        except Exception:
            failed = False
        if failed:
            self._repeat[ck] = self._repeat.get(ck, 0) + 1
            tk = _guard_target_key(name, args)
            if tk is not None:
                self._streak[tk] = self._streak.get(tk, 0) + 1
        elif payload == self._last_payload.get(ck):
            # Same call, same thing the model already saw: no progress.
            self._repeat[ck] = self._repeat.get(ck, 0) + 1
        else:
            # Progress: new information from THIS call. Reset
            # only this call's counters (#239 (6c)): the old
            # global clear let one successful call anywhere --
            # a board_summary between route attempts -- disarm
            # the guard for every other target, so an
            # alternating loop was never refused.
            self._repeat.pop(ck, None)
            tk = _guard_target_key(name, args)
            if tk is not None:
                self._streak.pop(tk, None)
        self._last_payload[ck] = payload


def _route_info(pipe):
    # v1.12.2 (#170): the last engine pass's structured contract,
    # carried into the run result (the backend writes it into the
    # job status; the dialog result keeps it too).
    lr = getattr(pipe, 'last_route', None) or {}
    return {k: lr.get(k) for k in ('exit_code', 'stopped_by', 'route_open_only', 'open_at_start', 'exit_reason')}  # exit_reason: Phase 1 item 3 Step 2 (None when the engine emitted none)


def run_llm(cfg, pipe, log):
    client = LLMClient(cfg['endpoint'], cfg['model'], cfg.get('api_key', ''), cfg.get('request_timeout_s', 600))
    messages = [{'role': 'system', 'content': PLAYBOOK},
                {'role': 'user', 'content': 'Route this board. Board file: %s. Begin.' % pipe.board_path}]
    max_calls = _cfg_int(cfg, 'max_tool_calls', 48)
    calls_made = 0
    guard = RepeatGuard()
    while calls_made < max_calls:
        if getattr(pipe, 'deadline_passed', None) is not None and pipe.deadline_passed():  # #61: stop starting new work; finalize delivers the best so far
            log('Deadline passed -- finishing with the best board so far (#61)')
            break
        try:
            resp = client.chat(messages, TOOLS)
        except LLMError as e:
            log('LLM error: %s — falling back to AUTO policy for the remainder' % e)
            return run_auto(cfg, pipe, log)
        msg = {'role': 'assistant', 'content': resp['content'] or ''}
        if resp['raw'].get('tool_calls'):
            msg['tool_calls'] = resp['raw']['tool_calls']
        messages.append(msg)
        if resp['content']:
            log('LLM: ' + resp['content'][:300])
        if not resp['tool_calls']:
            log('LLM ended the run without a done call.')
            break
        finished = False
        for call in resp['tool_calls']:
            calls_made += 1
            name, args = call['name'], call['args']
            if call.get('invalid_args'):
                log('Tool %s: non-object arguments, using {}' % name)
            log('Tool: %s %s' % (name, json.dumps(args)[:160]))
            if name == 'done':
                log('LLM done: ' + str(args.get('note', ''))[:300])
                finished = True
                break
            refusal = guard.check(name, args)
            if refusal is not None:
                log('RepeatGuard: refused %s (%s tier)' % (name, refusal['repeat_guard']['tier']))
                payload = _trim(refusal)
            else:
                try:
                    result = _dispatch(pipe, name, args)
                    payload = _trim(result)
                except Exception as e:
                    payload = json.dumps({'error': str(e)[:400]})
                guard.record(name, args, payload)
            # Only a native assistant tool_calls entry can have a tool reply.
            if call.get('from_text'):
                messages.append({'role': 'user', 'content': 'Tool %s result: %s' % (name, payload)})
            else:
                messages.append({'role': 'tool', 'tool_call_id': call['id'] or 'x', 'content': payload})
        if finished: break
    if getattr(pipe, 'deadline_hit', False):
        pipe._record('deadline', {'epoch': pipe._deadline_epoch(), 'hit': True})  # #61
    final = pipe.finalize()
    gate = pipe.tool_gate(final)  # v1.8.2 (#18): report the gate of the DELIVERED file
    return {'final_board': final, 'gate': gate, 'route': _route_info(pipe), 'deadline_hit': bool(getattr(pipe, 'deadline_hit', False)), 'nondeterministic': bool(getattr(pipe, 'nondeterministic', False)) or bool(getattr(pipe, 'deadline_hit', False)), 'engine_flags_ignored': list(getattr(pipe, '_engine_flags_ignored', []) or [])}  # Step 2 hold round: ticked opt-in flags the configured engine does not support, omitted from its command line (see Pipeline._note_engine_flags_ignored)

def default_first_nets(pipe):
    summ = pipe.tool_board_summary()
    # Nets with fewer than 2 pads can never be routed; the summary's
    # 1-pad pseudo-nets (e.g. 'unconnected-(U6-VDD_RF-Pad14)') otherwise
    # leak into first_nets via the RF substring match and waste a slot.
    names = [n['net'] for n in summ['nets'] if n.get('pads', 0) >= 2]
    picks = []
    for n in names:
        if 'RF' in n and 'GND' not in n: picks.append(n)
    for n in names:
        if n.startswith('+') or n.startswith('V_') or n.endswith('+'): picks.append(n)
    seen, out = set(), []
    for p in picks:
        if p not in seen and p not in ('GND', '3V3'):
            seen.add(p); out.append(p)
    return out[:6]

# _unc_key / _final_key are defined in pipeline.py since #61 --
# the best-so-far checkpoint hook prices candidate boards with
# the run key, so it must be the same function this policy's
# best-tracking uses -- and imported above, so
# orchestrator._final_key still resolves for its callers/tests.

def _b_needs_escalation(gate):
    # v1.12.2 (#179): B is kept only when it left NOTHING split.
    # The original condition looked at split SIGNAL nets alone, so
    # a B run whose only splits were POUR nets (the v1.12.2 Stage C
    # sample-2 shape: split_pour [GND], split_signal []) never
    # escalated -- yet a pour split is exactly what Variant A's
    # different layer law can change. A is still kept only when
    # the final key prefers it, so this can only add the A run,
    # never force its result.
    g = gate or {}
    return bool((g.get('split_signal_nets') or []) or (g.get('split_pour_nets') or []))

def run_auto(cfg, pipe, log):
    # v1.8 layer-law policy (dataset-v3: SBS 333 vs VBS 289 on 54
    # multilayer boards -- the 44-connection gap is layer-law-driven).
    # On a >=4-layer board with an In2.Cu pour, run Variant B (In2
    # banned) first: B keeps the plane solid and wins or ties on most
    # boards. Escalate to Variant A only when B leaves split SIGNAL
    # nets, and keep the better final by the run key. Simulated on the
    # grid: policy total 309 vs A-fixed 334 / B-fixed 340 (oracle 290),
    # escalating on 21 of 54 boards. An explicit non-default law or
    # layer_law_policy='off' disables it.
    _law_raw = [x.strip() for x in str(cfg.get('no_tracks_on') or 'In1.Cu').split(',') if x.strip()]  # v1.9 (M4): set compare -- the old string equality misread 'In1.Cu ' / spacing variants as a non-default law and skipped the policy
    # v1.11 (#73): an explicit layer_cost disables the policy, the
    # same precedent as an explicit non-default no_tracks_on -- the
    # user has priced the layers themselves, so the run must not
    # silently re-ban one of them as a 'variant'. An invalid spec is
    # treated as off by the pipeline, so it does not disable
    # anything here either.
    _cost_pairs, _cost_err = parse_layer_cost(cfg.get('layer_cost', ''))
    if _cost_pairs:
        log('Layer-law policy: explicit layer_cost (%s) -- auto escalation disabled' % cfg.get('layer_cost'))
        return _run_auto_once(cfg, pipe, log)
    _law = set(_law_raw); _summ0 = None
    if cfg.get('layer_law_policy', 'auto') == 'auto':
        # v1.10.1 (#49): resolve the law against the board's own layer
        # names before comparing -- 'GND' or 'in1.cu' in the config IS
        # the default law on a board that names In1.Cu 'GND'.
        _summ0 = pipe.tool_board_summary()
        _aliases = _summ0.get('layer_aliases') or {}
        _law = {_aliases.get(x.lower(), x) for x in _law_raw}
    if cfg.get('layer_law_policy', 'auto') == 'auto' and _law == {'In1.Cu'}:
        summ = _summ0
        layers = summ.get('copper_layers') or []
        pour_layers = summ.get('pour_layers') or {}
        if len(layers) >= 4 and any('In2.Cu' in (ls or []) for ls in pour_layers.values()):
            # v1.12.3 (#191): Variant B runs on its OWN Pipeline,
            # built from an explicit cfg copy -- the construction
            # Variant A below already used. The old code switched B
            # on by mutating the caller's cfg and reusing the pipe
            # the caller had already constructed; since #189 the
            # Pipeline works on a construction-time copy of cfg, so
            # the mutation never reached it and 'Variant B' ran
            # Variant A's law while the log claimed In2 was banned.
            import time as _time; _time.sleep(1.1)  # pipe_b needs a distinct workdir stamp
            cfg_b = dict(cfg); cfg_b['no_tracks_on'] = 'In1.Cu,In2.Cu'
            log('Layer-law policy: Variant B (In2 banned) first on this %d-layer pour board' % len(layers))
            pipe_b = Pipeline(cfg_b, pipe.board_path, log)
            pipe_b.best_so_far_path = getattr(pipe, 'best_so_far_path', None)  # #61: the variants share the caller's checkpoint artifact
            _shared_best = getattr(pipe, '_best_state', None)  # #61: ... and its best-key state, so neither variant can overwrite the other's better board with a worse one
            if _shared_best is not None: pipe_b._best_state = _shared_best
            res_b = _run_auto_once(cfg_b, pipe_b, log)
            # #241: a deadline-bound B must not escalate -- the
            # shared deadline has passed, so Variant A could
            # only burn its setup (sleep, a new Pipeline,
            # gate/summary/scorecard) before its first routing
            # tool raises DeadlinePassed. B's result, with its
            # checkpointed best-so-far, is the deliverable.
            _b_dl = getattr(pipe_b, 'deadline_passed', None)
            if res_b.get('deadline_hit') or (_b_dl is not None and _b_dl()):
                log('Layer-law policy: Variant B hit the shared deadline -- keeping B (no escalation past the deadline)')
                return res_b
            if not _b_needs_escalation(res_b['gate']):
                log('Layer-law policy: B left no split nets -- keeping B')
                return res_b
            log('Layer-law policy: B left split nets (signal %s, pour %s) -- escalating to Variant A' % (res_b['gate'].get('split_signal_nets'), res_b['gate'].get('split_pour_nets')))
            import time as _time; _time.sleep(1.1)  # pipe2 needs a distinct workdir stamp
            cfg2 = dict(cfg); cfg2['no_tracks_on'] = 'In1.Cu'
            pipe_a = Pipeline(cfg2, pipe.board_path, log)
            pipe_a.best_so_far_path = getattr(pipe, 'best_so_far_path', None)  # #61: shared checkpoint artifact (see Variant B)
            _shared_best = getattr(pipe, '_best_state', None)  # #61: shared best-key state
            if _shared_best is not None: pipe_a._best_state = _shared_best
            res_a = _run_auto_once(cfg2, pipe_a, log)
            ka, kb = _final_key(res_a['gate']), _final_key(res_b['gate'])
            log('Layer-law policy: A key %s vs B key %s -- keeping %s' % (ka, kb, 'A' if ka < kb else 'B'))
            keep = res_a if ka < kb else res_b
            # #241: the kept result carries the RUN's deadline
            # label -- if either variant was deadline-bound,
            # the delivered result was too.
            keep['deadline_hit'] = bool(res_a.get('deadline_hit')
                                        or res_b.get('deadline_hit'))
            keep['nondeterministic'] = bool(res_a.get('nondeterministic')
                                            or res_b.get('nondeterministic'))
            return keep
    return _run_auto_once(cfg, pipe, log)

def _run_auto_once(cfg, pipe, log):
    log('AUTO policy: base gate + summary + scorecard')
    pipe.tool_gate()  # base gate: input-board DRC, so later gates read as deltas
    pipe.tool_board_summary()
    pipe.tool_scorecard()
    policy = cfg.get('first_nets_policy', 'auto')
    if policy == 'none':
        first = []
    elif policy == 'most_pads':
        summ = pipe.tool_board_summary()
        pour = set(summ.get('pour_nets') or [])
        cand = [n for n in summ['nets'] if n.get('pads', 0) >= 2 and n['net'] not in pour]
        cand.sort(key=lambda n: -n.get('pads', 0))
        first = [n['net'] for n in cand[:12]]
    else:
        first = default_first_nets(pipe)
    log('Initial first_nets: %s' % first)
    max_passes = int(cfg.get('max_passes', 4))
    scheme = str(cfg.get('pass_advice', 'promote')).lower()
    prio = None; regs = None
    failed_once, failed_twice = set(), set()
    gate = None
    best = None
    prev_sig = None
    base_gate = pipe.tool_gate(pipe.base)  # v1.9.6 (#37): the portfolio skip guard needs the base fault count
    # v1.11.5 (#123): the literal fallback matches config.py ('tm_relax', was '')
    engines = [e.strip() for e in str(cfg.get('engine_portfolio', _CFG_DEFAULTS.get('engine_portfolio', 'tm_relax'))).split(',') if e.strip()]
    if engines:
        try:
            pg = pipe.tool_portfolio(engines)
        except Exception as e:
            log('Portfolio stage failed (%s) -- continuing with TraceMaker passes' % e)
            pg = None
        if pg is not None:
            if (pipe.last_gate or {}).get('board') != pipe.current:
                pg = pipe.tool_gate(pipe.current)  # last_gate may hold a losing candidate's gate
            best = (_final_key(pg), pipe.current)  # v1.11.4 (#115): was an inline copy of this key's shape
            gate = pg
            # v1.9.6 (#37): skip passes ONLY for a winner that is fully
            # connected (any net kind -- split_nets excludes GND, so
            # pour splits are checked explicitly) AND no dirtier than
            # the base board. A dirty-but-connected --relax winner
            # previously locked its copper faults in unseen.
            splits_any = (pg.get('split_nets') or []) + (pg.get('split_pour_nets') or [])
            if _unc_key(pg) == 0 and not splits_any and fault_count(pg) <= fault_count(base_gate):
                log('Portfolio board is fully connected and no dirtier than base -- skipping TraceMaker passes')
                max_passes = 0
    for pno in range(1, max_passes + 1):
        try:
            pipe.tool_route(first_nets=first, priority=prio, regions=regs)
        except Exception as e:
            log('Route pass %d failed (%s) — finishing with the best board so far' % (pno, e))
            break
        gate = pipe.tool_gate()
        failing = list(gate.get('split_nets') or [])
        key = _final_key(gate)  # v1.11.4 (#115): len(failing) IS len(gate's split_nets); one key definition, no inline copies
        if best is None or key < best[0]: best = (key, pipe.current)
        if not failing:
            log('All signal nets connected after pass %d' % pno)
            break
        pour = set(gate.get('pour_nets') or [])
        signal_failing = [n for n in failing if n not in pour]
        if not signal_failing:
            log('Only pour nets remain split (%s) — track passes cannot fix pour islands; going to stitch' % failing)
            break
        sig = (gate.get('unconnected_total'), tuple(sorted(signal_failing)))
        if prev_sig is not None and sig == prev_sig:
            log('Pass %d gate identical to the previous pass — plateau; going to finishing' % pno)
            break
        prev_sig = sig
        for n in signal_failing:
            if n in failed_once: failed_twice.add(n)
            failed_once.add(n)
        if scheme == 'priority':
            # v1.9 (Phase 1.3): first_nets stays the initial critical
            # set; the failing CONNECTIONS are ordered via priority
            # pairs from the pass's stuck report (routed first, but
            # NOT protected from rip-up), hardest first.
            stuck_u = (getattr(pipe, 'last_stuck', None) or {}).get('unrouted') or []
            cand = [u for u in stuck_u if u.get('net') not in pour]
            cand.sort(key=lambda u: (-(u.get('fails') or 0), u.get('length_mm') or 0))
            prio = [[u['from'], u['to']] for u in cand[:512]]
            regs = None
            if cfg.get('advice_regions'):
                regs = [{'rect': u['region_mm'], 'reserve_for': [u['net']]} for u in cand[:24] if u.get('region_mm')]
            log('Pass %d failing: %s (priority advice: %d pairs%s)' % (pno, signal_failing, len(prio), (', %d regions' % len(regs)) if regs else ''))
        else:
            for n in signal_failing:
                if n not in first: first.append(n)
            log('Pass %d failing: %s (promoted into first_nets)' % (pno, signal_failing))
        if pno == max_passes: break
    if best and pipe.current != best[1]:
        log('Restoring best pass board (%d unconnected) over the last pass' % best[0][0])
        pipe.current = best[1]
    # finish legs for nets that failed twice (or are still failing)
    gate = pipe.tool_gate()
    pour = set(gate.get('pour_nets') or [])
    still = [n for n in (gate.get('split_nets') or []) if n not in pour]
    for n in still[:int(cfg.get('finish_signal_cap', 8))]:
        try: pipe.tool_finish_leg(n)
        except Exception as e: log('finish_leg %s failed: %s' % (n, e))
    # v1.4 phase (c) Stage B-0: signal nets still split after local
    # finishing get the large-window hard-A* attempt (far-apart
    # components class). Signal only -- pour fragments belong to
    # stitch/heal below.
    gate = pipe.tool_gate()
    long_still = list(gate.get('split_signal_nets') or [])
    for n in long_still[:int(cfg.get('long_finish_cap', 6))]:
        try: pipe.tool_long_finish(n)
        except Exception as e: log('long_finish %s failed: %s' % (n, e))
    # RETIRED from AUTO (pivot Phase 1 item 5, #262): the joint ILP
    # repair stage no longer runs in the deterministic playbook.
    # After the P-D/P-C/tabu/fallback fixes it was re-measured on
    # the 12-call #262 census protocol (record:
    # agent-runs/phase1-item5/RESULTS-ITEM5.md): pricing deaths
    # 16 -> 0 and silent leg deaths 13 -> 0, but extra closures
    # 0 -- the same 3 of 61 net instances routed. The plan's kill
    # criterion fired. ilp_repair remains available as an
    # LLM-invoked tool (tool schema + _dispatch above;
    # Pipeline.tool_ilp_repair and worker cmd_ilp_repair unchanged);
    # the ilp_repair_cap config key is now inert for AUTO.
    # Pour-net splits left by the passes (a fragmented power plane when
    # the plane layer is routable) get finish_leg attempts too: stitch
    # only heals floating pads, it cannot rejoin plane fragments.
    gate = pipe.tool_gate()
    pour = set(gate.get('pour_nets') or [])
    pour_still = list(gate.get('split_pour_nets') or [n for n in (gate.get('split_nets') or []) if n in pour])
    for n in pour_still[:int(cfg.get('finish_pour_cap', 4))]:
        try: pipe.tool_finish_leg(n)
        except Exception as e: log('finish_leg (pour) %s failed: %s' % (n, e))
    gate = pipe.tool_gate()
    # Stitch whenever pour copper is still split or short, even if signal
    # nets also remain: v1 skipped it unless EVERY split net was a pour
    # net, which left fixable pour islands on the table in backend runs.
    if (gate.get('pour_items') or 0) > 0 or (gate.get('split_pour_nets') or []):
        try: pipe.tool_stitch()
        except Exception as e: log('stitch failed: %s' % e)
        gate = pipe.tool_gate()
    # Heal pour fragments that carry vias/stubs: stitch only sees
    # floating clusters and finish_leg plans pad-to-pad, so a plane
    # fragment with its own vias is invisible to both (the 3V3 case).
    if (gate.get('split_pour_nets') or []):
        try: pipe.tool_heal()
        except Exception as e: log('heal failed: %s' % e)
        gate = pipe.tool_gate()
    try: pipe.tool_prune()
    except Exception as e: log('prune failed: %s' % e)
    gate = pipe.tool_gate()
    # v1.8 (#2): one more stitch+heal pass AFTER prune. Measured on the
    # 22 dataset-v3 pour-only finals: a fresh pour pass on the finished
    # board closes boards the mid-sequence pass cannot -- prune removes
    # dead copper that blocked bridges, and the finish stages change
    # the board after the first heal ran. Across the 22 boards the
    # upgraded heal alone took unconnected items 83 -> 58 (three full
    # closures even with the stock heal). Both tools are internally
    # gate-verified, like every other stage here.
    if (gate.get('pour_items') or 0) > 0 or (gate.get('split_pour_nets') or []):
        log('post-prune pour pass (key before: %s)' % (_final_key(gate),))
        try: pipe.tool_stitch()
        except Exception as e: log('post-prune stitch failed: %s' % e)
        try: pipe.tool_heal()
        except Exception as e: log('post-prune heal failed: %s' % e)
        gate = pipe.tool_gate()
        log('post-prune pour pass done (key after: %s)' % (_final_key(gate),))
    # v1.9 (Phase 1.5): windowed engine re-route on the surviving split
    # signal nets -- the engine re-routes inside a locked-copper window
    # around each stuck connection. Off by default (cap 0); every
    # attempt is gate-verified inside the tool.
    rwcap = int(cfg.get('reroute_window_cap', 0) or 0)
    if rwcap > 0:
        sig = list(gate.get('split_signal_nets') or [])[:rwcap]
        if sig:
            log('reroute_window stage: %s' % (sig,))
            for net in sig:
                try: pipe.tool_reroute_window(net, margin=float(cfg.get('reroute_margin', 6.0)))
                except Exception as e: log('reroute_window %s failed: %s' % (net, e))
            gate = pipe.tool_gate()
    # v1.12 (#155, P2.1b): repair router-added copper faults on
    # already-connected nets -- after reroute_window, so it also
    # cleans up the trades that stage accepted. Gate-verified
    # inside the tool; a no-op when the base diff finds nothing.
    if cfg.get('fix_violations', True):
        try: pipe.tool_fix_violations()
        except Exception as e: log('fix_violations failed: %s' % e)
        gate = pipe.tool_gate()
    if getattr(pipe, 'deadline_hit', False):
        # #61: the deadline shaped this result -- the ledger says
        # so, and run_job labels the job non-deterministic.
        pipe._record('deadline', {'epoch': pipe._deadline_epoch(), 'hit': True})
        log('Deadline was hit -- this result is the best found so far and is labelled non-deterministic (#61)')
    final = pipe.finalize()
    gate = pipe.tool_gate(final)  # v1.8.2 (#18): the reported gate measures the delivered file
    log('AUTO done: %s' % json.dumps({k: gate.get(k) for k in ('unconnected_total', 'pour_items', 'split_nets', 'violations_total')}))
    return {'final_board': final, 'gate': gate, 'route': _route_info(pipe), 'deadline_hit': bool(getattr(pipe, 'deadline_hit', False)), 'nondeterministic': bool(getattr(pipe, 'nondeterministic', False)) or bool(getattr(pipe, 'deadline_hit', False)), 'engine_flags_ignored': list(getattr(pipe, '_engine_flags_ignored', []) or [])}  # Step 2 hold round: ticked opt-in flags the configured engine does not support, omitted from its command line (see Pipeline._note_engine_flags_ignored)
