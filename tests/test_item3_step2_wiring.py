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

"""Phase 1 item 3, Step 2 (wiring): the engine's exit_reason lands
in the run record and the ledger for every engine pass, variant
and race leg, and the two opt-in engine flags --finish-rip-walls
and --pair-negotiate are config settings (plugin + backend) that
reach the engine command line only when switched on.

exit_reason: the phase-4-end engine emits it in route.json
('complete', 'open_connections', 'unconnected_after_refill', ...);
the phase-2-end engine does not emit it at all. A leg whose route
JSON carries it records the value; a leg whose JSON lacks it
records the key with value None (absent) -- never an invented
value. The run record is orchestrator._route_info (the backend
writes it into the job status verbatim); the ledger records are
the 'route' entries (pass + winning variant), the per-leg
'portfolio' results and the 'reroute_window' records.

Flags: route_flags is the shared tail of every engine route line
(pass, variant, reroute), so the settings ride all three. Off (the
shipped default everywhere) the flags are absent from the line --
byte-identical command lines, which is what keeps the both-off
AUTO pair byte-identical.

Fail-before shape: on main, route_flags ignores the two config
keys (the flags never appear), last_route / the variant record /
_route_info carry no exit_reason key at all, build_cfg drops the
keys and neither config DEFAULTS nor the backend default_config
knows them -- every assertion below that names the new behaviour
fails there. The both-off command-line assertions pass on both
trees (characterisation: off must stay off).

pcbnew-free: the pass case drives the real tool_route through a
patched subprocess.run (the test_timeout_labels_317 pattern); the
variant / leg cases drive the real _route_variant / _run_leg /
tool_portfolio against a fake engine script (the
test_portfolio_route_record pattern). Race legs run _run_leg in
the child (race_leg.py) and serialise its outcome to
leg-result.json, so the _run_leg case asserts the record survives
the JSON round-trip the race path makes.

Hold round (owner review): the flags exist only on the
phase-4-end engine; the phase-2-end engine the shipped image
installs REJECTS them (exit 2, 'argument was not expected',
measured 2026-12-14) and both generations report 0.12.1, so
route_flags now gates each ticked flag on a capability probe of
the binary itself (engine_run.engine_flag_support: one
`route --help` per binary, cached by path + sha256). A ticked
flag the probe positively reports as unsupported is omitted,
logged once ('engine does not support --finish-rip-walls;
setting ignored') and recorded as engine_flags_ignored in the
ledger and the run record; an unprobeable engine keeps the
historical append. The gate cases below drive that end to end
through _run_auto_once with fake engines whose --help lacks /
has the flags. The three script-driven cases (variant x2, race
leg) now use the #233 pattern on Windows (the stub body in a
file named 'route', the engine path sys.executable, _stub_cwd)
-- a shebang script cannot exec there (WinError 193).

Run: python3 tests/test_item3_step2_wiring.py"""
import contextlib, importlib.machinery, importlib.util, json, os, stat, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'ai_router'))
os.environ.pop('AIR_DEADLINE_EPOCH', None)
import config as cfg_mod
import engine_run as er
import orchestrator as orc
import pipeline as pl

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))

# ------------------------------------------------------------ flags

def test_flags_absent_by_default():
    for cfg in ({}, {'deterministic': True}, {'route_open_only': True}):
        flags = er.route_flags(cfg, 40000000)
        assert '--finish-rip-walls' not in flags, flags
        assert '--pair-negotiate' not in flags, flags
    flags = er.route_flags({}, 40000000, 1800, relax=True)
    assert '--finish-rip-walls' not in flags and '--pair-negotiate' not in flags, flags


def test_finish_rip_walls_flag_follows_setting():
    flags = er.route_flags({'finish_rip_walls': True}, 40000000)
    assert '--finish-rip-walls' in flags, flags
    assert '--pair-negotiate' not in flags, flags
    flags = er.route_flags({'finish_rip_walls': False}, 40000000)
    assert '--finish-rip-walls' not in flags, flags


