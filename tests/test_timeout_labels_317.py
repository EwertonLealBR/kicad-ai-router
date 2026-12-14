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
"""refs #317: every wall-clock timeout (and the confirmed OOM
kill) that decides an outcome labels the run non-deterministic
through ONE helper, Pipeline._mark_nondeterministic(source):
the flag is set, the source is appended to
Pipeline._nondet_sources and a 'nondeterministic' entry is
recorded in the ledger. deadline_hit is never set by any of
these paths -- it stays reserved for the run's own shared
deadline (#302).

Parametrised injection: one case per source. Each driver
builds a shell Pipeline (object.__new__, the
test_probe_timeout_rank_label pattern), injects its source's
timeout / kill condition at the seam production uses, and the
shared assertions check the flag, the recorded source (list +
ledger entry) and deadline_hit staying False.

Fail-before shape, per case:
- worker_timeout / engine_pass_timeout /
  engine_variant_timeout / engine_reroute_timeout /
  gate_drc_timeout / race_watchdog / engine_time_limited /
  engine_oom: on main the condition decided the outcome with
  NO label at all -- the flag assertion fails there.
- fix_census / finish_attempt: the flag already existed on
  main (#307 / #269, gated on cfg deterministic); what is new
  is the helper routing and the recorded source -- the source
  assertions fail on main, the flag assertion passes. These
  two are characterisation for the flag, new for the record.
- engine_oom is confirmation-gated (#311 discipline): a -9
  death oom_probe does NOT confirm must not label -- pinned by
  test_engine_oom_unconfirmed_does_not_label (passes on both
  trees; it guards the gate, not the label).

pcbnew-free: pipeline imports without it and every driver
stubs the subprocess / worker seams. The race_watchdog case
drives the real _race_heat against a fake leg runner (the
test_watchdog_kill_no_oom pattern) and is POSIX-only.

Run: python3 tests/test_timeout_labels_317.py"""
import json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'ai_router'))
os.environ.pop('AIR_DEADLINE_EPOCH', None)  # a stray deadline would poison deadline_hit assertions
import pipeline as pl


class _SkipCase(Exception):
    pass


def _shell(cfg=None):
    pipe = object.__new__(pl.Pipeline)
    pipe.cfg = dict(cfg or {})
    wd = tempfile.mkdtemp(prefix='air317-')
    pipe.board_path = os.path.join(wd, 'input.kicad_pcb')
    with open(pipe.board_path, 'w') as f:
        f.write('input')
    pipe.base = os.path.join(wd, 'base.kicad_pcb')
    pipe.workdir = wd
    pipe.current = pipe.board_path
    pipe.pass_no = 0
    pipe._oseq = 0; pipe._wseq = 0; pipe._gseq = 0
    pipe.ledger = []
    pipe.last_gate = {'unconnected_total': 1, 'copper_violations': 0,
                      'banned_layer_tracks': 0, 'split_nets': [], 'classes': {}}
    pipe.last_route = None
    pipe.deadline_hit = False
    pipe.nondeterministic = False
    pipe.log = lambda m: None
    pipe._leg_ban_args = lambda: []
    pipe._leg_layer_args = lambda: []
    pipe._leg_skeleton_args = lambda: []
    return pipe


def _engine_shell():
    pipe = _shell({'tracemaker_path': '/bin/true'})
    pipe._copper_layers = []
    pipe._banned_for = lambda b: []
    pipe._layer_cost_spec = lambda b: None
    pipe._worker = lambda *a, **k: {}
    return pipe


def _boom_run(*a, **k):
    raise subprocess.TimeoutExpired(a[0] if a else 'cmd', k.get('timeout', 0))


class _patched_run:
    # pipeline calls the stdlib subprocess module's run; swap it
    # for the duration of a driver and always restore it.
    def __init__(self, fn):
        self.fn = fn
    def __enter__(self):
        self.orig = pl.subprocess.run
        pl.subprocess.run = self.fn
        return self.fn
    def __exit__(self, *exc):
        pl.subprocess.run = self.orig
        return False


def _case_worker_timeout():
    pipe = _shell()
    with _patched_run(_boom_run):
        try:
            pipe._worker('summary', '--board', pipe.board_path)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError('worker timeout did not propagate')
    return pipe


