# KiCad AI Router — Pivot Plan (programme of record from the pivot tag)

**Owner:** kaushikray2. **Drafted:** 2026-11-29. **Pivot base:** `main` @ `29ae8db`.
**Supersedes:** the open sequence of `plan.md` (P2.2–P2.17 and Phase 3 candidates). The Done history stays in `plan.md` as the record. The master-plan Docmost page is retired in favour of this file plus `tracemaker-pivot-plan.md`.

## Product statement
The AI Router is **the product**. It is a KiCad plugin plus a backend that takes a schematic-complete project to a production-ready board:
1. Capture design intent.
2. Auto-place.
3. Human review.
4. Route to completion.
5. Pours and stitching.
6. Sign-off and release package.

TraceMaker is a pinned engine the AI Router drives through a versioned CLI/JSON contract (see `tracemaker-pivot-plan.md`).

**Decision rule for every capability:** the AI Router owns the workflow, the policy, the constraints, the verification and the user experience. TraceMaker is used for heavy geometry only where it already has a measured, better implementation. The AI Router decides which engine call to make, judges the result with its own gate, and can swap or fall back.

## Programme rules
1. **Measure the premise first.** Before any workstream builds, a cheap measurement on dev/train boards must show the problem is big enough to matter: a cause tally, an oracle ceiling or a baseline.
2. **One active implementation lane at a time**, plus one measurement lane. A lane merges or is killed within about 2 weeks.
3. **Audits on release candidates only.** HIGH findings are fixed before release; the rest are batched into the next release.
4. **Weight effort toward the product.** At least half of each phase's effort goes to items whose exit criterion is completion, clean pass or a user-visible workflow step — not to reports or hygiene.
5. **Gates stay as they are.** kicad-cli DRC on zone-refilled boards is the judge. Byte-identity holds for kernel/finisher changes. The held-out guard stays. hbridge stays raw-record only.
6. **KiCad-native first.** Any constraint KiCad 10 can express is written as a KiCad object. The sidecar holds only the rest.

---

## Phase 0 — Pivot freeze & feature preservation (1–2 days)

**Goal:** nothing implemented so far can be lost, and every branch tip is reachable by tag forever.

### 0.1 Push anything local-only (owner, from the zorinbox / ML350 clones)
- The e2e workflow commit `678d88f` (`.github/workflows/e2e.yml`, on `backend-ui`, never pushed: the token lacks `workflow` scope). Push it from your own client.
- Check that no other local-only branches exist:
  ```
  git for-each-ref --format='%(refname:short) %(upstream:track)' refs/heads
  ```
- Check `agent-runs/` records: copy them into a dated archive, or commit them under `bench/records/`, so the evidence behind every verdict survives.

### 0.2 Backfill missing release tags
The remote has tags only up to `v1.11.6`. Create annotated tags on the release commits:

| Tag | Commit |
|---|---|
| v1.7.0 | 50e9582 |
| v1.12.0 | 50e419c |
| v1.12.1 | 4d629f3 |
| v1.12.2 | fe310fe |
| v1.12.3 | 328e62f |
| v1.12.4 | d653e6e |
| v1.12.5 | 90ed3f6 |

v1.8.0–v1.9.6 are optional: 50f47aa, f0cdb28, 4f187a6, bddacf1, bf5cf41, 4553a1c.

### 0.3 Pivot and archive tags (annotated, pushed)
```
git tag -a pivot-2026-11-29 29ae8db -m "AI Router pivot: main before the pivot plan"
git tag -a archive/backend-ui            48f3cdf -m "backend web UI + accounts, PR #271 (35 commits), pre-pivot tip"
git tag -a archive/engineered-nets-gui   51b8ef6 -m "engineered nets P2.8-P2.12 + #42 + GUI (167 commits), pre-pivot tip"
git tag -a archive/engineered-nets       57848bc -m "engineered nets block, pre-GUI tip (contained in engineered-nets-gui)"
git tag -a archive/phase2e-item4         ec8a75b -m "#64/#65 KILL record (A/B RESULTS-AB6), kept by design"
git push origin --tags
```
- Delete `sweep-nets` after tagging. It is the same commit as `engineered-nets` (57848bc).
- Keep `engineered-nets-gui` and `backend-ui` as live branches; they merge in Phases 1 and 2.
- Keep `phase2e-item4` deleted-or-not at the owner's call; the tag preserves it.

### 0.4 Offline backup
```
git bundle create ai-router-pivot-2026-11-29.bundle --all
sha256sum ai-router-pivot-2026-11-29.bundle
```
Store it off-host. Record the sha in this file.

### 0.5 Feature preservation inventory
Commit this table into `docs/pivot-inventory.md`. Every implemented feature is mapped to the phase where it lands.

