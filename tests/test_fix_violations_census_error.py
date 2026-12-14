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
"""Issue #307: a kicad-cli census failure or timeout inside
cmd_fix_violations (#165) must fail only the fault being verified,
never the whole stage. Pre-fix, the census exception propagated
out of the command, SaveBoard was never reached, and every fix
already verified in the same call was discarded; a census timeout
also carried no nondeterministic labelling. The board is the #165
snapshot fixture (one tracks_crossing + three dangling stubs);
the worker census is stubbed per fault (its temp files are named
fault-%03d-*):
  A) RuntimeError on fault 2 -> faults 1 and 3 still fix, fault 2
     is census_error and stays in the output, no timeout label.
  B) TimeoutExpired on fault 1 -> census_error for that fault and
     the result carries timeout_hit / timeout_children
     ['fix_census'] (the #269/#302 channel).
  C) RuntimeError on fault 1's AFTER census only -> the standing
     attempt is rolled back (its stub stays dangling), with the
     real before-count recorded on the attempt.
Each case runs in its own subprocess: the worker's in-process
caches make repeated cmd_fix_violations calls in one process
stateful (later calls can re-close the crossing differently),
and production runs one worker command per process.
Run: python3 tests/test_fix_violations_census_error.py  (needs pcbnew + kicad-cli)
Under pytest the three cases are three collected tests and nothing
executes at import (an import-time runner here aborted collection
on pcbnew-free environments -- the #303 class)."""
import os, subprocess, sys

CASES = ('a', 'b', 'c')

def _run_case_subprocess(case):
    p = subprocess.run([sys.executable, os.path.abspath(__file__), case],
                       capture_output=True, text=True, timeout=900)
    sys.stdout.write(p.stdout)
    if p.returncode != 0:
        print('FAIL case %s subprocess exited %d' % (case, p.returncode))
        sys.stdout.write(p.stderr[-2000:])
        return False
    return True