def _case_engine_pass_timeout():
    pipe = _engine_shell()
    with _patched_run(_boom_run):
        try:
            pipe.tool_route()
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError('pass timeout did not propagate')
    return pipe


def _case_engine_variant_timeout():
    pipe = _engine_shell()
    outp = os.path.join(pipe.workdir, 'variant.kicad_pcb')
    with _patched_run(_boom_run):
        try:
            pipe._route_variant('tm_relax', outp)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError('variant timeout did not propagate')
    return pipe


def _case_engine_reroute_timeout():
    pipe = _engine_shell()
    pipe._worker = lambda *a, **k: {'status': 'locked'}
    with _patched_run(_boom_run):
        r = pipe.tool_reroute_window('NET')
    assert r.get('status') == 'error', r  # the attempt still records as an error, as on main
    return pipe


def _case_engine_time_limited():
    pipe = _engine_shell()
    def fake_run(cmdline, stdout=None, stderr=None, timeout=None, **kw):
        with open(os.path.join(pipe.workdir, 'pass1.kicad_pcb'), 'w') as f:
            f.write('board')
        rj = {'routed': 5, 'connections': 5, 'exit_code': 0,
              'time_limited': True, 'stopped_by': 'time'}
        with open(os.path.join(pipe.workdir, 'route1.json'), 'w') as f:
            json.dump(rj, f)
        return subprocess.CompletedProcess(cmdline, 0)
    with _patched_run(fake_run):
        r = pipe.tool_route()
    assert r.get('stopped_by') == 'time', r
    return pipe


def _case_engine_time_limited_variant():
    pipe = _engine_shell()
    outp = os.path.join(pipe.workdir, 'variant.kicad_pcb')
    def fake_run(cmdline, stdout=None, stderr=None, timeout=None, **kw):
        with open(outp, 'w') as f:
            f.write('board')
        with open(outp + '.route.json', 'w') as f:
            json.dump({'exit_code': 0, 'time_limited': True,
                       'stopped_by': 'time', 'seconds': 1.0}, f)
        return subprocess.CompletedProcess(cmdline, 0)
    with _patched_run(fake_run):
        r = pipe._route_variant('tm_relax', outp)
    assert r.get('route', {}).get('time_limited') is True, r
    return pipe


def _case_gate_drc_timeout():
    pipe = _shell()
    with _patched_run(_boom_run):
        try:
            pipe._drc_measure(pipe.board_path)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError('gate DRC timeout did not propagate')
    return pipe


FAKE_LEG = '''import json, os, subprocess, sys, time
job = json.load(open(sys.argv[1]))
wd = job['workdir']
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])
with open(os.path.join(wd, 'grandchild.pid'), 'w') as f: f.write(str(child.pid))
time.sleep(300)
'''


def _case_race_watchdog():
    if os.name == 'nt':
        raise _SkipCase('the process-group watchdog kill is POSIX; the Windows _kill_leg drives taskkill instead')
    pipe = _shell()
    pipe._base_starved = []; pipe._base_banned = []
    pipe._base_sha = None; pipe._copper_layers = []
    pipe._leg_watchdog_s = lambda: 2
    runner = os.path.join(pipe.workdir, 'fake_leg.py')
    with open(runner, 'w') as f:
        f.write(FAKE_LEG)
    orig = pl.RACE_LEG
    pl.RACE_LEG = runner
    try:
        outcomes = pipe._race_heat(['tm_relax'], 0)
    finally:
        pl.RACE_LEG = orig
    assert outcomes[0]['status'] == 'failed', outcomes
    assert 'leg watchdog' in (outcomes[0].get('error') or ''), outcomes
    return pipe


def _case_fix_census():
    pipe = _shell({'deterministic': True})
    fault = {'type': 'track_dangling', 'x': 1.0, 'y': 2.0, 'nets': ['A']}
    pipe._drc_fault_items = lambda b: [fault] if b == pipe.current else []
    pipe._worker = lambda *a, **k: {'status': 'partial', 'fixed': [], 'failed': [],
                                     'timeout_hit': True,
                                     'timeout_children': ['fix_census']}
    r = pipe.tool_fix_violations()
    assert r.get('timeout_hit') is True, r
    return pipe