| Source | Feature (implemented) | Lands in |
|---|---|---|
| main | Portfolio racing, gate + verdict cache, best-so-far / deadline, bench harness + held-out guard, A* kernel + stamper, Section B diagnostics, RepeatGuard, Suggest detector, ilp taxonomy, layer cost, layer law, pour toolkit (stitch/heal/fix_violations/skeleton), Add server, PCM packaging | Kept as-is (base of every phase) |
| backend-ui | Web UI (Bootstrap/Alpine CSP build), accounts/roles/CSRF/sessions/audit, job detail + log streaming + SVG preview, browser job submit, Security/About pages, Caddy HTTPS profile, contract + compat tests, Playwright e2e | **Phase 1** (merge) |
| engineered-nets-gui: markings, markings_model, markings_dialog | Sidecar store + editor GUI (6 sections), verdict bar + Report dialog, Locate | **Phase 2** → becomes the Design Intent wizard |
| engineered-nets-gui: tlcalc | Z0 / Zdiff solver (multi-ply, mask, Cohn validity) | **Phase 2** (calculator of record for the wizard; cross-checked against engine crules) |
| engineered-nets-gui: rfcheck, rfgeom treatments | RF GATE/WARN checks, return vias, fencing, arc smoothing (`cmd_smooth`) | **Phase 2** (checks) / **Phase 5** (fence generation) |
| engineered-nets-gui: powertree, powerplan, wcca, kbclient | Power tree, worst-case current, per-segment sizing, power_widen / power_vias, KB estimation | **Phase 2** (intent) / **Phase 5** (widening) / **Phase 6** (IR-drop report) |
| engineered-nets-gui: lengthmatch, `cmd_meander` | Length/delay groups, chamfered meanders under the exact checker | **Phase 2** (groups) / **Phase 4** (tuning) |
| engineered-nets-gui: hvdomains | IPC-2221B + IEC Tier 1 creepage/clearance, AI-HV netclasses, domain keepouts | **Phase 2** |
| engineered-nets-gui: quietnets | Quiet profiles, isolation keepouts | **Phase 2** |
| engineered-nets-gui: placement_audit, library_rules, board_index (#42, parked) | AIRule* library-rule extraction + placement audit | **Phase 3** (unparked as the placement checker) |
| engineered-nets-gui: backend parity | Sidecar + netlist upload, server/run_job placement | **Phase 2** |
| phase2e-item4 | #64/#65 mechanisms (KILL) | Archive only. Do not port |
| local docs | `autoplacement_plan.md` | **Phase 3** (Stage 1 + §5 kept; solver stages run behind an adapter, see Phase 3) |

**Exit:** all tags pushed and verified with `git ls-remote --tags`, the bundle sha recorded, the inventory committed.

**Status (2026-11-29): DONE.** 18 annotated tags pushed and ls-remote verified (pivot-2026-11-29, archive/* x4, release backfill v1.7.0-v1.12.5; every release commit version-checked in build_package.py + docker/server.py, zero mismatches). Inventory committed in 6fde731. Bundle `ai-router-pivot-2026-11-29.bundle` sha256 62c661544e7926fd559f5b30cf35f90dc1404be2dec20b8047dd5a9a0f95e5d4 (zorinbox agent-runs/pivot-2026-11-29/; owner copies off-host).

---

## Phase 1 — Baseline, consolidation & engine adoption (2 weeks)

**Goal:** one honest number, one plan, the current engine, and the finished UI merged.

1. **Final exam on `pivot-2026-11-29`.**
   - The 49 held-out dataset-v3 boards, Phase 2 stack vs the v1.9.6 stack, on the #62 harness, both numbers reported.
   - This is the baseline every later phase is judged against.
   - Then the engineered-nets merge gate (#131) is satisfied by its own definition.
   - **Status (2026-11-30): DONE.** Both stacks fully terminal on the ML350 (A: 2026-11-30 03:01-11:27 UTC; B: 11:27-15:06 UTC; same driver, 12 concurrent, no re-runs anywhere). Headline over all 49, errors as failures -- stack A (pivot 29ae8db, backend 1.12.5, engine phase-2-end, work 40M shipped): 43 done / 6 errors, 28 complete boards, 5 clean, completion 84.44%, sums (done boards) 177 unconnected / 127 splits / 2,388 copper. Stack B (v1.9.6, engine 0.12.1 release, work 20M shipped): 49 done / 0 errors, 28 complete, 11 clean, completion 95.67%, sums 304 / 246 / 1,507. The headline gap is A's six crash failures (872 base items scored zero-routed). Secondary over the 43 boards both stacks completed: A completion 96.99% (sums 177/127/2,388, 5 clean) vs B 96.23% (232/181/1,389, 10 clean) -- tied on completion, B markedly cleaner. Errors itemised: stack B none; stack A six, all ROUTER, none re-run, all the identical PipelineError at worker.py:233 _copper_endpoint (refs #301): daglem_reDIP-RIOT__0, dotcypress_klaptik-fx__0, gb-archive_gb-hardware__10, suzan-works_XIAO_CH32X035__1, tjclement_bolt__0, EricYufengWu_ME-0193__1. For five, routing had not begun (ledger holds only setup); EricYufengWu's routing had completed twice over (both variants routed; the crash hit the post-route gate summary) -- it still stands as a failure under the error policy. The #301 crash does NOT hit stack B: B completed all six boards, so the secondary set is 43 solely because of A's crashes (absent them it would be 49). Work accounting: neither engine binary emits a literal work_accounting_version (checked in route-JSON keys, binary strings, version output); both populate the same work schema, and matched probes show identical per-search expansion counts -- per-invocation charged-work ratios A/B of 2.73x / 1.96x / 4.12x on the three single-JSON boards support the shipped caps (40M v2 vs 20M v1) as roughly equivalent budgets; B saved no route JSON for 16 boards, so B work figures are lower bounds. Record: agent-runs/final-exam/RESULTS-EXAM.md (sha256 76aa51d7...), with aggregate-final.json and per-board work files beside it on the ML350. Caveat (owner, 2026-11-30): the measured A/B charged-work ratios (2.73x / 1.96x / 4.12x on the three single-JSON boards; B figures are lower bounds on 16 boards) mean stack A may have had up to ~2-4x stack B's compute, so the secondary-set completion tie is NOT an equal-compute result.
2. **Merge `backend-ui` (PR #271).**
   - Its contract and compat tests prove the plugin's API is unchanged.
   - Owner pushes `678d88f`. CI is green.
   - **Status (2026-11-29): DONE.** PR #271 merged as ae0fff8 (parents 6fde731 + 48f3cdf); PR CI green (tests + package, run 46330776457); round-16 issues #272-#290 closed on the merge. Still outstanding: the owner push of `678d88f` (.github/workflows/e2e.yml) from his own client.
3. **Engine adoption: phase-3-end or phase-4-end, whichever TraceMaker tags first** (TraceMaker plan T1).
   - Scratch backend first, then production on the owner's word.
   - Recalibrate the work defaults for `work_accounting_version`.
   - Wire `exit_reason`, `--finish-rip-walls` (opt-in) and `--pair-negotiate` (opt-in).
   - A/B on dev boards: equal or better gate triples.
   - **Status (2026-12-01): IN PROGRESS — Step 1 (A/B measurement) DONE, proposal ADOPT.** Pin under test: TraceMaker phase-4-end (commit a013f365, binary sha256 17bd4010...), pin hash verified before any run. Calibration finding: the shipped 40M work default was calibrated under the v2-style accounting (the plugin recalibration against the Phase 2 engine), so phase-4-end at 40M is the reach-equivalent arm and no work-default recalibration is required; a B@20M probe on the Nomad fixture was outcome-identical (the cap never bound). Dev set (copper-tally 7) plus smoke (hbridge, mapone, Nomad fixture), ML350, serial, identical prepared inputs per arm: set totals A (phase-2-end @ 40M) 14 unconnected / 10 splits / 355 copper, completion 98.13%, vs B (phase-4-end @ 40M) 10 / 9 / 355, completion 98.66% — the equal-or-better criterion is met on totals. Named regressions under B: juniper +1 unconnected (GND pour split at refill; its engine leg routed 100%), STM32-RF +1 copper, pocket-reform +1 copper (delivered unconnected equal). An independent kicad-cli census agrees with the pipeline gates on all 21 delivered boards. Step 2 (exit_reason, --finish-rip-walls and --pair-negotiate wiring) stays queued after Wave 1; production adoption on the owner's word. Record: agent-runs/phase1-item3/RESULTS-ITEM3-STEP1.md (ML350, mirrored on the zorinbox; sha256 45f044d1...).
   - **Owner ruling (2026-12-02): Step 1 ACCEPTED.** The phase-4-end pin and the 40M work default stand; no recalibration. Scratch backend keeps phase-4-end; production stays on 1.10.2 -- no production decision yet. Before a production decision (after Step 2 merges): one wider A/B on at least 20 dev/train boards beyond the copper-tally 7, same two arms at 40M, serial on the ML350, gate triples + vias + wall time + peak memory, every worse board named with its reason; the held-out set stays consumed. Vias note: the engine's -6.4% via saving does not reach delivered boards (849 -> 846 across the dev set) -- the plugin's finishing stages own the delivered via count. juniper's GND split after refill (U6.3 stranded from the C1.2 island, not closed by the finisher) is carried into the copper-tally F6 measurement as a named case; no separate issue, no routing change for it now. Step 2 stays queued behind Wave 1.
   - **Wider A/B (2026-12-08): DONE -- production adoption HOLD pending Step 2.** 22 dev/train boards beyond the copper-tally 7, same two arms at 40M, serial on the ML350, identical prepared inputs per arm. Totals: completion 97.62% on both arms; A (phase-2-end) 77 unconnected / 60 splits / 1,976 copper, 2,946 vias, wall 92,840 s, peak memory max 20.48 GiB; B (phase-4-end) 77 / 60 / 1,987 copper, 2,880 vias, wall 96,877 s, peak memory max 17.29 GiB. The equal-or-better exit criterion is not met on copper across this sample (B +11, +0.6%); vias -2.2% and worst-case memory -16% favour B, wall +4.3% against. Worse under B (8): jamesturton_bose-qc35-usb-c__0 (vias +2), wyager_vumeter__0 (copper +1), sfast_ovc__7 (copper +3), mlab-modules_PROGLOG01__0 (copper +2, vias +1), ThePurpleOne_volumer__1 (unconnected 2 -> 3, splits 2 -> 3; the only outcome regression), harmalkar_satellite-prototype__2 (copper +5), spectrumero_filestick__0 (copper +1), e3w2q_Kasumigasane-keypad__0 (vias +3). Owner ruling (2026-12-08): phase-4-end is neutral, not a win, on the 22 fresh boards; production adoption HOLD pending Step 2 -- production stays on 1.10.2, scratch keeps phase-4-end, and the production question returns after Step 2 merges, with the opt-in flags measured on the same 22 boards. Record: agent-runs/phase1-item3-wideab/RESULTS-WIDEAB.md (ML350, mirrored on the zorinbox; sha256 6806f25f...).
   - **Step 2 (wiring) (2026-12-14): IN PROGRESS -- delivered on branch item3-step2-wiring (PR #360), held for the owner's merge word.** exit_reason is read from route.json into the run record and the ledger for every engine pass, variant and race leg (absent recorded as absent -- the phase-2-end engine does not emit it; the phase-4-end engine emits 'complete' / 'open_connections' / 'unconnected_after_refill'). --finish-rip-walls and --pair-negotiate are opt-in config settings (plugin dialog + both backend config UIs), off by default everywhere including the backend's shipped default config, and reach the engine only when on. With both off, mapone / hbridge / co2mon AUTO under KiCad 10.0.9 are byte-identical to the Step 1 arm-B (phase-4-end) deliveries (mapone 2bb6cbd0..., hbridge f281e8b5..., co2mon 2848441d...; fix_violations recorded no_router_faults on all runs). The b406ff0d... mapone sha quoted in some earlier lane records is the phase-2-end arm-A / packaged-binary delivery, not arm B's -- see the record for the evidence. The 40M work default stands. Harness fix (no product change): the measurement harnesses now also stage the engine config home at /home/airuser and pre-flight-abort when the configured engine path is missing inside the container (the #313 privilege drop had silently discarded the staged HOME; the #356 and #317 lanes each lost runs to engine-less series). Next per the 2026-12-08 ruling: the B0/B1/B2 flag measurement on the same 22 boards after this merges. Record: agent-runs/phase1-item3/RESULTS-ITEM3-STEP2.md (ML350, mirrored on the zorinbox; sha256 2d60d8fd...).
4. **Ready-to-fix rulings:**
   - #265: `_cands_conflict` victim-net conflict, a one-condition fix.
   - #269: a probe timeout ranks *behind* a completed verdict, and deterministic runs are labelled when any wall-clock timeout fires.
   - #266 (net roles by name) is deferred to Phase 2. Markings and intent supply the roles.
   - #164/#165/#166: rule them or close them as won't-do.
   - **Status (2026-11-29): #265 and #269 DONE.** #265 fixed in c4e6e75, #269 fixed in cf38c69 (both subjects = issue titles verbatim; fail-before/pass-after regression tests for each); merged to main in 0d54c24; both issues closed. Branch suites pytest 400 / standalone 86; mapone AUTO byte-identical vs main. #164/#165/#166 RULED by the owner 2026-11-29 (comments on each issue): #165 APPROVED Option B, highest priority of the three, with snapshot-overhead reporting; #166 APPROVED for fix_violations only (stitch/heal extension gated on a dev/train ledger count); #164 APPROVED in principle, merge held until the final exam numbers are recorded, PR must name every changed board + old vs new census + re-baselined acceptance numbers. Sequence: ilp_repair disposition, then #165, #166, #164. Owner addendum on #269: the ledger must record which leg/probe timed out when a timeout sets deadline_hit. #266 deferred to Phase 2 as planned.
   - **Status (2026-11-30): #165 DONE (Option B, owner merge approval 2026-11-30).** Per-fault snapshot/rollback in cmd_fix_violations (fix commit subject = issue title verbatim; per-fault outcomes in the ledger via fault_outcomes; aggregate gate unchanged as backstop). Regression test reproduces the net-negative batch +2 case (fails on main, passes on the branch). Dev-board identity: all 8 engaged fix_violations calls across 5 dev boards replayed -- no board's result changes (outcomes + copper geometry; raw bytes differ between any two worker runs, main-vs-main control included). One named case: a Singularity level trade (501 -> 501) is kept, as on main -- the strictly-more question belongs to #166. Snapshot overhead: ~13-15 s per fault that stands (the kicad-cli DRC census per stood fix), zero added cost when nothing stands, peak memory unchanged in class. Merged d4b240f; merged-tree suites pytest 446 / standalone 98; refs #165 (issue left open for the owner's verification and closure). Record: agent-runs/fix-165/RESULTS-165.md.
   - **Status (2026-11-30): refs #306 DONE** (PR #309 merged 7b32b0c on the owner's word, 2026-11-30). Timed-out finish_attempt can no longer orphan its finish_attempt_once rungs: tree kill on timeout at both levels (rungs share the coordinator's process group), private per-rung output moved onto out_path only on a routed verdict, and one shared ladder budget inside the caller's timeout so rung timeout_hit is reachable on the AUTO path. Regression test fails on main / passes on the branch; suites pytest 446 / standalone 99; mapone AUTO byte-identical. Record: agent-runs/fix-306/RESULTS-306.md.
   - **Status (2026-11-30): refs #301 DONE** (PR #328 merged to main at dcaad6a on the owner's word after his verification; issue closure is the owner's). cmd_summary no longer dies on a pad-less fragment that touches a pour: _copper_endpoint dispatches on item type (vias by position, tracks/arcs by their ends) and zones -- which GetConnectedItems returns for pour-touching fragments and which have no GetStart/GetEnd -- contribute no segment ends. Reproduced on a synthetic board with the exact exam failure shape (worker exit 1, AttributeError at worker.py:233, no result line); regression test fails on main / passes on the branch; suites pytest 449 / standalone 99; mapone AUTO byte-identical. No held-out board was touched. Record: agent-runs/fix-301/RESULTS-301.md. Owner review F1 part 2 added on the same branch before the merge (owner-verified): cmd_summary's three report-only censuses (via_on_pad, pour_stranded, split_details) run guarded -- a census failure records {'error': '<Type>: <message>'} in the summary (the via_on_pad slot itself; pour_stranded_error / split_details_error keys for the other two), surfaces in the gate record (ledger.json), is logged once, and the summary completes with gate numbers unchanged; gate-critical counts stay unwrapped and still fail loudly. Regression test tests/test_summary_census_guard.py; evidence appended to the same record.
   - **Status (2026-11-30): refs #307 DONE** (PR #329 merged to main at 1233d28 on the owner's word after his verification; issue closure is the owner's). A failed or timed-out kicad-cli census inside fix_violations now fails only the fault being verified (rollback, outcome census_error, batch continues); a census timeout adds timeout_hit / timeout_children ['fix_census'], consumed by tool_fix_violations as nondeterministic (the #302 flag, never deadline_hit). Regression test fails on main / passes on the branch. Main was merged into the branch before the merge (merge commit d298920; no rebase, per the owner's ruling), so the merged tree carries both the #301 census guard and this change, verified identical to the branch tip's tree. Final evidence on the merged tip d298920, all arms on the ML350: collection 459 tests in 31 s; pytest pcbnew-capable 454 passed / 5 skipped; pytest pcbnew-free 352 passed / 39 skipped with the census file at exactly 3 skipped; standalone 102 pass / 0 fail; mapone AUTO pair byte-identical on that host. Record: agent-runs/fix-307/RESULTS-307.md.
   - **Status (2026-12-02): refs #310 DONE** (fourth-review programme, Wave 1; PR #330 merged at 56b280e, branch fix-310-token-scope, head 76a5510). The shared bearer token is scoped in _guard to the routes the plugin calls (/api/runs* only; /health is public) and its identity carries role operator: users, sessions, token rotate, the masked token view, audit, config, /api/system, /api/tracemaker/* and the whole self-test surface answer 403 to a bearer identity and require a user session with the matrix role. The owner's review on the PR took /api/selftest* out of the token's scope (the token had been able to record baselines) and dropped the bearer role from admin to operator. Legacy token sign-in (the air_token cookie and /login) is retired once user accounts exist: an explicit legacy_token_login: true is then ignored, and the Security settings show it unavailable with the reason; before any account exists the legacy flow is unchanged. Evidence (ML350 container): fail-before (token recorded baselines; forced-on legacy sign-in administered over existing accounts) / pass-after; collection 468, pcbnew-capable 463 passed / 5 skipped, pcbnew-free 361 / 39, standalone 104 files; mapone AUTO pair byte-identical. Records: agent-runs/fix-310/RESULTS-310.md and RESULTS-310B.md.
   - **Status (2026-12-05): refs #311 DONE** (fourth-review programme, Wave 1; PR #331 merged at fc97a49, branch fix-311-body-caps, head eea180f). Unauthenticated memory exhaustion closed: per-route body caps enforced from the headers before the body is read (64 KiB for /auth/*, /login and the JSON API; 64 MiB for authenticated POST /api/runs only, auth checked first; 413 past the cap); Transfer-Encoding refused (400 + close, the chunked decoder deleted -- the #321 framing item pulled forward); scrypt derivations bounded by a semaphore of 3; connections capped at 64 global / 16 per client IP (socket peer address) with Handler.timeout 30 s and an immediate 503 past either cap; mem_limit ${AIR_MEM_LIMIT:-24g} (measured peak RSS 22,030,303,232 bytes, about 20.5 GiB, on the largest production board, cgroup memory.peak on a scratch backend; the README documents the per-job figure, the scaling rule against max_concurrent_jobs (ceiling 64), and that AUTO can reach the finish ladder). OOM handling: the job tree is the OOM killer's preferred victim (runner oom_score_adj) and a SIGKILL death is named out-of-memory only when the cgroup oom_kill counter (ai_router/oom_probe.py) confirms it, otherwise 'killed by SIGKILL (likely out of memory)'; the package's own SIGKILL paths (worker tree-kill, race watchdog, subprocess timeouts) never read as OOM (enumeration in RESULTS-311C.md; the watchdog behaviour is pinned by test). Owner-verified at eea180f: CI green; native Windows suite 343 passed, OOM tests 3 pass / 5 clean skips; the Windows signal.SIGKILL crash in pipeline._worker is fixed (literal -9) and oom_probe.py ships in the PCM package. Evidence (ML350 container): collection 485, pcbnew-capable 480 passed / 5 skipped, pcbnew-free 378 / 39, standalone 108 files; mapone AUTO pair byte-identical. The 384 MiB degraded-'done' case is recorded on #317 as a required _mark_nondeterministic source. Records: agent-runs/fix-311/RESULTS-311.md, RESULTS-311B.md, RESULTS-311C.md.
   - **Status (2026-12-05): refs #312 DONE** (fourth-review programme, Wave 1; PR #332 merged at 4f339e8, branch fix-312-account-security, head eaab474). Account security, one commit per item, all six design calls owner-accepted as made: login usernames capped at 64 before auditing or throttle keying (over-long rejected, never truncated; expired throttle state pruned at every entry point); throttle attempts reserved atomically under the lock before the scrypt verify; the hard lock replaced by a progressive delay (15 s doubling, capped at 900 s) keyed on (username, IP) plus per-IP, with the distributed-spray trade-off recorded; llm.api_key cleared when llm.endpoint changes without a replacement key; per-user pw_epoch in users.json bumped inside set_password (the one function the web change, the admin reset and the recovery CLI all pass through; the same-password rehash deliberately does not bump) and checked in get_session; legacy-cookie state changes gained Origin / Sec-Fetch-Site / JSON-only checks scoped to the legacy identity (ruled not moot: pre-account it is the only, admin-equivalent credential; the #310 post-account retirement is untouched and pinned by test). Evidence (ML350 container): fail-before / pass-after per item; collection 500, pcbnew-capable 495 passed / 5 skipped, pcbnew-free 393 / 39, standalone 109 files; mapone AUTO pair byte-identical. Record: agent-runs/fix-312/RESULTS-312.md.
   - **Status (2026-12-07): refs #313 DONE** (fourth-review programme, Wave 1; PR #333 merged at 72d9a9c, branch fix-313-availability, head 4acd77f; issue closure is the owner’s). Availability, one commit per item: a per-job try/except in _worker_loop marks the failing job error with its reason and the worker thread survives (task_done exactly once, from a finally; a job that already reached a terminal state or was cancelled keeps it); _atomic_write creates its temp file with mkstemp in the target directory and takes a mode argument (0644 default; config.json passes 0600) so concurrent writers can no longer collide on the old per-process temp name or publish a mixed file; preview renders are bounded server-wide by a semaphore (2 concurrent; a 10 s acquire timeout answers 503) and a failed render is negatively cached for 30 s keyed by the source (name, mtime, size); /data ownership is fixed at container start -- airuser’s uid is pinned to 1001 and docker/entrypoint.py chowns only the server’s own subtrees (config, runs, logs, tracemaker, selftest) as root, then drops to uid 1001 and execs the server, so a fresh volume serves on first start with no manual step (demonstrated in the record); the user CLI drops to uid 1001 when started as root and the README recovery commands use docker exec -u airuser (owner hold round: a root-run recovery CLI had rewritten users.json root:root 0600, unreadable by the server, which fails closed); the pending-job queue is capped by the config value max_queued_per_worker (default 32) times the worker count, and POST /api/runs (and /api/selftest/run) answer 429 + Retry-After past the cap. The one unidentified failure in the first full run was named in the hold round: test_298’s concurrent-setup double-200, a test-harness race (auth_store() is created lazily with no lock and the harness never calls main(), which creates it at startup in production), tracked on #321, not production. Evidence (ML350 container, at head 4acd77f): fail-before / pass-after per item in tests/test_backend_availability.py; collection 510, pcbnew-capable 505 passed / 5 skipped, pcbnew-free 403 passed / 39 skipped, standalone 110 files; mapone AUTO pair byte-identical. Records: agent-runs/fix-313/RESULTS-313.md and RESULTS-313B.md.
   - **Status (2026-12-07): refs #314 IN PROGRESS** (fourth-review programme, Wave 1; branch fix-314-cancel-trees, head b9feea0). Cancel no longer leaves process trees running: the job runner (docker/run_job.py) points every job at a per-job registry file (ai_router/child_registry.py, env AIR_CHILD_REGISTRY, <job-dir>/child_groups.jsonl); every detached spawn site registers its process group -- the summary worker children and coordinators (worker.py _worker_child), the finish ladder KRT/Freerouting groups (_run_group) and the portfolio race legs (pipeline.py _spawn_leg) -- and on SIGTERM the runner kills every registered group (TERM, bounded poll, then KILL) before exiting 143, so a cancel takes the whole tree, grandchildren included. On Linux every child the job spawns is armed with PR_SET_PDEATHSIG via a preexec prctl (the parent pid is captured before the fork, and a child that finds itself already reparented takes the signal at once, closing the spawn race; a spawner that legitimately is pid 1 does not trip it), so the tree also dies if the runner is SIGKILLed; off Linux nothing changes. Regression pins: the #306 finish_attempt tree kill and its shared-session rungs are untouched (a rung with new_session=False registers nothing), and a cancel SIGTERM can never be named out of memory (#311: the runner exits with a plain code, never a signal death, and a -15 death carries no OOM wording at the engine or worker surfaces; the oom_probe confirmation gate is not consulted on any cancel path). Evidence (ML350 container): fail-before / pass-after per item in tests/test_cancel_process_trees.py (9 tests; the acceptance test cancels a raced portfolio job mid-run and asserts no engine or worker process survives, bounded polling only, no fixed sleeps); collection 519, pcbnew-capable 514 passed / 5 skipped, pcbnew-free 407 passed / 41 skipped / 3 failed with the 3 failures identical on main (privilege-drop tests, artefacts of the root-run pcbnew-deletion route; all pass in the standard suite), standalone 111 files (109 pass; the 2 exit-1 files are Nomad-fixture skips, identical on main); mapone AUTO pair byte-identical (result sha256 b406ff0d76e4ab130e504230bca0e9328dc125319183fe741af0da3e0b308367, gate 0 unconnected / 138 violations / 0 copper on both arms). Record: agent-runs/fix-314/RESULTS-314.md.
   - **Status (2026-12-07): refs #315 IN PROGRESS** (fourth-review programme, Wave 2; branch fix-315-tabu-yield, head 290a830). The shared attempt tabu (62b08cc) keyed on the bare (board sha, net, victims) triple, so a failure caused only by the pour-skeleton reservation was recorded against the attempt in every environment, and the _with_yield retry -- which stands the reservation down precisely so the attempt can run unreserved -- filtered the attempt out before executing it; _with_yield also dropped one run's timeout_hit/timeout_children from the returned result. Fix option (a): the tabu key carries the attempt environment (_tabu_env: the skeleton reservation state plus the no-tracks law and layer-cost spec the attempt was planned and priced under), and _with_yield merges both runs' timeout labels (timeout_hit OR, timeout_children sorted union). Evidence (ML350 container): tests/test_tabu_yield.py fail-before 7 failed / 1 passed on main, 8 passed on the branch; suites collection 520 -> 528, pcbnew-capable 513 -> 521 passed with the same 2 failures on both trees (test_ilp_leg_isolation coordinator tests, artefacts of this container route), pcbnew-free 408 passed on both with the same 3 privilege-drop failures, standalone 111 -> 112 files with the same 3 failures; mapone AUTO pair byte-identical (result sha256 b406ff0d76e4ab13..., gate 0 unconnected / 138 violations / 0 copper), hbridge and co2mon pairs byte-identical, vumeter gate-identical on every run with delivered bytes differing run-to-run on main alone (fix_violations re-close nondeterminism; named in the record). Record: agent-runs/fix-315/RESULTS-315.md.
   - **Status (2026-12-08): refs #316 IN PROGRESS** (fourth-review programme, Wave 2; branch fix-316-census-fixes, head 27f6b81 + the 2026-12-14 owner hold round). The #165 per-fault census now judges honestly. (1) Census files are staged with the source board's .kicad_pro / .kicad_dru beside them, so the recount judges under the project's own rules as the gate does -- in the new test a .kicad_dru track_width rule flips the crossing fix from standing (default rules) to rolled back (project rules). (2) A standing attempt must also not grow the census's unconnected items or pour splits, read from the same census JSON -- the per-fault form of the aggregate gate's connectivity terms; a bridge that severs another net's pour neck now rolls back per fault (with the counts and the regressed term named on the attempt) instead of sinking the whole batch at the gate. (3) The stage runs under a budget inside the worker timeout (the pipeline passes the timeout _worker will enforce, minus a 120 s reserve for the final refill + save + result write): on exhaustion it stops between faults, keeps the fixes standing, records the rest not_attempted, and labels the result budget_exhausted + timeout_hit / timeout_children ['fix_budget'] through the #307 channel (never deadline_hit, #302); each census is capped at the budget remaining, and a budget-exhausted result is not yield-retried. The budget is one end time computed once in the worker's main() for the whole worker call, so a yield retry that does run (a first call that fixed nothing without exhausting the budget) re-enters against the same end time and stops on it with the same label -- never a second full budget (owner hold on PR #355, 2026-12-14). (4) When the aggregate gate reverts the stage, fault_outcomes that said 'fixed' are rewritten 'reverted' (review F14; attempts keep their worker-side record), and the pipeline logs a budget exhaustion. Measurement (the #165 corpus replayed on the ML350: 8 engaged stage calls, 43 faults fed, base vs branch worker on identical staged inputs): worker results identical on every call and output copper geometry identical on all 5 calls with output, so no dev board's delivered result changes; the stage's 10 stood fixes were all kept by the aggregate gate in the original runs (ledger status 'fixed' on every call with fixes, zero reverts), so the kept-fix gain is 10, not zero -- the default-off recommendation the issue asked for if gain were zero is not triggered, and the stage stays on by default. The #316 checks themselves changed no dev-corpus outcome (guardrail incidence zero, as the #165 census found at its landing) and added no measurable wall: branch Σ 357.6 s vs base Σ 359.6 s across the corpus, 20 censuses (2 per stood fault, ~3.5 s each in this container). Evidence (ML350 container, image ai-router-backend:1.12.5-p3): tests/test_fix_violations_census316.py, 27 checks -- the targeted checks fail on main (project-rule recount/rollback, pour-neck rollback, budget acceptance, F14 outcomes, --budget presence), all pass here, and the no-.dru control's behavioural checks pass on both trees; suites vs re-measured base 5085509: collection 528 -> 533, pcbnew-capable 521 -> 526 passed / 5 skipped with the same 2 failures on both trees (test_ilp_leg_isolation coordinator tests, container-route artefacts), pcbnew-free 408 passed on both with the same 3 privilege-drop failures and skips 42 -> 47 (the new file skipping cleanly), standalone 112 -> 113 files with the same 4 failures on both trees (test_package_import among them passes when run on its own on both trees -- a loop-ordering artefact). Disclosed migration: the #307 census-error test's stubs take and forward the census's new timeout parameter. Record: agent-runs/fix-316/RESULTS-316.md. Owner hold round (2026-12-14, PR #355): the shared-end-time fix above, with a regression test driving the real main() / _with_yield composition; addendum record: agent-runs/fix-316/RESULTS-316B.md.
   - **Status (2026-12-14): refs #356 IN PROGRESS** (fourth-review programme, Wave 2 interlude; branch fix-356-kicad-pin, head 049c51a). The KiCad 10.0 PPA superseded 10.0.8 on 2026-12-12, so the Dockerfile pin (kicad / kicad-footprints / kicad-symbols at 10.0.8~ubuntu24.04.1) no longer installs and every CI image build failed before any test ran, main included. The pin moves to 10.0.9~ubuntu24.04.1; the ci.yml header and ai_router/naming.py version mentions and a CHANGELOG entry move with it. Gate check (ML350; the KiCad version is part of the judge): the delivered mapone, hbridge, co2mon and vumeter boards were re-gated under the old image (ai-router-backend:1.12.5-p3, KiCad 10.0.8) and a new image built from this branch (KiCad 10.0.9) with identical staged inputs (delivered board + .kicad_pro sidecar) and identical measuring code (the branch tree Pipeline.tool_gate in both containers) -- the full gate record (gate triple, per-type census, via count, board sha) is identical under both versions on all four boards: mapone 0/0/0 (138 violations, 6 vias), hbridge 0/0/0 (57, 0), co2mon 0/0/7 (96, 211), vumeter 0/0/26 (93, 29); and one mapone AUTO run end to end on the new image reproduces the 10.0.8 result byte-identically (gate 0/0/0, result sha256 b406ff0d76e4ab130e504230bca0e9328dc125319183fe741af0da3e0b308367), with an old-image control run on the same tree and staging also landing on b406ff0d. No count moved. Method note: the first new-image AUTO attempt left 72 unconnected -- an artefact, not a KiCad effect: the #313 entrypoint drops to airuser whose HOME is /home/airuser, so the harness engine config staged at the old HOME was never read and tm_relax failed on a missing engine path; with the config mounted at /home/airuser the run is byte-identical. Durability proposal (not implemented): build the backend image FROM a KiCad base image published by us (GHCR) and rebuild that base only on purpose, so a PPA supersede can never break CI again; trade-off: a manual base rebuild + re-gate (this gate check) on every deliberate KiCad bump, plus carrying the base image. Record: agent-runs/fix-356/RESULTS-356.md.
   - **Status (2026-12-14): refs #317 IN PROGRESS** (fourth-review programme, Wave 2; branch fix-317-timeout-labels, head 2dc710d). Every wall-clock timeout that can decide an outcome now labels the run non-deterministic through one helper, Pipeline._mark_nondeterministic(source): it sets the flag, appends the source to Pipeline._nondet_sources and records a 'nondeterministic' ledger entry naming the source; it never touches deadline_hit, which stays reserved for the run's own shared deadline (#302). Sources: worker_timeout (the _worker subprocess cap, 1800 s default, 3900 s for the engine-carrying commands), engine_pass_timeout, engine_variant_timeout, engine_reroute_timeout (its expiry was swallowed into a bare 'error' record), engine_time_limited (the engine's own route JSON reports time_limited or stopped_by 'time', in tool_route and in _route_variant), gate_drc_timeout (the 900 s kicad-cli cap in _drc_measure -- the JSON path's expiry was swallowed into the text fallback, both paths now mark -- and in _drc_fault_items), race_watchdog (a _race_heat leg killed with no result; labelled once per heat), and engine_oom (issue comment 7431283258: an engine leg's -9 death at the engine_error sites labels the run only when oom_probe.oom_confirmed gates it -- the #311 strict cgroup oom_kill rise across the leg; the mark lands before the error propagates, so a runner that absorbs the death into a degraded 'done' delivers that done labelled). The five finisher-child sites (fix_violations census, finish_leg, long_finish, ilp_repair, heal) route their existing deterministic-gated labelling through the helper with the worker's timeout_children as the source; firing condition and log lines unchanged. Race legs carry nondeterministic + nondet_sources back on their outcome (race_leg.py) and the parent re-marks through the helper when it polls the outcome (_poll_leg). No acceptance or selection key is touched. Evidence (ML350 container, image ai-router-backend:317-kicad-10.0.9; every number for this item is judged under KiCad 10.0.9): tests/test_timeout_labels_317.py, 12 checks -- on main e9907ad 11 fail (nine sources carried no label at all; fix_census / finish_attempt already set the flag on main and fail only the new source-record assertions; the twelfth, an unconfirmed -9 death must not label, passes on both trees and guards the #311 gate) and all 12 pass here. Suites vs re-measured base e9907ad in the same image: collection 534 -> 546, pcbnew-capable 527 -> 539 passed / 5 skipped with the same 2 failures on both trees (test_ilp_leg_isolation coordinator tests, container-route artefacts), pcbnew-free 408 -> 420 passed / 48 skipped with the same 3 failures on both trees (privilege-drop tests, artefacts of the root-run pcbnew-deletion route), standalone 113 -> 114 files, 109 -> 110 pass with the same 4 failures on both trees. Mapone AUTO pair on the ML350 byte-identical (result sha256 b406ff0d76e4ab130e504230bca0e9328dc125319183fe741af0da3e0b308367, gate 0/0/0, 138 violations, 6 vias; fix_violations does not engage on mapone). Cross-host measurement (this item's question): mapone AUTO under KiCad 10.0.9 on the ML350 (72 cores) and the zorinbox (4 cores; zorinbox-1 unreachable at measurement time), identical inputs, staging, engine binary and image -- 3 repeats per host in the default configuration plus 1 per host with the deterministic configuration engaged (leg record deterministic true), all 8 runs byte-identical b406ff0d with gate 0/0/0: same-host repeats are stable and there is no cross-host difference on this board for core-count-sensitive racing to explain (the leg record shows time_limited false / stopped_by none on both hosts -- the leg completes inside both budgets); where a clock-bounded leg does occur, the engine_time_limited source now labels it through the helper. Harness note: the #313 entrypoint rewrites HOME to /home/airuser, so the harness mounts the config home at /home/airuser as well (the #356 lane's fix); a first zorinbox series without it ran engine-less (72 unconnected) and is not used. Record: agent-runs/fix-317/RESULTS-317.md.
   - **Status (2026-12-17): refs #358 DONE** (fourth-review programme, Wave 2 interlude; PR #362 merged at c8e3bc2, branch fix-358-kicad-base, implementation head d549fe0, refs #361 folded in as db47c6e; pin-move follow-up on branch fix-358-pin-move, implementation head 055b3a2). The KiCad-bearing first layer of docker/Dockerfile is our own versioned base image: docker/Dockerfile.kicad-base (Ubuntu 24.04, the KiCad 10.0 PPA, kicad / kicad-footprints / kicad-symbols pinned at 10.0.9~ubuntu24.04.1 plus the apt and Python dependencies the old first layer installed), published to ghcr.io/kaushikray2/ai-router-kicad-base:10.0.9-1 by the workflow_dispatch-only workflow .github/workflows/kicad-base.yml, run from main on 2026-12-16 after the merge (run 49923666712, success). The package is PUBLIC under the owner ruling of 2026-12-14 and its four conditions: the pre-publish check of docker history and image inspect, layer by layer, found no secrets (the image is the Ubuntu rootfs plus the pinned apt layer and a source-note file; Env carries only PATH, DEBIAN_FRONTEND and TZ); the GPL source note naming the KiCad source repository and the PPA source packages is present as an image label, as /usr/share/doc/ai-router-kicad-base/KICAD-SOURCE.txt in the image and in the README; the fallback local build is documented in the README; and the digest pin. docker/Dockerfile builds FROM the base pinned BY DIGEST, so a PPA supersede can no longer break a build (the refs #356 failure mode); the pin-move follow-up moves the committed pin from the locally built digest (sha256:2a4224d9...) to the published digest sha256:b4787f99c623c3240bc7a328bf16241e7b6ba74255c6bebcc8bc5f810e62086d, so CI pulls the published base instead of falling back to the local bootstrap build on every run. Every run record (status.json) names the base it ran under as kicad_base_image. Pin-move verification on the ML350, judged under KiCad 10.0.9: anonymous pull by the pinned digest under a fresh empty Docker config (no credentials); both local base images removed first, then the backend built from the pin with no build-arg override — the build log resolves ghcr.io/kaushikray2/ai-router-kicad-base:10.0.9-1@sha256:b4787f99... and extracts its layers, zero launchpadcontent fetches, no bootstrap build, and the built image carries AIR_KICAD_BASE_IMAGE as the published pin; gate re-check against the refs #356 record — the entire gate dict identical on both boards (mapone 0/0/0, 138 violations, 6 vias, board sha b406ff0d...; hbridge 0/0/0, 57 violations, 0 vias); a live run_job run in the published-base image delivered mapone byte-identical (b406ff0d...) with kicad_base_image naming the published pin; suites against main c8e3bc2 in the same published-base image, zero deltas — collection 562 = 562, pcbnew-capable 555 passed / 2 failed / 5 skipped with the same failures on both trees (test_ilp_leg_isolation coordinator pair), pcbnew-free 436 passed / 3 failed / 48 skipped with the same failures on both trees (privilege-drop trio), standalone 115 files, 112 pass with the same 3 failures on both trees. refs #361 (its own commit db47c6e, in PR #362): test_route_flags_gate_on_probe builds its second fake engine only after the first block has run, so the two stubs stop sharing one probe-cache entry where both are sys.executable; assertions unchanged, no skip; verified on Linux only (16/16 in the wiring file), no native Windows result claimed. Issue closure is the owner's. Records: agent-runs/fix-358/RESULTS-358.md and agent-runs/fix-358/RESULTS-358B.md.
   - **Status (2026-11-30): addendum DONE; audit rounds 17-19 closed out.** The #269 addendum landed via round 17: worker results carry timeout_children and the ledger records them. Round 17 (#291-#300, external review of the post-pivot code): all ten proven, fixed, merged in 22d16c3; the owner's native Windows verification closed nine (2026-11-30). Round 18: #302 (the #269 fix's own deadline_hit overload -- split into Pipeline.nondeterministic, escalation gate unchanged) and #303 (pcbnew collection guard) fixed and merged in 59dceff, suites pytest 424 / standalone 90. The #297 queue-window residual and #304 (invalid Content-Length left the connection keep-alive) were then fixed and merged in f5f0ee6 (own commits 6ddaa91 / 34ebbc3, deterministic fail-before tests), CI green; #297/#304 closed. #305 (native-Windows suite failures, pre-existing) is filed and queued.
5. **`ilp_repair` disposition (P2.2b).**
   - Child-process legs (P-D).
   - Self-verifying cutset (P-C).
   - A tabu set shared with `finish_leg`.
   - Next-candidate fallback on failure.
   - **Kill:** zero extra closures on the dev set means retiring it from AUTO; it stays as an LLM tool.
   - **Status (2026-11-30): KILLED (kill criterion fired): extra closures 0; same 3 of 61 nets routed; ilp_repair retired from AUTO (2b5df7f), kept as an LLM tool.** P-D, P-C, the shared tabu and the fallback were implemented (branch phase1-item5-ilp) and measured with the #262 12-call census protocol: the main arm reproduced the #262 census exactly; the branch arm closed every measured sink (legs no_result 13 -> 0, pricing deaths 16 -> 0, 115 offered -> 115 priced) but the candidate legs still do not complete on these states -- the binding constraint is leg completion inside finish_attempt, not selection, pricing or reliability. Merged in b48040a (single worker.py conflict resolved as the union of tabu_skips + timeout_children; three test-isolation resets for the in-process tabu, disclosed in the merge commit); merged-tree suites pytest 446 / standalone 97; mapone AUTO byte-identical vs pre-merge main (sha256 2daa45702d1d...); CI green. Disposition comment on #262. Record: agent-runs/phase1-item5/RESULTS-ITEM5.md.
6. **One plan.** This file becomes `docs/programme-plan.md`. `plan.md` gets a header pointing here.
   - **Status (2026-11-29): DONE** in Phase 0, commit 6fde731.

**Exit:** exam numbers published in this file; UI merged; new engine pinned in a scratch backend with an A/B record; #265 and #269 closed.

---

## Phase 2 — Design Intent v1: land engineered nets as the wizard (4–6 weeks)

**Goal:** the user's first step after the schematic. The plugin asks for fab, stackup and special nets, then writes them where KiCad and the router enforce them.

1. **Rebase `engineered-nets-gui` onto post-Phase-1 main.**
   - It is 136 commits behind; do a dry-run merge first.
   - Re-run its suites: pytest 424 / standalone 112 baseline.
   - Merge behind the `engineered_nets` switch.
2. **Intent JSON v2** (`<project>.ai-router-intent.json`).
   - Versioned schema; migrates the markings sidecar.
   - Sections: fab_profile, stackup_ref, roles, xnets, currents, hv, quiet, rf, thermal_pads, testpoints, placement{anchors, clusters, rooms, separations, decap_assign}, stitch{return, fences}.
3. **KiCad-native writer.** Writes to a working copy and is idempotent. It emits:
   - netclasses with per-layer widths;
   - KiCad 10 tuning profiles and time-domain rules;
   - custom `.kicad_dru` rules (clearance, HV, quiet, 3W);
   - rule areas (keepouts, rooms);
   - groups and locks;
   - component classes;
   - IPC-4761 via protection.
4. **The wizard flow** (it evolves the markings editor):
   1. Fab profile. JLCPCB, PCBWay, OSH Park and generic class 2/3 ship as JSON. It writes the rule minima.
   2. Stackup. Use KiCad's, or offer fab presets if missing. Impedance profiles are solved by `tlcalc` and cross-checked against `tracemaker rules`.
   3. Net-role proposals. Sources: `suggest.py`, engine `tracemaker rules --json`, and an optional LLM proposer (roles and groups only, never values or coordinates). The user confirms each one. This resolves #266 by replacing literal names with roles.
   4. Constraints per role, as forms plus a spreadsheet view (constraint-manager style).
   5. Pre-checks: engine `footprint-check`, courtyard presence, ERC, `.kicad_dru` preflight (#245).
5. **New roles** (schema + form + verification; routing enforcement in later phases):
   - xNet through series R/C;
   - clock/aggressor 3W;
   - Kelvin sense / net tie;
   - switching hot loop;
   - thermal-pad via array;
   - test points / DFT;
   - via-in-pad protection.

**Exit:**
- 5 dev boards round-trip through the wizard.
- `kicad-cli pcb drc` enforces each native constraint type: one planted violation per type is caught.
- Engineered-net verification reports reproduce the branch's functional proof (4 PASS / 3 FAIL / 2 CONDITIONAL fixture).

**Kill:** none — this phase is foundational. If the rebase is unworkable, cherry-pick by module in this order: markings → tlcalc → hvdomains → quietnets → powertree → lengthmatch → rfcheck → GUI.

---

## Phase 3 — Placement (AI Router-owned flow, engine solver behind an adapter) (4–6 weeks)

**Goal:** "Place" from a schematic-updated board, then a human review loop.

1. **The placement flow is AI Router code** (`ai_router/place/`):
   - **Stage 1 of `autoplacement_plan.md`:** clustering, escape moats, the constraint spec. Built from Intent v2 plus the netlist and schematic sheets.
   - **Solver adapter.** The default backend is `tracemaker-place` (`routable --scratch`, K seeds, optional `closure`), fed the constraint spec through `--intent`. The interface is (board, intent, seed, budget) → placed board + report.
   - **Stage 4 selection gate:** the #42 placement audit (unparked) plus a routing probe (fast engine route) plus kicad-cli DRC. Candidates are ranked lexicographically, as in the autoplacement plan.
   - **Benchmark:** the re-placement protocol of `autoplacement_plan.md` §5 (human vs unclustered vs full) on dev/train boards only.
2. **Review panel (S3):**
   - findings with Locate;
   - a heatmap (RUDY / escape / walled) on a temporary layer;
   - "lock what I like" → "re-place unlocked" (engine `refine` / `eco`);
   - Apply writes only after confirmation, never to the open board directly.
3. **Backend:** a `/api/place` job type in the web UI, with the same job/ledger/report machinery.

**Exit:**
- On the dev set, intent-aware placement reaches ≥ 0.9× the human placement's clean pass after AUTO routing.
- 0 placement DRC faults.
- Intent constraints satisfied: decap distance, cluster radius, separations.

**Kill / pivot:**
- If the engine placer behind the adapter misses the exit after two tuning rounds, start `autoplacement_plan.md` A1 (the Python reference SA) as an AI Router-native backend behind the same adapter, judged by the same benchmark.
- C++ acceleration (A2) only if A1 wins.

---

## Phase 4 — Routing to completion (ongoing; AI Router strategy, engine primitives)

1. **Finisher strategy stays in the AI Router.** Portfolio, gate, best-so-far and acceptance keys are unchanged.
2. **Engine-finisher A/B** (P1 from the review):
   - Python `finish_leg` / `long_finish` / `ilp` vs engine `--route-open-only` + `--finish-rip-walls` + `--reroute-window`, called by the AI Router.
   - Keep whichever wins per stage. The loser stays as fallback.
3. If the Python finisher is kept for any stage:
   - **P2.2** (top-K cut-sets, probed pricing, label-cap measurement);
   - **P2.4** (45° staircase collapse);
   - the **windowed negotiated reroute** (P2.3) built on the A* kernel's new `extra_cost` entry point with its own identity battery.
   
   Otherwise P2.3 is requested from TraceMaker (T3) and called through `--reroute-window`.
4. **Engineered-net routing order:** marked nets first, pairs via `--pair-negotiate`, length/delay tuning (`cmd_meander` vs engine tuning A/B; keep the winner).
5. **Determinism labels:**
   - every wall-clock timeout marks a run non-deterministic (#269 follow-up);
   - adopt the engine's deterministic gate protocol for engine A/Bs.

**Exit:** dev-set completion and clean pass improve on the Phase 1 exam baseline at equal wall time, without regression on the 7-board set.

---

## Phase 5 — Production finishing: pours, stitching, power, RF (4–6 weeks)

1. **Pour toolkit A/B.**
   - AI Router stitch/heal/fix_violations/skeleton vs engine `--pour` / `--stitch-vias` / refill repair, both driven by the AI Router.
   - Measures: split pours, starved thermals, stranded pads, routing-caused DRC.
   - The AI Router keeps its toolkit as primary unless the engine wins on all three.
2. **New finishing features** (AI Router decides; geometry via whichever side measured better):
   - RF via fences (rfcheck treatment generalised);
   - thermal via arrays under exposed pads;
   - return-path stitching from intent (`--stitch-return`);
   - pair-transition stitching (engine, already built);
   - teardrops (KiCad-native zones, preserved through every stage);
   - power widening from WCCA targets (`power_widen`, or engine `--widen-net`).
3. **Re-gate after every pass** (existing machinery).

**Exit:** the dev set ends with 0 split pour nets and no added starved thermals, and every finishing pass is gate-proven nothing-worse.

---

## Phase 6 — Sign-off & release (3–4 weeks)

1. **DFM module** (`ai_router/signoff/`): checks beyond KiCad DRC, per fab profile:
   - acid-trap angle;
   - copper slivers;
   - drill aspect ratio;
   - copper balance;
   - via-in-pad vs IPC-4761;
   - silk to pad.
2. **DC IR-drop report:** a scipy.sparse resistive mesh over power/ground copper, loads from WCCA. Report only, plus feedback of widening targets.
3. **Release package via kicad-cli:**
   - Gerber X2, drill + map;
   - IPC-2581, ODB++, IPC-D-356;
   - position, BOM, STEP;
   - fab/assembly PDF and stackup table;
   - all in one versioned folder.
4. **One HTML sign-off report:** DRC, DFM, engineered nets, IR drop, test coverage, provenance (plugin version, engine sha, intent hash). Viewable in the web UI.

**Exit:** 5 dev boards produce release folders that a fab's online DFM accepts with no tool-attributable errors.

---

## Phase 7 — KiCad 11 readiness (start no later than Phase 4; done before KiCad 11 GA, expected ~Feb 2027)

- The UI becomes an IPC-API plugin (kicad-python).
- **Headless backend work:** KiCad 11's kicad-cli headless IPC and exports, plus engine file I/O, for anything `worker.py` does with SWIG today.
- **Inventory first:** list every `pcbnew` call in `worker.py`, `pipeline.py` and `dialog.py`; classify each as port / delegate to the engine / delegate to kicad-cli / retire.

**Exit:** S1–S6 run on a KiCad 11 RC with no `import pcbnew`.

---

## Parallel (non-blocking)
- **Native kernel distribution** for desktop PCM installs (P2.7b open question).
- **Windows native verification pass** for each release (owner).
- **External scoreboard:** reuse TraceMaker's `pcbworld_d3`, with a sha cross-check against the held-out set.

## Tracking
Each phase gets one GitHub milestone. Items are issues. Status lives in this file, updated in the same commit that changes it.