def test_pair_negotiate_flag_follows_setting():
    flags = er.route_flags({'pair_negotiate': True}, 40000000)
    assert '--pair-negotiate' in flags, flags
    assert '--finish-rip-walls' not in flags, flags
    flags = er.route_flags({'pair_negotiate': False}, 40000000)
    assert '--pair-negotiate' not in flags, flags


def test_both_flags_together_and_on_variant_line():
    cfg = {'finish_rip_walls': True, 'pair_negotiate': True}
    flags = er.route_flags(cfg, 40000000)
    assert '--finish-rip-walls' in flags and '--pair-negotiate' in flags, flags
    flags = er.route_flags(cfg, 40000000, 1800, relax=True)  # the variant call shape
    assert '--finish-rip-walls' in flags and '--pair-negotiate' in flags, flags


def test_defaults_are_off():
    assert cfg_mod.DEFAULTS['finish_rip_walls'] is False
    assert cfg_mod.DEFAULTS['pair_negotiate'] is False


# ------------------------------------------------- exit_reason: pass

class _patched_run:
    def __init__(self, fn):
        self.fn = fn
    def __enter__(self):
        self.orig = pl.subprocess.run
        pl.subprocess.run = self.fn
        return self.fn
    def __exit__(self, *exc):
        pl.subprocess.run = self.orig
        return False


def _engine_shell():
    pipe = object.__new__(pl.Pipeline)
    pipe.cfg = {'tracemaker_path': '/bin/true'}
    wd = tempfile.mkdtemp(prefix='air-step2-')
    pipe.board_path = os.path.join(wd, 'input.kicad_pcb')
    with open(pipe.board_path, 'w') as f:
        f.write('input')
    pipe.base = os.path.join(wd, 'base.kicad_pcb')
    pipe.workdir = wd
    pipe.current = pipe.board_path
    pipe.pass_no = 0
    pipe._oseq = 0; pipe._wseq = 0; pipe._gseq = 0
    pipe.ledger = []
    pipe.last_gate = None
    pipe.last_route = None
    pipe.deadline_hit = False
    pipe.nondeterministic = False
    pipe.log = lambda m: None
    pipe._copper_layers = []
    pipe._banned_for = lambda b: []
    pipe._layer_cost_spec = lambda b: None
    pipe._worker = lambda *a, **k: {}
    return pipe


def _pass_with_route_json(rj):
    pipe = _engine_shell()
    def fake_run(cmdline, stdout=None, stderr=None, timeout=None, **kw):
        with open(os.path.join(pipe.workdir, 'pass1.kicad_pcb'), 'w') as f:
            f.write('board')
        with open(os.path.join(pipe.workdir, 'route1.json'), 'w') as f:
            json.dump(rj, f)
        return subprocess.CompletedProcess(cmdline, rj.get('exit_code', 0))
    with _patched_run(fake_run):
        pipe.tool_route()
    return pipe


def test_pass_exit_reason_recorded():
    pipe = _pass_with_route_json({'routed': 4, 'connections': 5, 'exit_code': 3,
                                  'exit_reason': 'open_connections'})
    lr = pipe.last_route
    assert lr['exit_reason'] == 'open_connections', lr
    assert orc._route_info(pipe)['exit_reason'] == 'open_connections'
    recs = [e for e in pipe.ledger if e['step'] == 'route']
    assert recs and recs[-1]['data'].get('exit_reason') == 'open_connections', pipe.ledger


def test_pass_exit_reason_absent_records_none():
    # The phase-2-end engine emits no exit_reason key at all: the
    # record must carry the key as None (absent), never a guess.
    pipe = _pass_with_route_json({'routed': 5, 'connections': 5, 'exit_code': 0})
    lr = pipe.last_route
    assert 'exit_reason' in lr and lr['exit_reason'] is None, lr
    assert orc._route_info(pipe)['exit_reason'] is None
    recs = [e for e in pipe.ledger if e['step'] == 'route']
    assert recs and 'exit_reason' in recs[-1]['data'] and recs[-1]['data']['exit_reason'] is None, pipe.ledger