def _case_main(case):
    import importlib.machinery, importlib.util, json, tempfile
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'ai_router'))
    try:
        import pcbnew
    except ImportError:
        import pytest
        pcbnew = pytest.importorskip('pcbnew')
    ld = importlib.machinery.SourceFileLoader('w', os.path.join(os.path.dirname(__file__), '..', 'ai_router', 'worker.py'))
    sp = importlib.util.spec_from_loader('w', ld); w = importlib.util.module_from_spec(sp); sp.loader.exec_module(w)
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
    def mk_track(b, code, x1, y1, x2, y2, layer=pcbnew.F_Cu):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(pcbnew.VECTOR2I(NM(x1), NM(y1))); t.SetEnd(pcbnew.VECTOR2I(NM(x2), NM(y2)))
        t.SetWidth(NM(0.25)); t.SetLayer(layer); t.SetNetCode(code); b.Add(t)
        return t
    def drc_faults(path):
        jp = path + '.drc.json'
        p = subprocess.run(['kicad-cli', 'pcb', 'drc', '--refill-zones', '--format', 'json', '--output', jp, path],
                           capture_output=True, text=True, timeout=900)
        assert p.returncode == 0 and os.path.exists(jp), p.stderr
        doc = json.load(open(jp))
        return [v['type'] for v in (doc.get('violations') or []) if (v.get('type') or '') in pipeline.FAULT_CLASSES and (v.get('items') or [])]

    fails = []
    def check(name, cond):
        print(('PASS ' if cond else 'FAIL ') + name)
        if not cond: fails.append(name)

    b = pcbnew.BOARD()
    na = pcbnew.NETINFO_ITEM(b, 'A'); b.Add(na); ac = na.GetNetCode()
    nb = pcbnew.NETINFO_ITEM(b, 'B'); b.Add(nb); bc = nb.GetNetCode()
    nc_ = pcbnew.NETINFO_ITEM(b, 'C'); b.Add(nc_); cc = nc_.GetNetCode()
    ds = b.GetDesignSettings(); ds.m_ViasMinAnnularWidth = NM(0.10)
    dc = ds.m_NetSettings.GetDefaultNetclass(); dc.SetViaDiameter(NM(0.70)); dc.SetViaDrill(NM(0.62))
    mk_pad(b, ac, 5, 20); mk_pad(b, ac, 75, 20); mk_track(b, ac, 5, 20, 75, 20)
    mk_pad(b, bc, 40, 6); mk_pad(b, bc, 40, 34); mk_track(b, bc, 40, 6, 40, 34)
    mk_pad(b, cc, 10, 40); mk_pad(b, cc, 30, 40); mk_track(b, cc, 10, 40, 30, 40)
    mk_track(b, cc, 14, 40, 14, 44); mk_track(b, cc, 20, 40, 20, 44); mk_track(b, cc, 26, 40, 26, 44)
    tmp = tempfile.mkdtemp(); p_in = os.path.join(tmp, 'in.kicad_pcb'); pcbnew.SaveBoard(p_in, b)
    check('fixture: 4 faults before (1 crossing + 3 dangling)', len(drc_faults(p_in)) == 4)
    faults = [{'type': 'tracks_crossing', 'x': 40, 'y': 20, 'nets': ['B', 'A']},
              {'type': 'track_dangling', 'x': 14, 'y': 44, 'nets': ['C']},
              {'type': 'track_dangling', 'x': 20, 'y': 44, 'nets': ['C']},
              {'type': 'track_dangling', 'x': 26, 'y': 44, 'nets': ['C']}]
    real_census = w._drc_fault_census

    if case == 'a':
        def stub(board_file, kicad_cli, timeout=900):
            if 'fault-002' in os.path.basename(board_file):
                raise RuntimeError('stubbed census failure (fault 2)')
            return real_census(board_file, kicad_cli, timeout)
    elif case == 'b':
        def stub(board_file, kicad_cli, timeout=900):
            if 'fault-001' in os.path.basename(board_file):
                raise subprocess.TimeoutExpired('kicad-cli', 900)
            return real_census(board_file, kicad_cli, timeout)
    else:
        def stub(board_file, kicad_cli, timeout=900):
            if 'fault-001-after' in os.path.basename(board_file):
                raise RuntimeError('stubbed after-census failure (fault 1)')
            return real_census(board_file, kicad_cli, timeout)
    w._drc_fault_census = stub
    p_out = os.path.join(tmp, 'out.kicad_pcb')
    r = w.cmd_fix_violations(p_in, p_out, faults)
    oc = r['fault_outcomes']
    check('stage completes with one outcome per fault', len(oc) == 4)
    check('crossing attempt B rolled back on the real census', oc[0]['attempts'][0]['outcome'] == 'rolled_back'
          and oc[0]['attempts'][0]['faults_before'] == 4 and oc[0]['attempts'][0]['faults_after'] == 5)
    check('output board was saved', os.path.exists(p_out))
    if case == 'a':
        check('A: fault before the failure stays fixed', oc[1]['outcome'] == 'fixed')
        check('A: fault at the failure is census_error', oc[2]['outcome'] == 'census_error'
              and oc[2]['attempts'][0]['outcome'] == 'census_error'
              and 'stubbed census failure' in (oc[2]['attempts'][0].get('reason') or ''))
        check('A: fault after the failure is still attempted and fixed', oc[3]['outcome'] == 'fixed')
        check('A: fixed/failed lists agree', sorted(f['x'] for f in r['fixed']) == [14, 26]
              and [f['x'] for f in r['failed'] if f['type'] == 'track_dangling'] == [20])
        check('A: no timeout labelling for a plain census error', not r.get('timeout_hit') and not r.get('timeout_children'))
        after = drc_faults(p_out)
        check('A: only the census-failed stub remains dangling (rollback kept it)', after.count('track_dangling') == 1)
        check('A: no annular_width regression shipped', 'annular_width' not in after)
    elif case == 'b':
        check('B: fault at the timeout is census_error', oc[1]['outcome'] == 'census_error'
              and oc[1]['attempts'][0]['outcome'] == 'census_error'
              and 'timed out' in (oc[1]['attempts'][0].get('reason') or ''))
        check('B: later faults still fixed', oc[2]['outcome'] == 'fixed' and oc[3]['outcome'] == 'fixed')
        check('B: timeout labelling rides the result', r.get('timeout_hit') is True and r.get('timeout_children') == ['fix_census'])
    else:
        check('C: fault at the after-census failure is census_error', oc[1]['outcome'] == 'census_error'
              and oc[1]['attempts'][0]['outcome'] == 'census_error')
        check('C: the real before-count rides the failed attempt', oc[1]['attempts'][0]['faults_before'] == 4
              and oc[1]['attempts'][0]['faults_after'] is None)
        check('C: later faults still fixed', oc[2]['outcome'] == 'fixed' and oc[3]['outcome'] == 'fixed')
        after = drc_faults(p_out)
        check('C: the unverified fix was rolled back (stub still dangling)', after.count('track_dangling') == 1)
    if fails:
        print('FAILED:', fails); return 1
    print('case %s OK' % case)
    return 0

def _run_case(case):
    import pytest
    pytest.importorskip('pcbnew')
    assert _run_case_subprocess(case), 'case %s failed' % case

def test_case_a_census_error_mid_batch():
    _run_case('a')

def test_case_b_census_timeout_labelling():
    _run_case('b')

def test_case_c_after_census_failure_rollback():
    _run_case('c')

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] in CASES:
        sys.exit(_case_main(sys.argv[1]))
    _bad = [c for c in CASES if not _run_case_subprocess(c)]
    if _bad:
        print('FAILED cases:', _bad); sys.exit(1)
    print('fix_violations census-error handling OK')