def _case_finish_attempt():
    pipe = _shell({'deterministic': True})
    pipe._worker = lambda *a, **k: {'status': 'failed', 'timeout_hit': True,
                                     'timeout_children': ['finish_attempt']}
    r = pipe.tool_finish_leg('NET')
    assert r.get('timeout_hit') is True, r
    return pipe


def _oom_shell(confirmed):
    pipe = _engine_shell()
    def dead_run(cmdline, stdout=None, stderr=None, timeout=None, **kw):
        return subprocess.CompletedProcess(cmdline, -9)
    orig_conf = pl.oom_probe.oom_confirmed
    pl.oom_probe.oom_confirmed = lambda baseline: confirmed
    try:
        with _patched_run(dead_run):
            try:
                pipe.tool_route()
            except pl.PipelineError:
                pass
            else:
                raise AssertionError('OOM-killed pass did not raise')
    finally:
        pl.oom_probe.oom_confirmed = orig_conf
    return pipe


def _case_engine_oom():
    return _oom_shell(True)


def test_engine_oom_unconfirmed_does_not_label():
    # The #311 gate: a SIGKILL death the cgroup counter does not
    # confirm is named 'likely out of memory' in the error text
    # and must NOT carry the nondeterministic OOM label -- our
    # own kills (timeouts, the watchdog) die by the same signal.
    pipe = _oom_shell(False)
    assert pipe.nondeterministic is False, pipe._nondet_sources
    assert pipe.deadline_hit is False


CASES = [
    ('worker_timeout', 'worker_timeout', _case_worker_timeout),
    ('engine_pass_timeout', 'engine_pass_timeout', _case_engine_pass_timeout),
    ('engine_variant_timeout', 'engine_variant_timeout', _case_engine_variant_timeout),
    ('engine_reroute_timeout', 'engine_reroute_timeout', _case_engine_reroute_timeout),
    ('engine_time_limited', 'engine_time_limited', _case_engine_time_limited),
    ('engine_time_limited_variant', 'engine_time_limited', _case_engine_time_limited_variant),
    ('gate_drc_timeout', 'gate_drc_timeout', _case_gate_drc_timeout),
    ('race_watchdog', 'race_watchdog', _case_race_watchdog),
    ('fix_census', 'fix_census', _case_fix_census),
    ('finish_attempt', 'finish_attempt', _case_finish_attempt),
    ('engine_oom', 'engine_oom', _case_engine_oom),
]


def _assert_labelled(pipe, source):
    assert pipe.nondeterministic is True, 'run not labelled for %s' % source
    assert pipe.deadline_hit is False, 'deadline_hit set by %s (#302: reserved for the run deadline)' % source
    sources = getattr(pipe, '_nondet_sources', None) or []
    assert source in sources, 'source %r not in _nondet_sources %r' % (source, sources)
    recs = [e for e in pipe.ledger if e.get('step') == 'nondeterministic']
    assert any((e.get('data') or {}).get('source') == source for e in recs), \
        'no ledger nondeterministic entry for %r (have %r)' % (source, recs)


try:
    import pytest
    @pytest.mark.parametrize('case_id,source,driver', CASES,
                             ids=[c[0] for c in CASES])
    def test_timeout_source_labels_run(case_id, source, driver):
        try:
            pipe = driver()
        except _SkipCase as s:
            pytest.skip(str(s))
        _assert_labelled(pipe, source)
except ImportError:
    pass


if __name__ == '__main__':
    fails = 0
    for case_id, source, driver in CASES:
        try:
            _assert_labelled(driver(), source)
            print('PASS %s' % case_id)
        except _SkipCase as s:
            print('SKIP %s: %s' % (case_id, s))
        except Exception as e:
            fails += 1
            print('FAIL %s: %s' % (case_id, e))
    try:
        test_engine_oom_unconfirmed_does_not_label()
        print('PASS engine_oom_unconfirmed')
    except Exception as e:
        fails += 1
        print('FAIL engine_oom_unconfirmed: %s' % e)
    print('timeout labels 317: %s' % ('OK' if not fails else '%d FAIL' % fails))
    sys.exit(1 if fails else 0)