# --------------------------------------- exit_reason: variant + legs

ALIASES = {'f.cu': 'F.Cu', 'b.cu': 'B.Cu', 'in1.cu': 'In1.Cu', 'gnd': 'In1.Cu',
           'in2.cu': 'In2.Cu', '3v3': 'In2.Cu'}
LAYERS = ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu']
GATE = {'unconnected_total': 0, 'copper_violations': 0,
        'banned_layer_tracks': 0, 'split_nets': [], 'classes': {}}

FAKE_TM = '''#!/usr/bin/env python3
import json, sys
a = sys.argv[1:]
out = a[a.index('-o') + 1]
open(out, 'w').write('board')
if '--json' in a:
    json.dump(%s, open(a[a.index('--json') + 1], 'w'))
sys.exit(3)
'''


@contextlib.contextmanager
def _stub_cwd(d):
    # #233: on Windows the fake engine is found by the
    # interpreter as ./route -- run the exec'ing tests with
    # the stub's temp dir as cwd (saved and restored). A
    # no-op everywhere else.
    if os.name != 'nt':
        yield
        return
    old = os.getcwd()
    os.chdir(d)
    try:
        yield
    finally:
        os.chdir(old)


def _pipe(route_json):
    d = tempfile.mkdtemp(prefix='air-step2-')
    if os.name == 'nt':
        # #233 (test_relax_round_budget): Windows cannot exec a
        # shebang script (WinError 193). The interpreter opens
        # the script named by its first argument relative to the
        # cwd, so the stub body lives in a file named 'route' in
        # this temp dir, the engine path is sys.executable
        # itself, and the exec'ing tests run under _stub_cwd.
        # The shebang line is a comment to the interpreter; the
        # body is byte-identical to the POSIX stub.
        open(os.path.join(d, 'route'), 'w').write(FAKE_TM % repr(route_json))
        tm = sys.executable
    else:
        tm = os.path.join(d, 'faketm')
        open(tm, 'w').write(FAKE_TM % repr(route_json)); os.chmod(tm, stat.S_IRWXU)
    pipe = object.__new__(pl.Pipeline)
    pipe.workdir = d; pipe.pass_no = 0; pipe._oseq = 0; pipe.ledger = []
    pipe.board_path = os.path.join(d, 'input.kicad_pcb')
    pipe.base = os.path.join(d, 'base.kicad_pcb'); pipe.current = pipe.base
    open(pipe.base, 'w').write('board')
    pipe.cfg = {'tracemaker_path': tm}
    pipe.last_gate = None; pipe.last_route = None
    pipe.logs = []; pipe.log = lambda m: pipe.logs.append(m)
    pipe._copper_layers = list(LAYERS)
    def fake_worker(cmd, *args, **kw):
        if cmd == 'summary':
            return {'copper_layers': list(LAYERS), 'layer_aliases': dict(ALIASES)}
        if '--out' in args:
            open(args[args.index('--out') + 1], 'w').write('board')
        return {'status': 'ok', 'seconds': 0.1}
    pipe._worker = fake_worker
    pipe.tool_gate = lambda board: dict(GATE)
    return pipe


def test_variant_win_exit_reason_recorded():
    pipe = _pipe({'exit_code': 3, 'stopped_by': 'work', 'route_open_only': False,
                  'open_at_start': 2, 'seconds': 1.5,
                  'exit_reason': 'unconnected_after_refill'})
    with _stub_cwd(pipe.workdir):
        g = pipe.tool_portfolio(['tm_relax'])
    assert g is not None
    lr = pipe.last_route
    assert lr['exit_reason'] == 'unconnected_after_refill', lr
    assert orc._route_info(pipe)['exit_reason'] == 'unconnected_after_refill'
    recs = [e for e in pipe.ledger if e['step'] == 'route']
    assert recs and recs[-1]['data'].get('exit_reason') == 'unconnected_after_refill', pipe.ledger
    precs = [e for e in pipe.ledger if e['step'] == 'portfolio']
    assert precs and precs[-1]['data']['results'][0].get('exit_reason') == 'unconnected_after_refill', pipe.ledger


