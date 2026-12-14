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
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Issue #316: the #165 per-fault census judges honestly.

Four defects, one test group each:

1) Sidecars. The census files were saved into a bare temp dir, so
   kicad-cli judged them without the project's .kicad_pro /
   .kicad_dru while the pipeline gate judges with them. Fixture:
   the #165 crossing board (A wall, B crossing it; B's own track
   is 0.5 mm wide) plus a project rule "B tracks are >= 0.5 mm".
   The bridge the worker draws for B runs at 0.20 mm, so under the
   project's rules the fix ADDS two track_width faults; under
   defaults it is clean. (B is fed as the fault's only candidate
   net, so the stage's verdict is the verdict on B's fix.) With the .kicad_dru beside the input the
   attempt must roll back; without it, it stands (the old census
   behaviour, kept as the control).

2) Connectivity per fault. Only DRC fault classes were guarded,
   so a fix whose drawn copper severed another net's pour neck
   stood per fault and sank the whole batch at the aggregate gate.
   Fixture: a GND zone pinched to a 1.2 mm neck, its two pads
   connected only through the neck. _fix_one_violation is stubbed
   with the one bridge shape the real planner's pad-cluster check
   cannot see: it removes net X's dangling stub (the fed fault)
   and draws a fat X track straight through the neck -- legal
   copper that carves the pour in two at refill. The census,
   snapshot and rollback all run for real; only the fix mechanics
   are stubbed. The attempt must roll back on the unconnected /
   pour growth read from the SAME census JSON, with the counts on
   the attempt. A benign second fault (net Y) still fixes, so the
   stage saves a board, and the rolled-back stub is still on it.

3) Stage budget. The stage could outrun the worker's 1800 s
   timeout (worst case ~192 censuses); a kill discarded everything,
   unlabelled. With a budget, the stage stops between faults, keeps
   what stands, records the rest 'not_attempted' and labels the
   result budget_exhausted / timeout child 'fix_budget'. Driven
   with a slow fake census (0.3 s per run) so the arithmetic is
   deterministic: per fault ~0.65 s, budget 1.1 s -> two faults
   attempted, the third not. budget=0 stops before the first.

4) Aggregate-revert honesty (review F14). When the pipeline's
   aggregate gate reverts the stage, fault_outcomes still said
   'fixed'. Driven through the real tool_fix_violations with a
   stubbed worker/gate (the test_fix_violations.py pattern): the
   reverted stage's outcomes must read 'reverted' (attempts keep
   their worker-side record), and the worker call must carry the
   --budget the stage budget comes from.

5) Shared stage-budget deadline (owner hold on PR #355,
   2026-12-14). main() wraps the stage in _with_yield, and the
   budget clock started inside cmd_fix_violations, so a first
   call that used most of its budget, fixed nothing and did NOT
   exhaust it was retried under a fresh full budget inside the
   same worker timeout. main() now computes one end time from
   --budget and passes it through: the retry measures against
   the same end time. Driven through the real main() with the
   census stubbed slow (0.35 s per run) and always regressing
   (1 fault before, 2 after), so every attempt rolls back:
   budget 3.4 s, four faults at ~0.72 s each -- the first call
   spends ~2.9 s, fixes nothing and does not exhaust the
   budget; the retry must stop on the shared end time and
   carry the budget label.