def test_variant_win_exit_reason_absent_records_none():
    pipe = _pipe({'exit_code': 3, 'stopped_by': 'work', 'route_open_only': False,
                  'open_at_start': 2, 'seconds': 1.5})
    with _stub_cwd(pipe.workdir):
        g = pipe.tool_portfolio(['tm_relax'])
    assert g is not None
    lr = pipe.last_route
    assert 'exit_reason' in lr and lr['exit_reason'] is None, lr
    precs = [e for e in pipe.ledger if e['step'] == 'portfolio']
    assert precs and 'exit_reason' in precs[-1]['data']['results'][0], pipe.ledger
    assert precs[-1]['data']['results'][0]['exit_reason'] is None, pipe.ledger


def test_race_leg_outcome_carries_exit_reason_through_json():
    # race_leg.py's child runs this same _run_leg and writes the
    # outcome to leg-result.json; the record must survive that
    # serialisation, which is the whole race-leg data path.
    pipe = _pipe({'exit_code': 3, 'stopped_by': 'work', 'route_open_only': False,
                  'open_at_start': 2, 'seconds': 1.5, 'exit_reason': 'complete'})
    with _stub_cwd(pipe.workdir):
        oc = pipe._run_leg('tm_relax')
    assert oc['status'] == 'finished', oc
    assert oc['route']['exit_reason'] == 'complete', oc
    oc2 = json.loads(json.dumps(oc, default=str))
    assert oc2['route']['exit_reason'] == 'complete', oc2


# ------------------------------------------------------- backend cfg

def _load_docker_mod(name, filename):
    ld = importlib.machinery.SourceFileLoader(name, os.path.join(ROOT, 'docker', filename))
    sp = importlib.util.spec_from_loader(name, ld)
    mod = importlib.util.module_from_spec(sp); ld.exec_module(mod)
    return mod


def test_backend_default_config_flags_off():
    srv = _load_docker_mod('air_server_step2', 'server.py')
    rt = srv.default_config()['routing']
    assert rt['finish_rip_walls'] is False, rt
    assert rt['pair_negotiate'] is False, rt


def test_build_cfg_forwards_flags():
    rj = _load_docker_mod('air_run_job_step2', 'run_job.py')
    cfg = rj.build_cfg({'finish_rip_walls': True, 'pair_negotiate': True}, {}, '/tm')
    assert cfg['finish_rip_walls'] is True and cfg['pair_negotiate'] is True, cfg
    cfg = rj.build_cfg({}, {}, '/tm')
    assert cfg['finish_rip_walls'] is False and cfg['pair_negotiate'] is False, cfg


# ------------------------------------------- hold round: the flag gate

def _gate_engine(help_text):
    # A fake engine whose `route --help` output is help_text and
    # which records every argv it is exec'd with (one JSON list
    # per line of the rec file). Delivered via the #233 pattern,
    # like _pipe's stub. The probe caches are cleared at build:
    # on Windows every stub IS sys.executable, so the (path,
    # sha256) cache key would collide across stubs -- a test
    # artefact of the pattern, not of the probe (production
    # engines are distinct binary files, distinctly hashed).
    for _cache in ('_flag_probe_cache', '_flag_sha_memo'):
        _c = getattr(er, _cache, None)
        if _c is not None: _c.clear()
    d = tempfile.mkdtemp(prefix='air-step2-gate-')
    rec = os.path.join(d, 'argv.jsonl')
    rj = {'exit_code': 3, 'routed': 1, 'connections': 1,
          'exit_reason': 'open_connections'}
    body = ('#!/usr/bin/env python3\n'
            'import json, sys\n'
            'a = sys.argv[1:]\n'
            'with open(@REC@, "a") as f: f.write(json.dumps(a) + chr(10))\n'
            'if "--help" in a:\n'
            '    sys.stdout.write(@HELP@)\n'
            '    sys.exit(0)\n'
            'out = a[a.index("-o") + 1]\n'
            'open(out, "w").write("board")\n'
            'if "--json" in a:\n'
            '    json.dump(@RJ@, open(a[a.index("--json") + 1], "w"))\n'
            'sys.exit(3)\n')
    body = body.replace('@REC@', repr(rec)).replace('@HELP@', repr(help_text)).replace('@RJ@', repr(rj))
    if os.name == 'nt':
        open(os.path.join(d, 'route'), 'w').write(body)
        tm = sys.executable
    else:
        tm = os.path.join(d, 'faketm')
        open(tm, 'w').write(body); os.chmod(tm, stat.S_IRWXU)
    return tm, rec, d


def _recorded(rec):
    if not os.path.exists(rec):
        return []
    with open(rec) as f:
        return [json.loads(l) for l in f if l.strip()]


def test_route_flags_gate_on_probe():
    # (#361): the two stubs are built one half at a time, NOT both
    # up front. On Windows every stub is sys.executable, so both
    # share one probe-cache key; building tm_yes up front meant
    # the no-flags probe filled the cache and the has-flags half
    # read the stale answer. _gate_engine clears the caches at
    # build time, so building the second stub after the first
    # half has run separates the halves on every platform.
    tm_no, _r1, d_no = _gate_engine('usage: tracemaker route [options]\n')
    with _stub_cwd(d_no):
        ig = []
        flags = er.route_flags({'tracemaker_path': tm_no, 'finish_rip_walls': True, 'pair_negotiate': True}, 40000000, ignored_out=ig)
        assert '--finish-rip-walls' not in flags and '--pair-negotiate' not in flags, flags
        assert ig == ['--finish-rip-walls', '--pair-negotiate'], ig
        assert er.engine_flag_support(tm_no) == frozenset()
    tm_yes, _r2, d_yes = _gate_engine('usage: tracemaker route [options]\n  --finish-rip-walls  rip walls\n  --pair-negotiate  pair negotiation\n')
    with _stub_cwd(d_yes):
        ig = []
        flags = er.route_flags({'tracemaker_path': tm_yes, 'finish_rip_walls': True, 'pair_negotiate': True}, 40000000, ignored_out=ig)
        assert '--finish-rip-walls' in flags and '--pair-negotiate' in flags, flags
        assert ig == [], ig
        assert er.engine_flag_support(tm_yes) == frozenset({'--finish-rip-walls', '--pair-negotiate'})


def test_probe_cache_one_help_call_per_binary():
    tm, rec, d = _gate_engine('usage: tracemaker route [options]\n')
    cfg = {'tracemaker_path': tm, 'finish_rip_walls': True, 'pair_negotiate': True}
    with _stub_cwd(d):
        for _ in range(3):
            ig = []
            flags = er.route_flags(cfg, 40000000, ignored_out=ig)
            assert '--finish-rip-walls' not in flags and '--pair-negotiate' not in flags, flags
            assert ig == ['--finish-rip-walls', '--pair-negotiate'], ig
        assert er.engine_flag_support(tm) == frozenset()
    helps = [a for a in _recorded(rec) if '--help' in a]
    assert len(helps) == 1, helps


AUTO_GATE = {'unconnected_total': 0, 'copper_violations': 0, 'violations_total': 0,
             'banned_layer_tracks': 0, 'split_nets': [], 'split_signal_nets': [],
             'split_pour_nets': [], 'pour_nets': [], 'pour_items': 0, 'classes': {}}