Cases 1 and 2 run in subprocesses: the worker's in-process caches
make repeated cmd_fix_violations calls in one process stateful
(the test_fix_violations_census_error.py lesson), and production
runs one worker command per process.
Run: python3 tests/test_fix_violations_census316.py  (needs pcbnew + kicad-cli)
Under pytest each case is a collected test and nothing executes at
import."""
import os, subprocess, sys

CASES = ('sidecar_dru', 'sidecar_plain', 'pour')

def _run_case_subprocess(case):
    p = subprocess.run([sys.executable, os.path.abspath(__file__), case],
                       capture_output=True, text=True, timeout=900)
    sys.stdout.write(p.stdout)
    if p.returncode != 0:
        print('FAIL case %s subprocess exited %d' % (case, p.returncode))
        sys.stdout.write(p.stderr[-2000:])
        return False
    return True

def _load_worker():
    import importlib.machinery, importlib.util
    ld = importlib.machinery.SourceFileLoader('w', os.path.join(os.path.dirname(__file__), '..', 'ai_router', 'worker.py'))
    sp = importlib.util.spec_from_loader('w', ld); w = importlib.util.module_from_spec(sp); sp.loader.exec_module(w)
    return w

def _case_main(case):
    import json, tempfile
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'ai_router'))
    try:
        import pcbnew
    except ImportError:
        import pytest
        pcbnew = pytest.importorskip('pcbnew')
    w = _load_worker()
    import pipeline

    def NM(v): return int(v * 1e6)
    _refseq = [0]
    def mk_pad(b, code, x, y):
        fp = pcbnew.FOOTPRINT(b)
        _refseq[0] += 1
        fp.SetReference('U%d' % _refseq[0])
        p = pcbnew.PAD(fp)
        p.SetPosition(pcbnew.VECTOR2I(NM(x), NM(y))); p.SetSize(pcbnew.VECTOR2I(NM(1.0), NM(1.0)))
        p.SetShape(pcbnew.PAD_SHAPE_RECT); p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        ls = pcbnew.LSET(); ls.AddLayer(pcbnew.F_Cu); p.SetLayerSet(ls)
        p.SetNumber('1'); p.SetNetCode(code); fp.Add(p); b.Add(fp)
        return p
    def mk_track(b, code, x1, y1, x2, y2, layer=pcbnew.F_Cu, width=0.25):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(pcbnew.VECTOR2I(NM(x1), NM(y1))); t.SetEnd(pcbnew.VECTOR2I(NM(x2), NM(y2)))
        t.SetWidth(NM(width)); t.SetLayer(layer); t.SetNetCode(code); b.Add(t)
        return t
    def drc_counts(path):
        jp = path + '.drc.json'
        p = subprocess.run(['kicad-cli', 'pcb', 'drc', '--refill-zones', '--format', 'json', '--output', jp, path],
                           capture_output=True, text=True, timeout=900)
        assert p.returncode == 0 and os.path.exists(jp), p.stderr
        doc = json.load(open(jp))
        faults = [v['type'] for v in (doc.get('violations') or []) if (v.get('type') or '') in pipeline.FAULT_CLASSES and (v.get('items') or [])]
        return faults, len(doc.get('unconnected_items') or [])

    fails = []
    def check(name, cond):
        print(('PASS ' if cond else 'FAIL ') + name)
        if not cond: fails.append(name)

    if case in ('sidecar_dru', 'sidecar_plain'):
        b = pcbnew.BOARD()
        na = pcbnew.NETINFO_ITEM(b, 'A'); b.Add(na); ac = na.GetNetCode()
        nb = pcbnew.NETINFO_ITEM(b, 'B'); b.Add(nb); bc = nb.GetNetCode()
        mk_pad(b, ac, 5, 20); mk_pad(b, ac, 75, 20); mk_track(b, ac, 5, 20, 75, 20)
        mk_pad(b, bc, 40, 6); mk_pad(b, bc, 40, 34); mk_track(b, bc, 40, 6, 40, 34, width=0.5)
        tmp = tempfile.mkdtemp(); p_in = os.path.join(tmp, 'in.kicad_pcb'); pcbnew.SaveBoard(p_in, b)
        fb, _u = drc_counts(p_in)
        check('sidecar fixture: exactly the crossing before', fb == ['tracks_crossing'])
        if case == 'sidecar_dru':
            with open(os.path.join(tmp, 'in.kicad_dru'), 'w') as fh:
                fh.write("(version 1)\n(rule \"wide B\"\n  (constraint track_width (min 0.5mm))\n  (condition \"A.NetName == 'B'\"))\n")
            fb2, _u2 = drc_counts(p_in)
            check('sidecar fixture: the project rule adds no fault of its own', fb2 == ['tracks_crossing'])
        faults = [{'type': 'tracks_crossing', 'x': 40, 'y': 20, 'nets': ['B']}]  # B is the fault's only candidate net, so the verdict on its fix is the stage's verdict
        p_out = os.path.join(tmp, 'out.kicad_pcb')
        r = w.cmd_fix_violations(p_in, p_out, faults)
        oc = r['fault_outcomes'][0]
        att = oc['attempts'][0]
        if case == 'sidecar_dru':
            check('dru: the attempt is recounted under the project rules (1 -> 2)',
                  att['faults_before'] == 1 and att['faults_after'] == 2)
            check('dru: the attempt rolls back', att['outcome'] == 'rolled_back' and oc['outcome'] == 'rolled_back')
            check('dru: nothing is reported fixed', r['fixed'] == [] and r['status'] == 'none')
            check('dru: no output board is saved', not os.path.exists(p_out))
        else:
            check('plain: the attempt stands under default rules (1 -> 0)',
                  att['faults_before'] == 1 and att['faults_after'] == 0 and att['outcome'] == 'fixed')
            check('plain: the fault is reported fixed', oc['outcome'] == 'fixed' and len(r['fixed']) == 1)
            fa, _u3 = drc_counts(p_out)
            check('plain: the delivered board has no faults left', fa == [])
        # the staging helper itself, both extensions
        try:
            srcd = tempfile.mkdtemp(); dstd = tempfile.mkdtemp()
            for ext in ('.kicad_pro', '.kicad_dru'):
                with open(os.path.join(srcd, 'src' + ext), 'w') as fh: fh.write('x' + ext)
            w._stage_census_sidecars(os.path.join(srcd, 'src.kicad_pcb'), os.path.join(dstd, 'census.kicad_pcb'))
            check('staging copies .kicad_pro and .kicad_dru beside the census file',
                  open(os.path.join(dstd, 'census.kicad_pro')).read() == 'x.kicad_pro'
                  and open(os.path.join(dstd, 'census.kicad_dru')).read() == 'x.kicad_dru')
        except AttributeError:
            check('staging copies .kicad_pro and .kicad_dru beside the census file', False)

    elif case == 'pour':
        b = pcbnew.BOARD()
        gnd = pcbnew.NETINFO_ITEM(b, 'GND'); b.Add(gnd); gc = gnd.GetNetCode()
        xn = pcbnew.NETINFO_ITEM(b, 'X'); b.Add(xn); xc = xn.GetNetCode()
        yn = pcbnew.NETINFO_ITEM(b, 'Y'); b.Add(yn); yc = yn.GetNetCode()
        z = pcbnew.ZONE(b); z.SetLayer(pcbnew.F_Cu); z.SetNetCode(gc); z.SetMinThickness(NM(0.25))
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL); z.SetLocalClearance(NM(0.3))
        o = z.Outline(); o.NewOutline(); ch = o.Outline(0)
        for (x, y) in [(0, 0), (60, 0), (60, 8.5), (30.6, 8.5), (30.6, 11.5), (60, 11.5), (60, 20), (0, 20), (0, 11.5), (29.4, 11.5), (29.4, 8.5), (0, 8.5)]:
            ch.Append(pcbnew.VECTOR2I(NM(x), NM(y)))
        ch.SetClosed(True); b.Add(z)
        mk_pad(b, gc, 10, 4); mk_pad(b, gc, 10, 16)
        mk_pad(b, xc, 30, 4); mk_pad(b, xc, 30, 17)
        mk_track(b, xc, 30, 4, 55, 4); mk_track(b, xc, 55, 4, 55, 17); mk_track(b, xc, 55, 17, 30, 17)
        mk_pad(b, xc, 55, 10); mk_track(b, xc, 55, 10, 58, 10)  # X stub
        mk_pad(b, yc, 20, 16); mk_pad(b, yc, 26, 16)
        mk_track(b, yc, 20, 16, 26, 16); mk_track(b, yc, 23, 16, 23, 19)  # Y stub
        tmp = tempfile.mkdtemp(); p_in = os.path.join(tmp, 'in.kicad_pcb'); pcbnew.SaveBoard(p_in, b)
        fb, ub = drc_counts(p_in)
        check('pour fixture: two dangling stubs, nothing unconnected', sorted(fb) == ['track_dangling', 'track_dangling'] and ub == 0)
        def fake_fix(bb, net, x, y, radius=3.0):
            if net == 'Y':
                for t in list(bb.GetTracks()):
                    if t.GetNetname() == 'Y' and abs(t.GetEnd().y / 1e6 - 19) < 0.01: bb.RemoveNative(t)
                return True
            if net == 'X':
                for t in list(bb.GetTracks()):
                    if t.GetNetname() == 'X' and abs(t.GetEnd().x / 1e6 - 58) < 0.01: bb.RemoveNative(t)
                mk_track(bb, xc, 30, 4, 30, 17, width=1.0)  # the neck-cutting bridge
                return True
            return False
        w._fix_one_violation = fake_fix
        faults = [{'type': 'track_dangling', 'x': 23, 'y': 19, 'nets': ['Y']},
                  {'type': 'track_dangling', 'x': 58, 'y': 10, 'nets': ['X']}]
        p_out = os.path.join(tmp, 'out.kicad_pcb')
        r = w.cmd_fix_violations(p_in, p_out, faults)
        oc = {o['net']: o for o in r['fault_outcomes']}
        check('pour: the benign fault still fixes', oc['Y']['outcome'] == 'fixed')
        xatt = oc['X']['attempts'][0]
        check('pour: the neck-cutting attempt is rolled back', xatt['outcome'] == 'rolled_back' and oc['X']['outcome'] == 'rolled_back')
        check('pour: the rollback is on connectivity from the same census',
              xatt['faults_before'] == 1 and xatt['faults_after'] == 0
              and xatt['unconnected_before'] == 0 and xatt['unconnected_after'] == 1
              and xatt['pour_before'] == 0 and xatt['pour_after'] == 1
              and 'unconnected grew' in (xatt.get('reason') or ''))
        check('pour: only the benign fix is reported', [f['net'] for f in r['fixed']] == ['Y'])
        fa, ua = drc_counts(p_out)
        check('pour: the delivered board keeps the rolled-back stub and no split',
              fa == ['track_dangling'] and ua == 0)

    if fails:
        print('FAILED:', fails); return 1
    print('case %s OK' % case)
    return 0

def _budget_checks():
    import tempfile, time
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'ai_router'))
    try:
        import pcbnew
    except ImportError:
        import pytest
        pcbnew = pytest.importorskip('pcbnew')
    w = _load_worker()
    fails = []
    def check(name, cond):
        print(('PASS ' if cond else 'FAIL ') + name)
        if not cond: fails.append(name)
    b = pcbnew.BOARD()
    nn = pcbnew.NETINFO_ITEM(b, 'N'); b.Add(nn)
    tmp = tempfile.mkdtemp(); p_in = os.path.join(tmp, 'in.kicad_pcb'); pcbnew.SaveBoard(p_in, b)
    p_out = os.path.join(tmp, 'out.kicad_pcb')
    faults = [{'type': 'track_dangling', 'x': float(i), 'y': 0.0, 'nets': ['N']} for i in range(3)]
    w._fix_one_violation = lambda bb, net, x, y, radius=3.0: True
    def slow_census(board_file, kicad_cli, timeout=900):
        time.sleep(0.3)
        if '-before' in os.path.basename(board_file):
            return {'faults': 2, 'unconnected': 0, 'pour_unconnected': 0}, None, False
        return {'faults': 1, 'unconnected': 0, 'pour_unconnected': 0}, None, False
    w._census_count = slow_census
    try:
        r = w.cmd_fix_violations(p_in, p_out, faults, budget=1.1)
        ocs = [o['outcome'] for o in r['fault_outcomes']]
        check('budget: two faults attempted and fixed, the third not attempted', ocs == ['fixed', 'fixed', 'not_attempted'])
        check('budget: the stage is labelled budget-exhausted on the #307 channel',
              r.get('budget_exhausted') is True and r.get('timeout_hit') is True and r.get('timeout_children') == ['fix_budget'])
        check('budget: standing fixes are kept (output saved)', len(r['fixed']) == 2 and os.path.exists(p_out))
        r0 = w.cmd_fix_violations(p_in, p_out, faults, budget=0)
        check('budget=0: nothing is attempted, everything is recorded not_attempted',
              [o['outcome'] for o in r0['fault_outcomes']] == ['not_attempted'] * 3 and r0['fixed'] == [] and r0.get('budget_exhausted') is True)
        rn = w.cmd_fix_violations(p_in, p_out, faults)
        check('no budget: all faults attempted, no budget label',
              [o['outcome'] for o in rn['fault_outcomes']] == ['fixed'] * 3 and 'budget_exhausted' not in rn)
    except TypeError as e:
        check('budget: cmd_fix_violations accepts a stage budget (%s)' % e, False)
    return fails

def _shared_deadline_checks():
    import json, tempfile, time
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'ai_router'))
    try:
        import pcbnew
    except ImportError:
        import pytest
        pcbnew = pytest.importorskip('pcbnew')
    w = _load_worker()
    fails = []
    def check(name, cond):
        print(('PASS ' if cond else 'FAIL ') + name)
        if not cond: fails.append(name)
    b = pcbnew.BOARD()
    nn = pcbnew.NETINFO_ITEM(b, 'N'); b.Add(nn)
    tmp = tempfile.mkdtemp(); p_in = os.path.join(tmp, 'in.kicad_pcb'); pcbnew.SaveBoard(p_in, b)
    p_out = os.path.join(tmp, 'out.kicad_pcb')
    faults = [{'type': 'track_dangling', 'x': float(i), 'y': 0.0, 'nets': ['N']} for i in range(4)]
    fp = os.path.join(tmp, 'faults.json')
    with open(fp, 'w') as fh: json.dump(faults, fh)
    rp = os.path.join(tmp, 'result.json')
    w._fix_one_violation = lambda bb, net, x, y, radius=3.0: True
    def slow_flat_census(board_file, kicad_cli, timeout=900):
        time.sleep(0.35)
        if '-before' in os.path.basename(board_file):
            return {'faults': 1, 'unconnected': 0, 'pour_unconnected': 0}, None, False
        return {'faults': 2, 'unconnected': 0, 'pour_unconnected': 0}, None, False
    w._census_count = slow_flat_census
    argv = sys.argv
    sys.argv = ['worker.py', 'fix_violations', '--board', p_in, '--out', p_out,
                '--faults', fp, '--budget', '3.4', '--skeleton', '--result', rp]
    t0 = time.monotonic()
    try:
        w.main()
    finally:
        sys.argv = argv
    elapsed = time.monotonic() - t0
    r = json.load(open(rp))
    ocs = [o['outcome'] for o in r.get('fault_outcomes') or []]
    check('shared deadline: the retry stops on the shared end time and carries the budget label',
          r.get('budget_exhausted') is True and r.get('timeout_hit') is True and r.get('timeout_children') == ['fix_budget'])
    check('shared deadline: the returned result is the stopped retry (skeleton_yield set, faults left not_attempted)',
          r.get('skeleton_yield') is True and len(ocs) == 4 and ocs.count('not_attempted') >= 3 and 'fixed' not in ocs)
    check('shared deadline: the first call used most of the budget (the run passes one full budget)',
          elapsed > 3.4)
    check('shared deadline: the whole worker call stays inside one budget plus one fault attempt',
          elapsed < 4.9)
    return fails

def _pipeline_checks():
    import tempfile
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'ai_router'))
    import pipeline
    fails = []
    def check(name, cond):
        print(('PASS ' if cond else 'FAIL ') + name)
        if not cond: fails.append(name)
    def _gate(classes, unc):
        return {'classes': classes, 'skeleton_intrusions': 0, 'unconnected_total': unc, 'split_nets': []}
    tmp = tempfile.mkdtemp()
    pc = os.path.join(tmp, 'cur.kicad_pcb'); pb = os.path.join(tmp, 'base.kicad_pcb')
    sp = object.__new__(pipeline.Pipeline)
    sp.workdir = tmp; sp.cfg = {}; sp._gseq = 0
    sp.current = pc; sp.base = pb
    sp.last_gate = _gate({'clearance': 1}, 4)
    sp.log = lambda *a: None
    sp._record = lambda *a, **k: None
    sp._leg_ban_args = lambda: []
    sp._leg_layer_args = lambda: []
    sp._leg_skeleton_args = lambda: []
    sp._out = lambda name: os.path.join(tmp, 'stub-fixed.kicad_pcb')
    sp._drc_fault_items = lambda path: ([{'type': 'clearance', 'x': 40.0, 'y': 20.0, 'nets': ['A', 'B']}] if path == pc else [])
    seen = {}
    def _fake_worker(*a, **k):
        seen['args'] = a
        open(sp._out('fixed'), 'w').write('stub')
        return {'fixed': [{'type': 'clearance', 'net': 'A'}], 'failed': [],
                'fault_outcomes': [{'type': 'clearance', 'x': 40.0, 'y': 20.0, 'net': 'A', 'outcome': 'fixed',
                                    'attempts': [{'net': 'A', 'outcome': 'fixed'}]},
                                   {'type': 'track_dangling', 'x': 1.0, 'y': 2.0, 'net': 'C', 'outcome': 'rolled_back',
                                    'attempts': [{'net': 'C', 'outcome': 'rolled_back'}]}]}
    sp._worker = _fake_worker
    sp.tool_gate = lambda *a, **k: _gate({}, 5)  # unconnected grew 4 -> 5: the aggregate gate reverts
    r = sp.tool_fix_violations()
    check('pipeline: the aggregate gate reverts the stage', r.get('status') == 'reverted')
    ocs = {o['type']: o for o in r.get('fault_outcomes') or []}
    check('pipeline: reverted outcomes no longer claim fixed (F14)',
          ocs.get('clearance', {}).get('outcome') == 'reverted')
    check('pipeline: non-fixed outcomes and the attempt record are untouched',
          ocs.get('track_dangling', {}).get('outcome') == 'rolled_back'
          and ocs.get('clearance', {}).get('attempts', [{}])[0].get('outcome') == 'fixed')
    args = seen.get('args') or ()
    bi = list(args).index('--budget') if '--budget' in args else -1
    check('pipeline: the worker call carries a stage budget inside the worker timeout',
          bi >= 0 and 0 < float(args[bi + 1]) <= 1800)
    return fails

def _run_case(case):
    import pytest
    pytest.importorskip('pcbnew')
    assert _run_case_subprocess(case), 'case %s failed' % case

def test_sidecar_dru():
    _run_case('sidecar_dru')

def test_sidecar_plain():
    _run_case('sidecar_plain')

def test_pour_neck_cut_rolls_back():
    _run_case('pour')

def test_stage_budget():
    import pytest
    pytest.importorskip('pcbnew')
    assert not _budget_checks()

def test_yield_retry_shares_stage_deadline():
    import pytest
    pytest.importorskip('pcbnew')
    assert not _shared_deadline_checks()

def test_aggregate_revert_outcomes():
    import pytest
    pytest.importorskip('pcbnew')
    assert not _pipeline_checks()

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] in CASES:
        sys.exit(_case_main(sys.argv[1]))
    _bad = [c for c in CASES if not _run_case_subprocess(c)]
    _f = _budget_checks() + _pipeline_checks() + _shared_deadline_checks()
    if _bad or _f:
        print('FAILED cases:', _bad, 'FAILED checks:', _f); sys.exit(1)
    print('fix_violations census honesty (#316) OK')