def _auto_shell(tm):
    # The _engine_shell pass rig, extended with the AUTO stage
    # stubs so _run_auto_once can drive the REAL tool_route (and
    # its real route_flags probe) end to end.
    pipe = _engine_shell()
    pipe.cfg = {'tracemaker_path': tm, 'work': 40000000,
                'engine_portfolio': '', 'max_passes': 1,
                'first_nets_policy': 'none', 'fix_violations': False,
                'finish_rip_walls': True, 'pair_negotiate': True}
    pipe.tool_gate = lambda board=None: dict(AUTO_GATE)
    pipe.tool_board_summary = lambda: {'nets': [], 'pour_nets': []}
    pipe.tool_scorecard = lambda: {}
    pipe.tool_prune = lambda: None
    pipe.finalize = lambda: pipe.current
    pipe.logs = []
    pipe.log = lambda m: pipe.logs.append(m)
    return pipe


def test_gate_unsupported_engine_end_to_end():
    # The shipped image's situation: both flags ticked, the
    # engine (phase-2-end shape) has neither. The run must still
    # deliver, with the flags off its command line and the
    # omission logged + recorded, never a failed leg.
    tm, rec, d = _gate_engine('usage: tracemaker route [options]\n')
    pipe = _auto_shell(tm)
    with _stub_cwd(d):
        res = orc._run_auto_once(pipe.cfg, pipe, lambda m: None)
    assert res['engine_flags_ignored'] == ['--finish-rip-walls', '--pair-negotiate'], res
    assert pipe._engine_flags_ignored == ['--finish-rip-walls', '--pair-negotiate']
    recs = [e for e in pipe.ledger if e['step'] == 'engine_flags_ignored']
    assert recs and recs[-1]['data']['engine_flags_ignored'] == ['--finish-rip-walls', '--pair-negotiate'], pipe.ledger
    assert 'engine does not support --finish-rip-walls; setting ignored' in pipe.logs, pipe.logs
    assert 'engine does not support --pair-negotiate; setting ignored' in pipe.logs, pipe.logs
    routes = [a for a in _recorded(rec) if '--help' not in a]
    assert routes, 'the engine never routed'
    for a in routes:
        assert '--work' in a, a
        assert '--finish-rip-walls' not in a and '--pair-negotiate' not in a, a


def test_gate_supported_engine_end_to_end():
    tm, rec, d = _gate_engine('usage: tracemaker route [options]\n  --finish-rip-walls  rip walls\n  --pair-negotiate  pair negotiation\n')
    pipe = _auto_shell(tm)
    with _stub_cwd(d):
        res = orc._run_auto_once(pipe.cfg, pipe, lambda m: None)
    assert res['engine_flags_ignored'] == [], res
    assert not [e for e in pipe.ledger if e['step'] == 'engine_flags_ignored'], pipe.ledger
    assert not [m for m in pipe.logs if 'setting ignored' in m], pipe.logs
    routes = [a for a in _recorded(rec) if '--help' not in a]
    assert routes and all('--finish-rip-walls' in a and '--pair-negotiate' in a for a in routes), routes




if __name__ == '__main__':
    test_flags_absent_by_default()
    test_finish_rip_walls_flag_follows_setting()
    test_pair_negotiate_flag_follows_setting()
    test_both_flags_together_and_on_variant_line()
    test_defaults_are_off()
    test_pass_exit_reason_recorded()
    test_pass_exit_reason_absent_records_none()
    test_variant_win_exit_reason_recorded()
    test_variant_win_exit_reason_absent_records_none()
    test_race_leg_outcome_carries_exit_reason_through_json()
    test_backend_default_config_flags_off()
    test_build_cfg_forwards_flags()
    test_route_flags_gate_on_probe()
    test_probe_cache_one_help_call_per_binary()
    test_gate_unsupported_engine_end_to_end()
    test_gate_supported_engine_end_to_end()
    print('item3 step2 wiring OK')
