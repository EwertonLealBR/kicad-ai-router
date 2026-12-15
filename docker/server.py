#!/usr/bin/env python3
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

"""AI Router backend service: job API + config web page + TraceMaker manager.
Stdlib only. Data dir (env AIR_DATA_DIR, default /data):
  config/config.json  tracemaker/<ver>/...  runs/<jobid>/  selftest/baselines.json
"""
import base64, binascii, hashlib, io, ipaddress, json, os, re, secrets, shutil, signal, socket, subprocess
import sys, tarfile, tempfile, threading, time, urllib.request, uuid, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

BACKEND_VERSION = '1.12.5'
SCHEMA_VERSION = 1
DATA = os.environ.get('AIR_DATA_DIR', '/data')
PORT = int(os.environ.get('AIR_PORT', '8731'))
HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, 'web')  # Phase 2 (backend-ui): the new UI's static tree
_STATIC_MIME = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
                '.js': 'text/javascript; charset=utf-8', '.svg': 'image/svg+xml',
                '.md': 'text/plain; charset=utf-8', '.txt': 'text/plain; charset=utf-8',
                '.json': 'application/json', '.png': 'image/png', '.ico': 'image/x-icon'}
# (#311): per-route request-body caps, enforced from the headers
# before a single body byte is read (see Handler._body). Every
# JSON route takes a small object -- credentials, config, user
# records -- so the default cap is KB-sized; only POST /api/runs
# takes a board, and do_POST runs _guard (auth + role) before
# _json_body there, so the one large cap is never reachable
# unauthenticated. The old single 200 MB cap let an
# unauthenticated client make the server buffer up to 200 MB per
# connection on /auth/login alone.
BODY_CAP_SMALL = 64 * 1024           # /auth/*, /login, the JSON API
BODY_CAP_RUNS = 64 * 1024 * 1024     # POST /api/runs only
# RUNS sizing: the largest board ever submitted to the production
# backend is 10,113,374 bytes (~13.5 MB once base64-wrapped in
# the request JSON, with .kicad_pro/.dru sidecars beside it);
# 64 MiB is ~4.7x that wire size -- raw boards to roughly 48 MB
# still fit.
_lock = threading.Lock()
_STARTED_AT = time.time()
_WORKERS = 0

# Phase 1 (backend-ui): user accounts / sessions / audit live in
# docker/auth.py (stdlib only). Load it as a sibling module; the
# path-based fallback covers test loaders that exec this file with
# docker/ off sys.path.
try:
    import auth as _auth_mod
except ImportError:
    import importlib.machinery as _ilm, importlib.util as _ilu
    _ld = _ilm.SourceFileLoader('air_auth', os.path.join(HERE, 'auth.py'))
    _sp = _ilu.spec_from_loader('air_auth', _ld)
    _auth_mod = _ilu.module_from_spec(_sp); _ld.exec_module(_auth_mod)

# (refs #313 review): the privilege drop is shared with the
# entrypoint via docker/privdrop.py -- the recovery CLI below
# drops through it before touching /data. Same load pattern
# as auth.py above.
try:
    import privdrop as _privdrop
except ImportError:
    import importlib.machinery as _ilm_p, importlib.util as _ilu_p
    _ldp = _ilm_p.SourceFileLoader('air_privdrop', os.path.join(HERE, 'privdrop.py'))
    _spp = _ilu_p.spec_from_loader('air_privdrop', _ldp)
    _privdrop = _ilu_p.module_from_spec(_spp); _ldp.exec_module(_privdrop)

_auth = None
def auth_store():
    global _auth
    if _auth is None: _auth = _auth_mod.Auth(DATA)
    return _auth

_KC_VERSION = None
def _kicad_cli_version():
    # v1.11.5 (#126, also L12): /health used to shell out to
    # kicad-cli --version on EVERY request. Probe once, cache for
    # the process lifetime (warmed at startup in main()).
    global _KC_VERSION
    if _KC_VERSION is None:
        try: _KC_VERSION = subprocess.run(['kicad-cli', '--version'], capture_output=True, text=True, timeout=30).stdout.strip()
        except Exception: _KC_VERSION = ''
    return _KC_VERSION

def _atomic_write(path, data_bytes, mode=0o644):
    # (#313): the temp file used to be path + '.tmp-<pid>' -- one
    # name per PROCESS, so two threads writing the same path in
    # this server collided on it: interleaved writes into one
    # file, and os.replace stealing the name from under the other
    # writer (its replace then raised, or worse, published a
    # mixed file). mkstemp in the target directory gives every
    # call its own temp file on the same filesystem, so the
    # replace stays atomic and writers can never mix.
    # (refs #313 review): mkstemp creates the temp file 0600,
    # which silently made EVERY target owner-only (status.json,
    # preview metadata and baselines were 0644 under the umask
    # before #313). The mode is now explicit per target class:
    # 0644 by default; secret-bearing files pass 0600 --
    # config.json (auth token + LLM key) via save_config.
    # users.json never flows through here: auth.py's
    # _save_users has its own writer and pins 0600 itself.
    # fchmod is POSIX-only; elsewhere the platform default
    # stands (the backend is Linux-only regardless).
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or '.', prefix=os.path.basename(path) + '.tmp-')
    try:
        if hasattr(os, 'fchmod'): os.fchmod(fd, mode)
        with os.fdopen(fd, 'wb') as f: f.write(data_bytes)
        os.replace(tmp, path)
    except BaseException:
        try: os.unlink(tmp)
        except OSError: pass
        raise

def cfg_path(): return os.path.join(DATA, 'config', 'config.json')

# (#286): the cache is a single (key, cfg) pair stored with ONE
# assignment -- writing key and cfg in two statements let a
# concurrent load_config() observe the new key with the old cfg
# and serve stale config as current.
_cfg_cache = {'pair': None}

def _cache_store(cfg):
    try:
        st = os.stat(cfg_path()); key = (st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    _cfg_cache['pair'] = (key, json.loads(json.dumps(cfg)))

# (#286): one lock for every config read-modify-write sequence
# (POST /api/config, /api/token/rotate, /api/tracemaker/select)
# so two concurrent saves cannot clobber each other.
_cfg_rmw_lock = threading.Lock()

def default_config():
    return {'schema_version': SCHEMA_VERSION,
            'auth_token': secrets.token_hex(24),
            'allowed_hosts': [],
            'llm': {'endpoint': 'http://127.0.0.1:8080/v1', 'model': 'local-model', 'api_key': ''},
            'routing': {'mode': 'auto', 'max_passes': 4, 'work': 40000000,
                        'no_tracks_on': 'In1.Cu', 'strip_existing': True,
                        'time_limit_s': 0,  # #61: best-so-far deadline for a run, seconds; 0 = no limit
                        'finish_rip_walls': False, 'pair_negotiate': False},  # Phase 1 item 3 Step 2: the opt-in engine flags, off by default (see ai_router/config.py)
            'max_concurrent_jobs': 1,
            'max_queued_per_worker': 32,  # (#313): pending-queue cap per worker (see _pending_cap)
            'selftest_tolerance': {'unconnected': 2, 'split_nets': 0},
            'tracemaker': {'url': os.environ.get('TRACEMAKER_URL', ''), 'selected_version': '', 'sha256': {}},
            'retention': {'keep_runs': 200},
            # Phase 1 (backend-ui): legacy_token_login None = auto
            # (on while no users exist, off once the first user is
            # created); an explicit True is likewise ignored once
            # accounts exist (retired, #310); cookie_secure and
            # trust_proxy drive the session cookie's Secure flag.
            'auth': {'legacy_token_login': None, 'cookie_secure': False, 'trust_proxy': False},
            # Phase 2 (backend-ui): the legacy single-file page stays
            # reachable at /legacy while this is true (the default
            # for this release); the new UI is served at /.
            'ui': {'legacy_page': True}}

def load_config():
    # S5 (backend-ui P0): _host_ok/_authed call this on EVERY request
    # and used to re-read + re-parse config.json from disk each time.
    # Cache keyed on the file's (mtime_ns, size): save_config refreshes
    # it, an external write changes the key and is picked up on the
    # next call. Callers get a private copy (json round-trip), the old
    # fresh-parse semantics -- mutating a result never corrupts the
    # cached config.
    p = cfg_path()
    try:
        st = os.stat(p); key = (st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    pair = _cfg_cache.get('pair')
    if key is not None and pair is not None and pair[0] == key:
        return json.loads(json.dumps(pair[1]))
    cfg = _load_config_uncached()
    _cache_store(cfg)
    return cfg

def _load_config_uncached():
    p = cfg_path()
    if not os.path.exists(p):
        cfg = default_config()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        save_config(cfg)
        return cfg
    with open(p) as f: cfg = json.load(f)
    if cfg.get('schema_version') != SCHEMA_VERSION:
        shutil.copy(p, p + '.bak-%s' % time.strftime('%Y%m%d-%H%M%S'))
        base = default_config()
        for k, v in base.items():
            if k not in cfg: cfg[k] = v
        cfg['schema_version'] = SCHEMA_VERSION
        save_config(cfg)
    # (#196): #180 recalibrated the default work budget 20M ->
    # 40M in default_config, but a config persisted by a pre-#180
    # server carries the old default inside its routing dict and
    # the schema migration above only fills MISSING top-level
    # keys -- upgraded backends kept starving Nomad-class boards.
    # Migrate the exact old default value only; any other
    # operator-set value is untouched.
    _routing = cfg.get('routing')
    if isinstance(_routing, dict) and _routing.get('work') == 20000000:
        _routing['work'] = 40000000
        save_config(cfg)
    return cfg

def save_config(cfg):
    # config.json holds the auth token and the LLM key: 0600.
    _atomic_write(cfg_path(), json.dumps(cfg, indent=1).encode(), 0o600)
    _cache_store(cfg)

def _tok_eq(given, expected):
    # S4 (backend-ui P0): compare as BYTES -- secrets.compare_digest
    # on str raises TypeError for non-ASCII input, which turned a bad
    # /login token into a 500 instead of a 401.
    if not isinstance(given, str) or not isinstance(expected, str): return False
    return secrets.compare_digest(given.encode('utf-8'), expected.encode('utf-8'))

def local_ips():
    ips = {'127.0.0.1', '::1', 'localhost'}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ips.add(info[4][0])
    except Exception: pass
    return ips

# ------------------------------------------------------------- tracemaker
def tm_root(): return os.path.join(DATA, 'tracemaker')

def tm_selected_sha256(cfg):
    # v1.12.2 (#170): the installed engine archive's sha256 for the
    # selected version -- the version STRING stays 0.12.1 across
    # engine generations, so the hash (and PROVENANCE.txt below)
    # is what identifies the actual engine build.
    sel = cfg.get('tracemaker', {}).get('selected_version', '')
    return (cfg.get('tracemaker', {}).get('sha256', {}) or {}).get(sel, '')

def tm_pinned_sha():
    # v1.12.2 (#173): the Dockerfile-pinned engine archive sha256.
    # The adopted build still reports the "0.12.1" version string,
    # so the pin is the ARCHIVE HASH: the one build the image
    # trusts by construction, installable in-band even when a
    # different build of the same version is already recorded.
    return os.environ.get('TRACEMAKER_PINNED_SHA256', '').strip().lower()

def tm_pinned_install_missing(cfg):
    # True when a pinned build is configured but no installed
    # version's recorded archive sha matches it -- the bootstrap
    # must (re)install in that state, not only on an empty volume:
    # an existing volume can hold a DIFFERENT build that merely
    # reports the same version string.
    pin = tm_pinned_sha()
    if not pin: return False
    known = (cfg.get('tracemaker') or {}).get('sha256') or {}
    # (#192): over the hashes of ACTUALLY INSTALLED versions --
    # the recorded map alone reads a deleted install dir (with
    # another version still present) as 'installed' forever.
    return pin not in {known.get(v) for v in tm_versions()}

def tm_bootstrap_url(cfg):
    # (#192): when the PINNED install is missing, the deployment's
    # TRACEMAKER_URL is the release's intent and wins over the URL
    # the previous release stored -- the stored-first order
    # re-downloaded the old engine on every restart of an upgraded
    # volume (its recorded sha still matched, so TOFU passed) and
    # the pinned build was never installed. With no pin missing,
    # the stored URL (an operator's config-page choice) stays
    # authoritative.
    if tm_pinned_install_missing(cfg):
        return os.environ.get('TRACEMAKER_URL', '') or cfg.get('tracemaker', {}).get('url', '')
    return cfg.get('tracemaker', {}).get('url', '') or os.environ.get('TRACEMAKER_URL', '')

def tm_provenance_for(version):
    if not version: return ''
    try:
        with open(os.path.join(DATA, 'tracemaker', version, 'PROVENANCE.txt')) as f:
            return f.read().strip()[:400]
    except Exception:
        return ''

def tm_provenance(cfg):
    # v1.12.2 (#170): the engine tree's PROVENANCE.txt (repo / tag /
    # commit lines), when the installed archive carried one.
    return tm_provenance_for(cfg.get('tracemaker', {}).get('selected_version', ''))

def tm_versions():
    out = []
    root = tm_root()
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            exe = os.path.join(root, name, 'bin', 'tracemaker')
            if os.path.isfile(exe):
                out.append(name)
    return out

def tm_exe(version):
    return os.path.join(tm_root(), version, 'bin', 'tracemaker')

_TM_FLAG_CACHE = {}  # exe path -> (mtime_ns, size, support dict | None)
def tm_flag_support(cfg):
    # Phase 1 item 3 Step 2 (hold round): does the SELECTED engine
    # support the opt-in flags (--finish-rip-walls /
    # --pair-negotiate)? Probed from the binary's own `route
    # --help` -- both engine generations report version 0.12.1, so
    # the version string cannot tell them apart, and the
    # phase-2-end binary REJECTS an unknown flag with exit 2 (no
    # board written). Mirrors ai_router.engine_run's
    # engine_flag_support (the pipeline's run-time gate); this
    # local copy exists because the server is stdlib-only, and it
    # caches by (mtime, size) because /health is polled. Returns
    # None when there is nothing to probe (no engine selected or
    # installed) or the probe fails -- the UIs leave the
    # checkboxes enabled then and the run-time gate decides.
    sel = cfg.get('tracemaker', {}).get('selected_version', '')
    if not sel: return None
    exe = tm_exe(sel)
    if not os.path.isfile(exe): return None
    try:
        st = os.stat(exe); key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    hit = _TM_FLAG_CACHE.get(exe)
    if hit and hit[0] == key[0] and hit[1] == key[1]: return hit[2]
    support = None
    try:
        p = subprocess.run([exe, 'route', '--help'], capture_output=True, text=True, timeout=30)
        out = (p.stdout or '') + (p.stderr or '')
        if out:
            support = {'finish_rip_walls': '--finish-rip-walls' in out,
                       'pair_negotiate': '--pair-negotiate' in out}
    except Exception:
        support = None
    _TM_FLAG_CACHE[exe] = (key[0], key[1], support)
    return support

def tm_smoke(exe):
    p = subprocess.run([exe, 'version'], capture_output=True, text=True, timeout=60)
    m = re.search(r'(\d+\.\d+\.\d+)', p.stdout + p.stderr)
    if p.returncode != 0 or not m: raise RuntimeError('tracemaker version failed: %s' % (p.stdout + p.stderr)[:200])
    return m.group(1)

def tm_install_from_archive(archive_path, sha, expected=None):
    staging = os.path.join(tm_root(), '.staging-%s' % uuid.uuid4().hex[:8])
    os.makedirs(staging)
    try:
        if zipfile.is_zipfile(archive_path):
            with zipfile.ZipFile(archive_path) as z: z.extractall(staging)
        else:
            with tarfile.open(archive_path) as t: t.extractall(staging, filter='data')  # v1.8.2 (#19): no ../ or link escapes
        exe = None
        for dirpath, _dirs, files in os.walk(staging):
            if 'tracemaker' in files and os.path.basename(dirpath) == 'bin':
                exe = os.path.join(dirpath, 'tracemaker'); break
        if not exe: raise RuntimeError('archive contains no bin/tracemaker')
        os.chmod(exe, 0o755)
        version = tm_smoke(exe)
        # v1.10.1 (#44): the binary must agree with the layout version
        # that the pre-install TOFU check used -- before, the version
        # came from attacker-controlled file names for the check but
        # from the binary for the install, and the install (which
        # executes the binary and replaces the trusted tree) happened
        # BEFORE the hash comparison for the reported version.
        if expected and version != expected:
            raise RuntimeError('archive layout version %s != binary version %s -- refused before install' % (expected, version))
        root_dir = os.path.dirname(os.path.dirname(exe))
        dest = os.path.join(tm_root(), version)
        # v1.10.1 (#44): never delete the trusted install -- move it
        # aside for rollback; the new tree takes its place only after
        # every check above has passed.
        if os.path.exists(dest):
            bak = dest + '.bak-' + time.strftime('%Y%m%d-%H%M%S')
            shutil.move(dest, bak)
        shutil.move(root_dir, dest)
        return version
    finally:
        shutil.rmtree(staging, ignore_errors=True)

def tm_archive_version(archive_path):
    # v1.8.2 (#19): the version from the archive LAYOUT (the release
    # tarballs unpack to tracemaker-<x.y.z>-<platform>/bin/tracemaker),
    # readable WITHOUT executing anything in the archive.
    try:
        if zipfile.is_zipfile(archive_path):
            with zipfile.ZipFile(archive_path) as z: names = z.namelist()
        else:
            with tarfile.open(archive_path) as t: names = t.getnames()
    except Exception:
        return None
    for n in names:
        m = re.search(r'(\d+\.\d+\.\d+)', n)
        if m and 'tracemaker' in n: return m.group(1)
    return None

def tm_update(url):
    if not url: raise RuntimeError('no TraceMaker URL configured')
    tmp = os.path.join(tm_root(), '.download-%s' % uuid.uuid4().hex[:8])
    if url.startswith('file://'):
        shutil.copy(urlparse(url).path, tmp)
    elif url.startswith('/'):
        shutil.copy(url, tmp)
    else:
        req = urllib.request.Request(url, headers={'User-Agent': 'ai-router-backend/1.0'})
        with urllib.request.urlopen(req, timeout=600) as r, open(tmp, 'wb') as f:
            shutil.copyfileobj(r, f)
    try:
        sha = hashlib.sha256(open(tmp, 'rb').read()).hexdigest()
        # v1.8.2 (#19): the TOFU comparison happens BEFORE the archive
        # is extracted, executed or installed. Before, tm_install ran
        # the downloaded binary (version smoke) and replaced the
        # trusted install first, and the mismatch error came after --
        # with no rollback. First use of a NEW version remains TOFU
        # by definition; a KNOWN version with a different hash is
        # refused here, untouched.
        ver_hint = tm_archive_version(tmp)
        if not ver_hint: raise RuntimeError('archive layout names no TraceMaker version -- refused (TOFU: the version must be readable from the layout, without executing the archive)')  # v1.10.1 (#44)
        # v1.12.2 (#173): the Dockerfile-pinned archive is trusted by
        # construction -- a pinned build that shares a version string
        # with the recorded build REPLACES it (the recorded sha is
        # migrated below); every other mismatch stays refused.
        _pinned = bool(tm_pinned_sha()) and sha == tm_pinned_sha()
        known0 = (load_config().get('tracemaker') or {}).get('sha256') or {}
        if ver_hint and ver_hint in known0 and known0[ver_hint] != sha and not _pinned:
            raise RuntimeError('TOFU mismatch for %s: recorded %s, downloaded %s -- refused before install' % (ver_hint, known0[ver_hint][:12], sha[:12]))
        version = tm_install_from_archive(tmp, sha, ver_hint)
        with _lock:
            cfg = load_config()
            known = cfg.setdefault('tracemaker', {}).setdefault('sha256', {})
            if version in known and known[version] != sha and not _pinned:
                raise RuntimeError('TOFU mismatch for %s: recorded %s, downloaded %s' % (version, known[version][:12], sha[:12]))
            known[version] = sha
            # (#192): a pinned install is the image's chosen engine
            # -- select it even when an older version is currently
            # selected, or the server keeps running the old tree.
            if _pinned or not cfg['tracemaker'].get('selected_version'): cfg['tracemaker']['selected_version'] = version
            cfg['tracemaker']['url'] = url
            save_config(cfg)
        return {'version': version, 'sha256': sha}
    finally:
        if os.path.exists(tmp): os.remove(tmp)

# ------------------------------------------------------------- jobs
import queue
_jobs = {}          # id -> dict (status record)
_jobs_lock = threading.Lock()  # v1.9 (M12): _jobs is shared by the HTTP threads, the worker threads and the retention pruner; unsynchronized iteration during a concurrent insert/pop raised RuntimeError under the 16-job grid load

def _jobs_snapshot():
    with _jobs_lock: return list(_jobs.values())
_job_queue = queue.Queue()
_procs = {}         # id -> Popen

def runs_root(): return os.path.join(DATA, 'runs')

def job_dir(jid): return os.path.join(runs_root(), jid)

def _write_status(jid):
    rec = _jobs.get(jid)
    if rec:
        _atomic_write(os.path.join(job_dir(jid), 'status.json'), json.dumps(rec, indent=1).encode())

def _load_existing_jobs():
    root = runs_root(); os.makedirs(root, exist_ok=True)
    for name in os.listdir(root):
        sp = os.path.join(root, name, 'status.json')
        if os.path.isfile(sp):
            try:
                rec = json.load(open(sp))
                if rec.get('status') in ('queued', 'running'):
                    rec['status'] = 'interrupted'
                _jobs[name] = rec
            except Exception: pass

def _prune_retention():
    keep = load_config().get('retention', {}).get('keep_runs', 200)  # v1.9 (L11): fallback was 20 -- the value that silently pruned grid runs in Nov 2026; match the config-template default
    with _jobs_lock:
        done = sorted((r for r in _jobs.values() if r.get('status') in ('done', 'error', 'cancelled', 'interrupted')),
                      key=lambda r: r.get('created', ''))
    for rec in done[:max(0, len(done) - keep)]:
        shutil.rmtree(job_dir(rec['id']), ignore_errors=True)
        with _jobs_lock: _jobs.pop(rec['id'], None)

def _oom_kill_count():
    # (#311): the oom_kill count of this process's own cgroup
    # (cgroup v2 memory.events), or None where unavailable. The
    # same probe as ai_router/oom_probe.py, carried locally: the
    # server runs standalone from docker/, before the plugin
    # tree is located, so it cannot import the shared module.
    try:
        own = None
        with open('/proc/self/cgroup') as f:
            for line in f:
                parts = line.strip().split(':', 2)
                if len(parts) == 3 and parts[0] == '0':
                    own = parts[2]
                    break
        if own is None:
            return None
        path = '/sys/fs/cgroup' + ('' if own == '/' else own) + '/memory.events'
        with open(path) as f:
            for line in f:
                kv = line.split()
                if len(kv) == 2 and kv[0] == 'oom_kill':
                    return int(kv[1])
    except Exception:
        return None
    return None


def _runner_exit_error(returncode, oom_baseline=None):
    # (#311): a runner that died by SIGKILL under the container
    # memory limit was OOM-killed -- but the package also sends
    # SIGKILL itself, so the job's error names out-of-memory
    # only when the cgroup oom_kill counter rose across the job
    # (oom_baseline is captured at spawn); otherwise the death
    # is "likely out of memory". -9 is a literal: signal.SIGKILL
    # does not exist on Windows.
    if returncode == -9:
        now = _oom_kill_count()
        if oom_baseline is not None and now is not None and now > oom_baseline:
            return 'runner killed by SIGKILL (out of memory: the job exceeded the container memory limit)'
        return 'runner killed by SIGKILL (likely out of memory)'
    return 'runner exited %d without a result' % returncode

def _worker_loop():
    while True:
        jid = _job_queue.get()
        # (#313): the per-job body runs under try/except/finally.
        # An exception in it (a job dir deleted under the worker,
        # a failed spawn, a retention error) used to propagate
        # out of the loop and silently kill the worker thread,
        # stranding every later job in 'queued'. Now the failing
        # job is marked error with the reason, task_done always
        # runs, and the thread serves the next job.
        rec = None
        try:
            rec = _jobs.get(jid)
            if not rec:
                continue
            # (#297 residual): the cancelled check lives INSIDE the
            # same critical section that marks the job running. An
            # outside check raced the cancel handler: the handler
            # flipped a queued job to 'cancelled' (no process to kill
            # yet, 200 returned), the worker then overwrote it with
            # 'running', the post-Popen re-check saw 'running' and
            # killed nothing, and the run finished 'done'.
            with _jobs_lock:
                if rec.get('status') == 'cancelled':
                    continue
                rec['status'] = 'running'; rec['started'] = time.strftime('%Y-%m-%d %H:%M:%S')
            _write_status(jid)
            jd = job_dir(jid)
            logf = open(os.path.join(jd, 'job.log'), 'ab')
            _oom_base = _oom_kill_count()  # (#311): OOM-confirmation baseline for _runner_exit_error below
            proc = subprocess.Popen(['python3', os.path.join(HERE, 'run_job.py'), '--data', DATA, '--job-dir', jd],
                                    stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
            # (#311): make the job tree the cgroup OOM killer's
            # preferred victim. Demonstrated on a scratch backend at
            # a 384 MiB limit: without this the kernel killed the
            # SERVER (container OOMKilled, exit 137) and every job
            # with it. The runner and everything it spawns inherit
            # the raised score; the server keeps its own.
            try:
                with open('/proc/%d/oom_score_adj' % proc.pid, 'w') as _of: _of.write('500')
            except Exception: pass
            # (#297): process registration and the cancel flag move
            # under the same lock the cancel handler takes. A cancel
            # that landed while Popen was starting found no process to
            # kill and was then overwritten by the run's own status
            # writes; re-check for it here and kill the process now.
            with _jobs_lock:
                _procs[jid] = proc
                _pending_cancel = rec.get('status') == 'cancelled'
            if _pending_cancel:
                try: os.killpg(os.getpgid(proc.pid), 15)
                except Exception: pass
            proc.wait(); logf.close()
            with _jobs_lock: _procs.pop(jid, None)
            # run_job.py writes the terminal status into status.json; adopt it
            try:
                final = json.load(open(os.path.join(jd, 'status.json')))
                # (#297): a finished job never overwrites a 'cancelled'
                # status -- the runner's 'done' is adopted only when no
                # cancel is on record.
                if final.get('status') in ('done', 'error') and rec.get('status') != 'cancelled': rec.update(final)
                elif rec.get('status') != 'cancelled': rec['status'] = 'error'; rec['error'] = _runner_exit_error(proc.returncode, _oom_base)
            except Exception:
                if rec.get('status') != 'cancelled': rec['status'] = 'error'; rec['error'] = 'runner produced no status'
            rec['finished'] = time.strftime('%Y-%m-%d %H:%M:%S'); _write_status(jid)
            _prune_retention()
        except Exception as e:
            # A job that already reached a terminal state keeps
            # it (a retention failure after a completed run must
            # not overwrite the run's own outcome), and a cancelled
            # job stays cancelled; anything else is this job's
            # failure, recorded with its reason.
            if rec is not None and rec.get('status') not in ('done', 'error', 'cancelled', 'interrupted'):
                with _jobs_lock:
                    rec['status'] = 'error'
                    rec['error'] = ('worker failed: %s: %s' % (type(e).__name__, e))[:300]
                rec['finished'] = time.strftime('%Y-%m-%d %H:%M:%S')
                try: _write_status(jid)
                except Exception: pass
        finally:
            _job_queue.task_done()

class _QueueFull(Exception):
    # (#313): the pending-job queue is at its configured cap;
    # the submission handlers map it to 429 + Retry-After.
    pass

_QUEUED_PER_WORKER_DEFAULT = 32  # fallback for a config.json written before the key existed
_QUEUE_RETRY_AFTER_S = 5

def _pending_cap():
    # (#313): how many jobs may sit pending (queued, not yet
    # running) before submissions are refused with 429.
    # Configured per worker -- config max_queued_per_worker
    # (default 32) times the worker count -- so the cap scales
    # with max_concurrent_jobs exactly the way the memory limit
    # does. 32 per worker queues two of the 16-job grid batches
    # this server has carried, per worker, while still bounding
    # the job dirs and the jobs table a submission flood can
    # grow.
    cfg = load_config()
    workers = _WORKERS or max(1, min(64, int(cfg.get('max_concurrent_jobs', 1))))
    try: per = int(cfg.get('max_queued_per_worker', _QUEUED_PER_WORKER_DEFAULT))
    except (TypeError, ValueError): per = _QUEUED_PER_WORKER_DEFAULT
    return max(1, per) * workers

def _raise_if_queue_full():
    cap = _pending_cap()
    if _job_queue.qsize() >= cap:
        raise _QueueFull('job queue is full: %d jobs pending (cap %d); try again later' % (_job_queue.qsize(), cap))

def submit_job(board_bytes, pro_bytes, board_name, overrides, kind='route', dru_bytes=None):
    digest = hashlib.sha256(board_bytes + json.dumps(overrides or {}, sort_keys=True).encode()).hexdigest()
    with _jobs_lock:
        for rec in _jobs.values():
            if rec.get('digest') == digest and rec.get('status') in ('queued', 'running') and rec.get('kind') == kind:
                return rec['id'], True
    _raise_if_queue_full()
    jid = uuid.uuid4().hex
    jd = job_dir(jid); os.makedirs(jd)
    with open(os.path.join(jd, 'input.kicad_pcb'), 'wb') as f: f.write(board_bytes)
    if pro_bytes:
        with open(os.path.join(jd, 'input.kicad_pro'), 'wb') as f: f.write(pro_bytes)
    if dru_bytes:
        with open(os.path.join(jd, 'input.kicad_dru'), 'wb') as f: f.write(dru_bytes)
    rec = {'id': jid, 'kind': kind, 'status': 'queued', 'board_name': board_name,
           'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'digest': digest,
           'overrides': overrides or {}}
    with _jobs_lock:
        # Re-check under the lock, with the insert and the put
        # in the same critical section: the early check above
        # keeps a refused submission from writing its board
        # files; this one makes the cap exact under concurrent
        # submissions (and removes the job dir it created).
        try: _raise_if_queue_full()
        except _QueueFull:
            shutil.rmtree(jd, ignore_errors=True)
            raise
        _jobs[jid] = rec
        _job_queue.put(jid)
    _write_status(jid)
    return jid, False

# ------------------------------------------------------------- job preview (Phase 3)
# (#288): preview renders serialize PER JOB, not globally -- one
# 60 s kicad-cli render used to block every other board's preview
# behind a single lock.
_preview_locks = {}
_preview_locks_guard = threading.Lock()

def _preview_lock_for(jd):
    with _preview_locks_guard:
        lk = _preview_locks.get(jd)
        if lk is None:
            lk = threading.Lock(); _preview_locks[jd] = lk
        return lk
# (#313): the per-job locks above serialize renders of ONE
# board, but N boards still meant N concurrent 60 s kicad-cli
# renders -- a preview poll storm could starve the job workers
# of CPU. A global semaphore bounds concurrent renders
# server-wide (the compose service is limited to 3 CPUs; two
# renders leave room for the server and a running job), and a
# failed render is negatively cached for a short TTL so
# repeated polls of a broken board return the recorded failure
# instead of re-rendering on every request.
_PREVIEW_MAX_CONCURRENT_RENDERS = 2
_preview_render_sem = threading.BoundedSemaphore(_PREVIEW_MAX_CONCURRENT_RENDERS)
_PREVIEW_NEG_TTL_S = 30
# (refs #313 review): a preview request may not queue behind
# two 60 s renders indefinitely -- if no render slot frees
# within this bound the answer is 503, not a hung request
# thread. A busy answer is NOT negatively cached: the next
# poll may find a free slot.
_PREVIEW_ACQUIRE_TIMEOUT_S = 10
_preview_neg = {}            # job dir -> (expires_monotonic, source key, status, error)
_preview_neg_lock = threading.Lock()

def _preview_neg_get(jd, key):
    with _preview_neg_lock: ent = _preview_neg.get(jd)
    if ent is not None and ent[1] == key and time.monotonic() < ent[0]:
        return (ent[2], ent[3])
    return None

def _preview_neg_put(jd, key, err):
    with _preview_neg_lock:
        _preview_neg[jd] = (time.monotonic() + _PREVIEW_NEG_TTL_S, key, err[0], err[1])

def _preview_neg_clear(jd):
    with _preview_neg_lock: _preview_neg.pop(jd, None)

_PREVIEW_LAYERS = 'F.Cu,In1.Cu,In2.Cu,In3.Cu,In4.Cu,In5.Cu,In6.Cu,B.Cu,F.SilkS,B.SilkS,Edge.Cuts'

def _render_board_svg(board_path, out_path):
    # Phase 3 (backend-ui): the board preview is rendered by
    # kicad-cli (a separate program, already in the image) -- the
    # board file is never parsed in-process. Raises on failure;
    # the caller answers 500 and caches nothing.
    r = subprocess.run(['kicad-cli', 'pcb', 'export', 'svg', '--mode-single',
                        '--page-size-mode', '2', '--layers', _PREVIEW_LAYERS,
                        '--output', out_path, board_path],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0 or not os.path.isfile(out_path):
        raise RuntimeError('kicad-cli svg export failed: %s' % ((r.stderr or r.stdout or 'rc=%d' % r.returncode).strip()[:200]))

def _preview_svg_bytes(jd):
    # -> (svg_bytes, None) or (None, (status, error)). The result
    # board wins over the input board; the render is cached in the
    # job dir, invalidated by the source's (name, mtime, size).
    src = None
    for name in ('result.kicad_pcb', 'input.kicad_pcb'):
        p = os.path.join(jd, name)
        if os.path.isfile(p): src = p; break
    if src is None: return None, (404, 'no board to preview')
    st = os.stat(src)
    key = {'src': os.path.basename(src), 'mtime_ns': st.st_mtime_ns, 'size': st.st_size}
    cache = os.path.join(jd, 'preview.svg'); meta_p = os.path.join(jd, 'preview.meta.json')
    with _preview_lock_for(jd):
        fresh = False
        if os.path.isfile(cache):
            try: fresh = json.load(open(meta_p)) == key
            except Exception: fresh = False
        if not fresh:
            neg = _preview_neg_get(jd, key)
            if neg is not None: return None, neg
            tmp = cache + '.tmp-%d' % os.getpid()
            if not _preview_render_sem.acquire(timeout=_PREVIEW_ACQUIRE_TIMEOUT_S):
                return None, (503, 'preview render busy: no render slot free within %ds' % _PREVIEW_ACQUIRE_TIMEOUT_S)
            try:
                _render_board_svg(src, tmp)
                os.replace(tmp, cache)
                _atomic_write(meta_p, json.dumps(key).encode())
                _preview_neg_clear(jd)
            except Exception as e:
                try: os.unlink(tmp)
                except OSError: pass
                err = (500, 'preview render failed: %s' % str(e)[:200])
                _preview_neg_put(jd, key, err)
                return None, err
            finally:
                _preview_render_sem.release()
    with open(cache, 'rb') as f: return f.read(), None

# ------------------------------------------------------------- self-test
def selftest_dir():
    d = os.path.join(HERE, 'selftest')
    return d if os.path.isdir(d) else os.path.join(DATA, 'selftest')

def selftest_baselines():
    p = os.path.join(DATA, 'selftest', 'baselines.json')
    return json.load(open(p)) if os.path.exists(p) else {}

def selftest_status():
    boards = sorted(f for f in os.listdir(selftest_dir()) if f.endswith('.kicad_pcb')) if os.path.isdir(selftest_dir()) else []
    base = selftest_baselines()
    last = {}
    for rec in _jobs_snapshot():
        if rec.get('kind') == 'selftest' and rec.get('status') == 'done':
            prev = last.get(rec['board_name'])
            if not prev or rec['created'] > prev['created']: last[rec['board_name']] = rec
    out = []
    for b in boards:
        row = {'board': b, 'baseline': base.get(b), 'last': None, 'verdict': 'NO BASELINE' if b not in base else 'NOT RUN'}
        if b in last:
            g = (last[b].get('gate') or {})
            cur = {'unconnected_total': g.get('unconnected_total'), 'split_nets': len(g.get('split_nets') or []), 'banned_layer_tracks': g.get('banned_layer_tracks'), 'banned_layer_tracks_delta': g.get('banned_layer_tracks_delta'), 'copper_violations': g.get('copper_violations')}  # v1.9 (M11): copper joins the recorded baseline; (#196): the #175 delta joins it
            row['last'] = cur
            try:  # v1.10.1 (#43): flag self-test jobs whose recorded cfg_effective lacks the shipped defaults (pre-v1.10.1 backends ran self-tests without the engine portfolio)
                _sj = json.load(open(os.path.join(DATA, 'runs', last[b]['id'], 'status.json')))
                _ce = _sj.get('cfg_effective') or {}
                if _ce and 'engine_portfolio' not in _ce:
                    row['defaults_warning'] = 'job ran without the plugin defaults (no engine_portfolio in cfg_effective)'
            except Exception:
                pass
            if b in base:
                # TraceMaker is nondeterministic (seeded variant racing),
                # so exact equality is the wrong test for variance-prone
                # boards: the test board reproduced 5/65, 5/65, 6/91 on an
                # identical stack. PASS within the tolerance band.
                tol = load_config().get('selftest_tolerance', {})
                tu = int(tol.get('unconnected', 2)); ts = int(tol.get('split_nets', 0))
                # v1.9 (M11): the verdict used to ignore copper entirely --
                # a board could regress to hundreds of copper faults and
                # still PASS. Copper is variance-prone under variant
                # racing (an identical stack reproduced 65 then 91 total
                # violations), so the band is coarse: baseline + max(10,
                # 25%), or an explicit selftest_tolerance.copper. A
                # baseline recorded before v1.9 has no copper field; the
                # check is then skipped and flagged, and the next
                # /api/selftest/record stores it.
                bc = base[b].get('copper_violations')
                if bc is None or cur['copper_violations'] is None:
                    copper_ok = True; row['copper_checked'] = False
                else:
                    tc = tol.get('copper')
                    allow = int(tc) if tc is not None else max(10, int(0.25 * bc))
                    copper_ok = cur['copper_violations'] <= bc + allow; row['copper_checked'] = True
                row['verdict'] = 'PASS' if (cur['unconnected_total'] is not None and base[b]['unconnected_total'] is not None
                                            and cur['unconnected_total'] <= base[b]['unconnected_total'] + tu
                                            and cur['split_nets'] <= base[b]['split_nets'] + ts
                                            and copper_ok
                                            and not ((cur['banned_layer_tracks_delta'] if cur['banned_layer_tracks_delta'] is not None else cur['banned_layer_tracks']) or 0)) else 'DRIFT'  # (#196): #175 semantics -- pre-existing banned-layer tracks on the input are not drift; records written before the delta existed fall back to the raw count
        out.append(row)
    return out

# ------------------------------------------------------------- config validation
def _layer_cost_spec_ok(spec):
    # Mirror of ai_router.pipeline.parse_layer_cost's acceptance
    # grammar (comma-separated LAYER=FACTOR pairs, factor 1..1000
    # with up to two decimal places, no layer priced twice),
    # duplicated because the backend stays stdlib-only and cannot
    # import the plugin package.
    if not isinstance(spec, str): return False
    spec = spec.strip()
    if not spec: return True
    seen = set()
    for tok in spec.split(','):
        tok = tok.strip()
        if not tok: continue
        if '=' not in tok: return False
        name, _eq, fac = tok.partition('=')
        name = name.strip(); fac = fac.strip()
        if not name or fac.count('.') > 1: return False
        whole, dot, frac = fac.partition('.')
        if not whole.isdigit(): return False
        if dot and (not frac.isdigit() or len(frac) > 2): return False
        f = float(fac)
        if f < 1 or f > 1000: return False
        if name.lower() in seen: return False
        seen.add(name.lower())
    return bool(seen)

def _is_int(v): return isinstance(v, int) and not isinstance(v, bool)

_HOSTNAME_RE = re.compile(r'^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*$')

def _host_entry_ok(h):
    if not isinstance(h, str) or not h or len(h) > 253: return False
    try:
        ipaddress.ip_address(h); return True
    except ValueError:
        return bool(_HOSTNAME_RE.match(h))

def _validate_config_update(upd):
    # S3 (backend-ui P0): POST /api/config stored values unvalidated
    # (max_passes could be "abc", allowed_hosts any JSON at all).
    # Returns (field, message) for the first problem, or None. Only
    # the plan-named keys are range-checked; the rest of the routing
    # whitelist keeps its historical free-form behaviour.
    if not isinstance(upd, dict): return ('body', 'config update must be a JSON object')
    llm = upd.get('llm')
    if llm is not None:
        if not isinstance(llm, dict): return ('llm', 'llm must be an object')
        for name in ('endpoint', 'model', 'api_key'):
            if name in llm and not isinstance(llm[name], str): return ('llm.' + name, 'llm.%s must be a string' % name)
        if 'clear_api_key' in llm and not isinstance(llm['clear_api_key'], bool): return ('llm.clear_api_key', 'llm.clear_api_key must be a boolean')
    rt = upd.get('routing')
    if rt is not None:
        if not isinstance(rt, dict): return ('routing', 'routing must be an object')
        if 'mode' in rt and rt['mode'] not in ('auto', 'llm'): return ('routing.mode', "routing.mode must be 'auto' or 'llm'")
        if 'max_passes' in rt and not (_is_int(rt['max_passes']) and 1 <= rt['max_passes'] <= 8): return ('routing.max_passes', 'routing.max_passes must be an integer 1..8')
        if 'work' in rt and not (_is_int(rt['work']) and rt['work'] > 0): return ('routing.work', 'routing.work must be a positive integer')
        if 'time_limit_s' in rt and not (_is_int(rt['time_limit_s']) and rt['time_limit_s'] >= 0): return ('routing.time_limit_s', 'routing.time_limit_s must be an integer >= 0')
        for name in ('strip_existing', 'deterministic', 'route_open_only', 'finish_rip_walls', 'pair_negotiate'):
            if name in rt and not isinstance(rt[name], bool): return ('routing.' + name, 'routing.%s must be a boolean' % name)
        if 'no_tracks_on' in rt and not isinstance(rt['no_tracks_on'], str): return ('routing.no_tracks_on', 'routing.no_tracks_on must be a string')
        if 'layer_cost' in rt and not _layer_cost_spec_ok(rt['layer_cost']): return ('routing.layer_cost', 'routing.layer_cost is not a valid LAYER=FACTOR spec')
    if 'allowed_hosts' in upd:
        ah = upd['allowed_hosts']
        if not isinstance(ah, list) or any(not _host_entry_ok(h) for h in ah): return ('allowed_hosts', 'allowed_hosts must be a list of hostnames or IP addresses')
    if 'retention' in upd:
        ret = upd['retention']
        if not isinstance(ret, dict): return ('retention', 'retention must be an object')
        if 'keep_runs' in ret and not (_is_int(ret['keep_runs']) and ret['keep_runs'] >= 1): return ('retention.keep_runs', 'retention.keep_runs must be an integer >= 1')
    if 'auth' in upd:
        ac = upd['auth']
        if not isinstance(ac, dict): return ('auth', 'auth must be an object')
        if 'legacy_token_login' in ac and ac['legacy_token_login'] is not None and not isinstance(ac['legacy_token_login'], bool): return ('auth.legacy_token_login', 'auth.legacy_token_login must be a boolean or null')
        for name in ('cookie_secure', 'trust_proxy'):
            if name in ac and not isinstance(ac[name], bool): return ('auth.' + name, 'auth.%s must be a boolean' % name)
    return None

# ------------------------------------------------------------- HTTP
# Phase 1 (backend-ui): the role matrix, enforced server-side in
# _guard for every /api/* and /auth/* route. Session users carry
# their role. The legacy air_token cookie is admin-equivalent
# while legacy sign-in is live -- which is only before the first
# user account exists: once accounts exist the cookie and /login
# are retired, and an explicit legacy_token_login: true is
# ignored (owner's ruling on #310). The Bearer auth_token is not
# an admin credential either: since #310 it is the plugin's
# scoped credential (see TOKEN_ROUTES below).
ROUTE_ROLES = [
    ('GET', re.compile(r'^/api/config$'), 'viewer'),
    ('POST', re.compile(r'^/api/config$'), 'operator'),
    ('GET', re.compile(r'^/api/tracemaker$'), 'viewer'),
    ('POST', re.compile(r'^/api/tracemaker/(select|update)$'), 'admin'),
    ('GET', re.compile(r'^/api/runs$'), 'viewer'),
    ('POST', re.compile(r'^/api/runs$'), 'operator'),
    ('GET', re.compile(r'^/api/runs/[^/]+(/result(\.pro|\.dru)?)?$'), 'viewer'),
    ('POST', re.compile(r'^/api/runs/[^/]+/cancel$'), 'operator'),
    ('GET', re.compile(r'^/api/runs/[^/]+/log$'), 'viewer'),
    ('GET', re.compile(r'^/api/runs/[^/]+/preview\.svg$'), 'viewer'),
    ('GET', re.compile(r'^/api/selftest$'), 'viewer'),
    ('POST', re.compile(r'^/api/selftest/run$'), 'operator'),
    ('POST', re.compile(r'^/api/selftest/record$'), 'admin'),
    ('GET', re.compile(r'^/api/users$'), 'admin'),
    ('POST', re.compile(r'^/api/users$'), 'admin'),
    ('PATCH', re.compile(r'^/api/users/[^/]+$'), 'admin'),
    ('DELETE', re.compile(r'^/api/users/[^/]+$'), 'admin'),
    ('POST', re.compile(r'^/api/users/[^/]+/reset-password$'), 'admin'),
    ('GET', re.compile(r'^/api/sessions$'), 'admin'),
    ('DELETE', re.compile(r'^/api/sessions(/.*)?$'), 'admin'),
    ('POST', re.compile(r'^/api/token/rotate$'), 'admin'),
    ('GET', re.compile(r'^/api/audit$'), 'admin'),
    ('GET', re.compile(r'^/api/system$'), 'viewer'),
    ('GET', re.compile(r'^/api/token$'), 'admin'),
    ('GET', re.compile(r'^/auth/me$'), 'viewer'),
    ('POST', re.compile(r'^/auth/password$'), 'viewer'),
]

def _path_parts(path):
    # (#278): exact segment shapes for the user/session routes --
    # split, unquote, and count; a startswith()+split() match used
    # to accept (and act on) paths with junk extra segments.
    return [unquote(x) for x in path.split('/') if x != '']

def _required_role(method, path):
    for m, rx, role in ROUTE_ROLES:
        if m == method and rx.match(path): return role
    return 'admin'  # fail closed: an unlisted route needs admin

# (#310): the routes the shared bearer token may reach -- exactly
# the routes the plugin calls (ai_router/backend_client.py:
# /api/runs submit/poll/cancel/result/sidecars; /health is public
# and never reaches this check). Every other /api/* or /auth/*
# route 403s for a bearer identity in _guard: users, sessions,
# token rotate, audit, config, /api/tracemaker/* and the whole
# self-test surface require a user session with the matrix role.
# The self-test routes were in the token's scope in the first
# #310 cut; the owner's review took them out -- the plugin calls
# no self-test route, and POST /api/selftest/record writes the
# baselines, which is an admin session's work.
TOKEN_ROUTES = [
    re.compile(r'^/api/runs(/|$)'),
]

def _token_route_allowed(path):
    return any(rx.match(path) for rx in TOKEN_ROUTES)

def _config_change_names(upd):
    # Audit records key NAMES only, never values (Phase 1).
    names = []
    if isinstance(upd, dict):
        for sec in ('llm', 'routing'):
            sub = upd.get(sec)
            if isinstance(sub, dict): names += ['%s.%s' % (sec, k) for k in sub]
        for sec in ('allowed_hosts', 'retention', 'auth', 'max_concurrent_jobs', 'max_queued_per_worker'):
            if sec in upd: names.append(sec)
    return ','.join(sorted(names))

class _BodyError(ValueError):
    # (#296): a malformed Content-Length is a client error (400),
    # not a server fault -- the do_POST/do_PATCH catch-alls map it
    # separately from their generic 500.
    pass

class _BodyTooLarge(ValueError):
    # (#311): the declared body exceeds the route's cap -- a 413,
    # raised from the headers before the body is read, so an
    # oversized body is never buffered.
    def __init__(self, cap):
        super().__init__('request body exceeds the %d-byte cap for this route' % cap)
        self.cap = cap

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    # (#311): StreamRequestHandler applies this to the connection
    # socket, so a stalled or drip-feeding client cannot hold a
    # handler thread forever; it also bounds idle keep-alive
    # connections. The timeout applies per socket operation, not
    # per request: a client steadily uploading even the largest
    # body (64 MiB) never trips it, but one that goes silent for
    # 30 s loses the connection -- and with it the connection
    # slot it was holding (see BackendHTTPServer).
    timeout = 30
    def log_message(self, *a): pass

    def _cfg(self): return load_config()

    def _host_ok(self):
        raw = (self.headers.get('Host') or '').strip()
        if raw.startswith('['):
            host = raw[1:].split(']', 1)[0] if ']' in raw else raw  # (#276): IPv6 literal [::1]:8731 -> ::1
        elif raw.count(':') == 1:
            host = raw.split(':')[0]
        else:
            host = raw
        return host in local_ips() or host in (self._cfg().get('allowed_hosts') or [])

    def _client_ip(self):
        # (#275): behind a trusted proxy (the Caddy HTTPS profile)
        # every request arrives from the proxy's own address, so
        # throttling and audit would share ONE identity for the
        # whole LAN. When auth.trust_proxy is set, the client is
        # the right-most X-Forwarded-For entry -- the one the
        # closest proxy appended. Without trust_proxy the header
        # is ignored, exactly as before.
        if self._auth_cfg().get('trust_proxy'):
            parts = [x.strip() for x in (self.headers.get('X-Forwarded-For') or '').split(',') if x.strip()]
            if parts: return parts[-1]
        return self.client_address[0] if self.client_address else ''

    def _auth_cfg(self):
        a = self._cfg().get('auth') or {}
        return a if isinstance(a, dict) else {}

    def _legacy_enabled(self):
        # auth.legacy_token_login: True/False is the admin's explicit
        # setting; None (auto) = on while no users exist, off once
        # the first user is created. Owner's ruling on #310: once
        # any user account exists the legacy sign-in is RETIRED --
        # an explicit True is ignored, not just the auto default.
        if auth_store().users_exist(): return False
        v = self._auth_cfg().get('legacy_token_login')
        if v is not None: return bool(v)
        return True

    def _cookies(self):
        out = {}
        for part in (self.headers.get('Cookie') or '').split(';'):
            part = part.strip()
            if '=' in part:
                k, _e, v = part.partition('=')
                out[k] = v
        return out

    def _identity(self):
        # -> {'username', 'role', 'kind', 'csrf', 'sid'} or None.
        # kind: 'bearer' (plugin), 'session' (user login), 'legacy'
        # (air_token cookie). v1.9 (S5) discipline kept: constant-time
        # compares, exact cookie-pair match, fail closed on an empty
        # configured token.
        tok = self._cfg().get('auth_token', '')
        auth = self.headers.get('Authorization') or ''
        if tok and auth.startswith('Bearer ') and _tok_eq(auth[7:], tok):
            return {'username': 'token', 'role': 'operator', 'kind': 'bearer', 'csrf': '', 'sid': ''}
        cookies = self._cookies()
        sid = cookies.get('air_session')
        if sid:
            s = auth_store().get_session(sid)
            if s: return {'username': s['username'], 'role': s['role'], 'kind': 'session', 'csrf': s['csrf'], 'sid': sid}
        if tok and self._legacy_enabled() and _tok_eq(cookies.get('air_token', ''), tok):
            return {'username': 'token', 'role': 'admin', 'kind': 'legacy', 'csrf': '', 'sid': ''}
        return None

    def _authed(self):
        return self._identity() is not None

    def _secure_attr(self):
        # '; Secure' when the deployment rule says cookies travel
        # over HTTPS only: the explicit auth.cookie_secure switch,
        # or a trusted proxy reporting the outer scheme as https.
        acfg = self._auth_cfg()
        if acfg.get('cookie_secure') or (acfg.get('trust_proxy') and (self.headers.get('X-Forwarded-Proto') or '') == 'https'):
            return '; Secure'
        return ''

    def _session_cookie_header(self, sid):
        return 'air_session=%s; Path=/; HttpOnly; SameSite=Strict%s' % (sid, self._secure_attr())

    def _send(self, code, body, ctype='application/json', headers=None):
        # Keep-alive hygiene (Phase 4, found by the browser e2e): if
        # this request carried a body the handler never read -- an
        # early _guard rejection, /auth/logout -- its bytes are still
        # in the stream and would be parsed as the start of the NEXT
        # request on this pooled connection, which then fails with a
        # bogus 400/501 from the HTTP layer. Close the connection
        # instead of corrupting the stream. Clients that read bodies
        # (every success path goes through _json_body) are unaffected.
        if not getattr(self, '_body_taken', False):
            try: _unread = int(self.headers.get('Content-Length') or 0)
            except (TypeError, ValueError): _unread = -1  # (#304): invalid framing -- the stream cannot be trusted
            if _unread != 0:
                self.close_connection = True
                headers = dict(headers or {}); headers['Connection'] = 'close'
        if isinstance(body, (dict, list)): body = json.dumps(body).encode()
        if isinstance(body, str): body = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        # Phase 1/2 (backend-ui): security headers on every response.
        # The strict CSP + no-store apply to the JSON surfaces
        # (/api/*, /auth/*) and, since Phase 2 externalised the new
        # UI's scripts and styles, to / and /static/* as well. The
        # legacy page at /legacy keeps its inline scripts, so it is
        # served with the pre-Phase-2 header set (framing/sniffing
        # only) -- its path is deliberately NOT in the CSP set.
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'same-origin')
        _p = urlparse(self.path).path
        if _p.startswith('/api/') or _p.startswith('/auth/') or _p == '/' or _p.startswith('/static/'):
            # A caller-supplied CSP (the board preview's own
            # policy) replaces the default; it arrives via `headers`
            # and is sent below.
            if not (headers and 'Content-Security-Policy' in headers):
                self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'")
            self.send_header('Cache-Control', 'no-store')
        for k, v in (headers or {}).items():
            if isinstance(v, list):
                for _vv in v: self.send_header(k, _vv)
            else: self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _refuse_te(self):
        # (#311; the #321 HTTP-framing item, pulled forward by the
        # owner's ruling because it is the same function): any
        # request carrying a Transfer-Encoding header is refused
        # 400 and the connection is closed. Chunked bodies are
        # not decoded at all -- refusing the framing outright
        # removes the chunked decoder and its accounting from the
        # attack surface and leaves exactly one body framing,
        # Content-Length, whose declared size the per-route caps
        # check before any read. Every legitimate client of this
        # backend (the plugin, the web UI, curl) sends a
        # Content-Length body.
        self.close_connection = True
        self._send(400, {'error': 'Transfer-Encoding is not accepted; send the body with a Content-Length'},
                   headers={'Connection': 'close'})

    def _body_cap(self):
        # (#311): only POST /api/runs may be large, and do_POST
        # has already run _guard by the time it reads a body;
        # everything else is a small JSON object.
        if self.command == 'POST' and urlparse(self.path).path == '/api/runs':
            return BODY_CAP_RUNS
        return BODY_CAP_SMALL

    def _body(self):
        # (#296): a negative Content-Length passed the old
        # "n > MAX_BODY" check and rfile.read(-1) then read to
        # EOF -- the handler thread hung until the client closed,
        # on unauthenticated endpoints too. A non-integer header
        # raised ValueError into the catch-all 500. Both are 400s.
        # (#311): the cap check runs on the DECLARED length,
        # before any read: an over-cap body is refused 413
        # without being buffered, authenticated or not.
        cap = self._body_cap()
        if self.headers.get('Transfer-Encoding') is not None:
            # Backstop: the do_* methods refuse Transfer-Encoding
            # before routing (see _refuse_te), so this is
            # unreachable through the HTTP surface; it keeps
            # _body itself from ever falling back to a second
            # body framing if a future caller bypasses them.
            raise _BodyError('Transfer-Encoding is not accepted; send the body with a Content-Length')
        try: n = int(self.headers.get('Content-Length') or 0)
        except (TypeError, ValueError): raise _BodyError('invalid Content-Length')
        if n < 0: raise _BodyError('invalid Content-Length')
        if n > cap: raise _BodyTooLarge(cap)
        data = self.rfile.read(n) if n else b''
        # (#304): the body counts as taken only once its framing
        # validated and the bytes are consumed. An invalid
        # Content-Length raises with the flag still clear, so
        # _send's unread-body guard closes the connection rather
        # than parsing trailing bytes as the next request.
        self._body_taken = True
        return data

    def _json_body(self):
        return json.loads(self._body() or b'{}')

    def _guard(self, need_auth=True):
        if not self._host_ok():
            self._send(403, {'error': 'host not allowed'}); return False
        if not need_auth: return True
        ident = self._identity()
        if ident is None:
            self._send(401, {'error': 'unauthorized'}); return False
        self._ident = ident
        path = urlparse(self.path).path
        if path.startswith('/api/') or path.startswith('/auth/'):
            # (#310): a bearer identity never administers. The
            # token is scoped to TOKEN_ROUTES whatever role
            # _identity reports for it; anything else under /api/
            # or /auth/ needs a user session.
            if ident['kind'] == 'bearer' and not _token_route_allowed(path):
                self._send(403, {'error': 'forbidden: the shared token is scoped to /api/runs'}); return False
            need = _required_role(self.command, path)
            if _auth_mod.ROLE_RANK[ident['role']] < _auth_mod.ROLE_RANK[need]:
                self._send(403, {'error': 'forbidden: requires %s' % need}); return False
            # (#274): must_change_pw is enforced HERE, not just by
            # the browser's forced-change screen -- a session whose
            # password was set by an admin can do nothing but read
            # /auth/me, change the password, or log out until it
            # has chosen its own. Bearer and legacy identities are
            # not user sessions and are unaffected.
            if ident['kind'] == 'session' and path not in ('/auth/me', '/auth/password', '/auth/logout'):
                u = auth_store().get_user(ident['username'])
                if u and u['must_change_pw']:
                    self._send(403, {'error': 'password change required', 'must_change_pw': True}); return False
            # CSRF: cookie-session state changes must carry the
            # session's token. Bearer (plugin) is exempt (it is a
            # header credential, not an ambient cookie). The
            # legacy cookie cannot carry a token -- the legacy
            # page predates sessions -- so its state changes get
            # the header checks below instead (#312).
            if ident['kind'] == 'session' and self.command not in ('GET', 'HEAD'):
                if not _tok_eq(self.headers.get('X-AIR-CSRF') or '', ident['csrf']):
                    self._send(403, {'error': 'missing or bad CSRF token'}); return False
            # (#312): the legacy cookie is admin-equivalent and,
            # pre-account, it is the ONLY credential there is --
            # #310 retires it the moment a user account exists,
            # but the pre-account window (fresh install, recovery)
            # still needs a CSRF defence beyond SameSite=Strict.
            # So, for as long as the legacy identity is accepted
            # at all, its state-changing calls must look like
            # what the shipped page sends: same-origin (Origin,
            # when present, matches Host; Sec-Fetch-Site, when
            # present, is same-origin or none) and JSON-bodied.
            # Absent headers are accepted -- non-browser clients
            # send none -- which keeps the token API scriptable
            # exactly as before.
            if ident['kind'] == 'legacy' and self.command not in ('GET', 'HEAD'):
                origin = self.headers.get('Origin')
                if origin is not None and urlparse(origin).netloc != (self.headers.get('Host') or ''):
                    self._send(403, {'error': 'cross-origin request refused'}); return False
                sfs = self.headers.get('Sec-Fetch-Site')
                if sfs is not None and sfs not in ('same-origin', 'none'):
                    self._send(403, {'error': 'cross-site request refused'}); return False
                if int(self.headers.get('Content-Length') or 0) > 0:
                    ctype = (self.headers.get('Content-Type') or '').split(';')[0].strip().lower()
                    if ctype != 'application/json':
                        self._send(403, {'error': 'state-changing requests must be JSON'}); return False
        return True

    def _legacy_page_enabled(self):
        ui = self._cfg().get('ui') or {}
        return bool(ui.get('legacy_page', True)) if isinstance(ui, dict) else True

    def _serve_static(self, rel):
        # Phase 2 (backend-ui): /static/* serves docker/web with a
        # realpath containment check -- a crafted .. (raw or
        # URL-encoded) must never escape the web tree.
        root = os.path.realpath(WEB_DIR)
        target = os.path.realpath(os.path.join(root, unquote(rel)))
        if target != root and not target.startswith(root + os.sep):
            self._send(403, {'error': 'forbidden'}); return
        if not os.path.isfile(target):
            self._send(404, {'error': 'not found'}); return
        mime = _STATIC_MIME.get(os.path.splitext(target)[1].lower(), 'application/octet-stream')
        self._send(200, open(target, 'rb').read(), mime)

    def do_GET(self):
        self._body_taken = False
        if self.headers.get('Transfer-Encoding') is not None:
            self._refuse_te(); return
        path = urlparse(self.path).path
        try:
            if path == '/health':
                if not self._guard(need_auth=False): return
                kc = _kicad_cli_version()
                cfg = self._cfg()
                self._send(200, {'ok': True, 'backend_version': BACKEND_VERSION, 'kicad_cli': kc,
                                 'schema_version': SCHEMA_VERSION,
                                 'tracemaker_versions': tm_versions(),
                                 'tracemaker_selected': cfg.get('tracemaker', {}).get('selected_version', ''),
                                 'tracemaker_selected_sha256': tm_selected_sha256(cfg),
                                 'tracemaker_provenance': tm_provenance(cfg),
                                 'engine_flag_support': tm_flag_support(cfg),  # Step 2 hold round: {finish_rip_walls, pair_negotiate} booleans for the selected engine, or None when unprobeable
                                 'queue_depth': _job_queue.qsize(),
                                 'jobs_running': sum(1 for r in _jobs_snapshot() if r.get('status') == 'running')})
                return
            if path == '/':
                if not self._host_ok(): self._send(403, {'error': 'host not allowed'}); return
                idx = os.path.join(WEB_DIR, 'index.html')
                if not os.path.isfile(idx): self._send(404, {'error': 'web UI not installed'}); return
                self._send(200, open(idx, 'rb').read(), 'text/html; charset=utf-8'); return
            if path == '/legacy':
                if not self._host_ok(): self._send(403, {'error': 'host not allowed'}); return
                if not self._legacy_page_enabled():
                    self._send(404, {'error': 'legacy page disabled (ui.legacy_page is false)'}); return
                # The legacy page's scripts/styles are inline, so it
                # keeps the pre-Phase-2 header set (no CSP -- see
                # _send). The new UI at / carries the strict CSP.
                page = open(os.path.join(HERE, 'config_page.html'), 'rb').read()
                self._send(200, page, 'text/html; charset=utf-8'); return
            if path.startswith('/static/'):
                if not self._host_ok(): self._send(403, {'error': 'host not allowed'}); return
                self._serve_static(path[len('/static/'):]); return
            if path == '/auth/setup-status':
                if not self._host_ok(): self._send(403, {'error': 'host not allowed'}); return
                self._send(200, {'needs_setup': not auth_store().users_exist()}); return
            if not self._guard(): return
            if path == '/auth/me':
                ident = self._ident
                mcp = False
                if ident['kind'] == 'session':
                    u = auth_store().get_user(ident['username'])
                    mcp = bool(u and u['must_change_pw'])
                _retired = auth_store().users_exist()
                self._send(200, {'username': ident['username'], 'role': ident['role'], 'kind': ident['kind'],
                                 'csrf': ident['csrf'], 'must_change_pw': mcp,
                                 'legacy_token_login': self._legacy_enabled(),
                                 'legacy_token_login_retired': _retired,
                                 'legacy_token_login_reason': 'user accounts exist; legacy token sign-in works only before the first account is created' if _retired else ''}); return
            if path == '/api/system':
                du = shutil.disk_usage(DATA)
                self._send(200, {'backend_version': BACKEND_VERSION, 'data_dir': DATA,
                                 'disk_total': du.total, 'disk_used': du.used, 'disk_free': du.free,
                                 'workers': _WORKERS, 'uptime_s': int(time.time() - _STARTED_AT),
                                 'jobs_total': len(_jobs_snapshot()), 'queue_depth': _job_queue.qsize()}); return
            if path == '/api/token':
                # Phase 3 (backend-ui): masked API token for the
                # Security view -- only the last 4 characters are
                # ever shown. The full token leaves the server only
                # in the rotate response (once) and config.json.
                tok = self._cfg().get('auth_token', '')
                self._send(200, {'masked': ('\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022' + tok[-4:]) if tok else ''}); return
            if path == '/api/users':
                self._send(200, {'users': auth_store().list_users()}); return
            if path == '/api/sessions':
                self._send(200, {'sessions': auth_store().list_sessions()}); return
            if path == '/api/audit':
                qs = parse_qs(urlparse(self.path).query)
                try: limit = int(qs.get('limit', ['100'])[0])
                except ValueError: limit = 100
                self._send(200, {'entries': auth_store().audit.read(limit=max(1, min(1000, limit)), before=qs.get('before', [None])[0])}); return
            if path == '/api/config':
                cfg = json.loads(json.dumps(self._cfg()))
                key = cfg.get('llm', {}).get('api_key', '')
                cfg['llm']['api_key'] = ''
                cfg['llm']['api_key_set'] = bool(key)
                cfg.pop('auth_token', None)
                self._send(200, cfg); return
            if path == '/api/tracemaker':
                cfg = self._cfg(); tm = cfg.get('tracemaker', {})
                self._send(200, {'installed': [{'version': v, 'sha256': (tm.get('sha256') or {}).get(v, ''),
                                                'provenance': tm_provenance_for(v),
                                                'selected': v == tm.get('selected_version')} for v in tm_versions()],
                                 'pinned_sha256': tm_pinned_sha(),
                                 'url': tm.get('url', '')}); return
            if path == '/api/runs':
                rows = sorted(_jobs_snapshot(), key=lambda r: r.get('created', ''), reverse=True)
                self._send(200, [{k: r.get(k) for k in ('id', 'kind', 'status', 'board_name', 'created', 'started', 'finished', 'gate', 'error')} for r in rows]); return
            if path.startswith('/api/runs/'):
                parts = path.split('/')
                jid = parts[3] if len(parts) > 3 else ''
                rec = _jobs.get(jid)
                if not rec: self._send(404, {'error': 'no such job'}); return
                if len(parts) > 4 and parts[4] == 'log':
                    # Phase 3 (backend-ui): chunked, seek-based log
                    # streaming for the job detail view's tail-follow
                    # (the record route above still serves log_tail).
                    qs = parse_qs(urlparse(self.path).query)
                    def _qi(name, default):
                        try: return int(qs.get(name, [default])[0])
                        except (TypeError, ValueError): return default
                    off_req = max(0, _qi('offset', 0))
                    limit = max(1, min(262144, _qi('limit', 65536)))
                    logp = os.path.join(job_dir(jid), 'job.log')
                    size = os.path.getsize(logp) if os.path.exists(logp) else 0
                    off = min(off_req, size)
                    data = b''
                    if off < size:
                        with open(logp, 'rb') as _lf:
                            _lf.seek(off); data = _lf.read(limit)
                    nxt = off + len(data)
                    self._send(200, {'data': data.decode(errors='replace'), 'next_offset': nxt,
                                     'size': size, 'eof': nxt >= size}); return
                if len(parts) > 4 and parts[4] == 'preview.svg':
                    svg, err = _preview_svg_bytes(job_dir(jid))
                    if err: self._send(err[0], {'error': err[1]}); return
                    # The SVG carries its own minimal CSP (it needs
                    # its inline styles and must never script); _send
                    # lets this header replace the default policy.
                    self._send(200, svg, 'image/svg+xml',
                               headers={'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'"}); return
                if len(parts) > 4 and parts[4] == 'result':
                    rp = os.path.join(job_dir(jid), 'result.kicad_pcb')
                    if not os.path.exists(rp): self._send(404, {'error': 'no result'}); return
                    self._send(200, open(rp, 'rb').read(), 'application/octet-stream'); return
                if len(parts) > 4 and parts[4] in ('result.pro', 'result.dru'):
                    rp = os.path.join(job_dir(jid), 'result.kicad_pro' if parts[4] == 'result.pro' else 'result.kicad_dru')
                    if not os.path.exists(rp): self._send(404, {'error': 'no result sidecar'}); return
                    self._send(200, open(rp, 'rb').read(), 'application/octet-stream'); return
                out = dict(rec)
                led = os.path.join(job_dir(jid))
                _root_led = os.path.join(led, 'ledger.json')
                if os.path.isfile(_root_led):
                    try: out['ledger'] = json.load(open(_root_led))
                    except Exception: pass
                else:
                    ledgers = [os.path.join(dp, f) for dp, _dn, fn in os.walk(led) for f in fn if f == 'ledger.json']
                    if ledgers:
                        try: out['ledger'] = json.load(open(sorted(ledgers)[-1]))
                        except Exception: pass
                logp = os.path.join(led, 'job.log')
                if os.path.exists(logp):
                    # S2 (backend-ui P0): seek to the tail instead of
                    # reading the whole job.log into memory for its
                    # last 2000 characters. A generous byte window
                    # (a multi-byte char at the cut decodes via
                    # 'replace'), then the same last-2000-chars.
                    with open(logp, 'rb') as _lf:
                        _lf.seek(0, 2); _sz = _lf.tell()
                        _lf.seek(max(0, _sz - 16384))
                        out['log_tail'] = _lf.read().decode(errors='replace')[-2000:]
                self._send(200, out); return
            if path == '/api/selftest':
                self._send(200, selftest_status()); return
            self._send(404, {'error': 'not found'})
        except Exception as e:
            self._send(500, {'error': str(e)[:400]})

    def do_POST(self):
        self._body_taken = False
        if self.headers.get('Transfer-Encoding') is not None:
            self._refuse_te(); return
        path = urlparse(self.path).path
        try:
            if path == '/login':
                if not self._host_ok(): self._send(403, {'error': 'host not allowed'}); return
                if auth_store().users_exist() and self._auth_cfg().get('legacy_token_login'):
                    # (#310): forced on over existing accounts is
                    # ignored -- the legacy door is retired, and
                    # the refusal says so (403) instead of reading
                    # as a credential failure.
                    self._send(403, {'error': 'legacy token login is retired: user accounts exist'}); return
                if not self._legacy_enabled():
                    self._send(401, {'error': 'legacy token login is disabled'}); return
                store = auth_store(); ip = self._client_ip()
                _lkey = ('legacy', ip)  # (#279): throttle token guesses per client IP
                _rem = store.reserve_attempt_key(_lkey)  # (#312): reserved before the token compare
                if _rem > 0:
                    self._send(429, {'error': 'too many failed attempts; try again later', 'retry_after': _rem}, headers={'Retry-After': str(_rem)}); return
                tok = (self._json_body() or {}).get('token', '')
                if _tok_eq(tok, self._cfg().get('auth_token', '')):
                    store.record_success_key(_lkey)
                    store.audit.write('token', ip, 'login', 'legacy', True)
                    # (#300): the legacy cookie is admin-equivalent
                    # -- it gets the same Secure rule as the session
                    # cookie, or an HTTPS deployment leaks it to any
                    # plain-http request to the same host.
                    self._send(200, {'ok': True}, headers={'Set-Cookie': 'air_token=%s; Path=/; HttpOnly; SameSite=Strict%s' % (tok, self._secure_attr())})
                else:
                    store.record_failure_key(_lkey)
                    store.audit.write('legacy', ip, 'login_failed', 'legacy', False)
                    self._send(401, {'error': 'bad token'})
                return
            if path == '/auth/login':
                if not self._host_ok(): self._send(403, {'error': 'host not allowed'}); return
                req = self._json_body() or {}
                uname = req.get('username', '') if isinstance(req.get('username', ''), str) else ''
                pw = req.get('password', '') if isinstance(req.get('password', ''), str) else ''
                store = auth_store(); ip = self._client_ip()
                if len(uname) > _auth_mod.MAX_USERNAME_LEN:
                    # (#312): an over-long username can never be an
                    # account (validate_username caps creation at
                    # 64), so refuse it as a plain credential
                    # failure -- REJECTED, not truncated: a
                    # truncated name could alias a real 64-char
                    # account in the audit log and throttle keys.
                    # The raw string reaches neither.
                    store.audit.write('', ip, 'login_failed', 'username_too_long', False)
                    self._send(401, {'error': 'invalid username or password'}); return
                rem = store.reserve_attempt(uname, ip)  # (#312): reserved atomically BEFORE the verify below
                if rem > 0:
                    store.audit.write(uname, ip, 'login_failed', 'locked', False)
                    self._send(429, {'error': 'too many failed attempts; try again later', 'retry_after': rem}, headers={'Retry-After': str(rem)}); return
                rec, _rh = store.verify_login(uname, pw)
                if rec is None:
                    store.record_failure(uname, ip)
                    store.audit.write(uname, ip, 'login_failed', '', False)
                    self._send(401, {'error': 'invalid username or password'}); return
                store.record_success(uname, ip)
                old_sid = self._cookies().get('air_session')
                if old_sid: store.revoke_session(old_sid)  # regenerate on login (fixation)
                sid, csrf = store.create_session(rec['username'], rec['role'])
                store.audit.write(rec['username'], ip, 'login', '', True)
                self._send(200, {'ok': True, 'username': rec['username'], 'role': rec['role'], 'csrf': csrf, 'must_change_pw': rec['must_change_pw']},
                           headers={'Set-Cookie': self._session_cookie_header(sid)}); return
            if path == '/auth/logout':
                if not self._host_ok(): self._send(403, {'error': 'host not allowed'}); return
                sid = self._cookies().get('air_session')
                if sid:
                    s = auth_store().get_session(sid)
                    auth_store().revoke_session(sid)
                    if s: auth_store().audit.write(s['username'], self._client_ip(), 'logout', '', True)
                self._send(200, {'ok': True}, headers={'Set-Cookie': ['air_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0',
                                                                      'air_token=; Path=/; HttpOnly; SameSite=Strict%s; Max-Age=0' % self._secure_attr()]}); return
            if path == '/auth/setup':
                if not self._host_ok(): self._send(403, {'error': 'host not allowed'}); return
                store = auth_store(); ip = self._client_ip()
                if store.users_exist():
                    self._send(403, {'error': 'setup is not available'}); return
                _skey = ('setup', ip)  # (#279): throttle setup-token guesses per client IP
                _rem = store.reserve_attempt_key(_skey)  # (#312): reserved before the token compare
                if _rem > 0:
                    self._send(429, {'error': 'too many failed attempts; try again later', 'retry_after': _rem}, headers={'Retry-After': str(_rem)}); return
                req = self._json_body() or {}
                if not _tok_eq(req.get('token', ''), self._cfg().get('auth_token', '')):
                    store.record_failure_key(_skey)
                    store.audit.write('', ip, 'setup_failed', '', False)  # (#279): failures are audited
                    self._send(401, {'error': 'invalid setup token'}); return
                # (#298): the first-admin create is atomic in Auth
                # -- the users_exist() fast path above is only a
                # shortcut; a concurrent setup that won the race
                # turns this into a 403, never a second admin.
                rec, err = store.create_first_admin(req.get('username', ''), req.get('password', ''))
                if err == 'setup is not available':
                    self._send(403, {'error': 'setup is not available'}); return
                if err: self._send(400, {'error': err}); return
                _old_sid = self._cookies().get('air_session')
                if _old_sid: store.revoke_session(_old_sid)  # (#279): setup signs out any pre-existing session
                sid, csrf = store.create_session(rec['username'], 'admin')
                store.audit.write(rec['username'], ip, 'setup', '', True)
                self._send(200, {'ok': True, 'username': rec['username'], 'role': 'admin', 'csrf': csrf},
                           headers={'Set-Cookie': self._session_cookie_header(sid)}); return
            if not self._guard(): return
            if path == '/auth/password':
                ident = self._ident
                if ident['kind'] != 'session':
                    self._send(400, {'error': 'password change requires a user session'}); return
                store = auth_store()
                _pkey = ('pwchange', ident['username'])  # (#279): throttle wrong-current guesses (own bucket)
                _rem = store.reserve_attempt_key(_pkey)  # (#312): reserved before the verify below
                if _rem > 0:
                    self._send(429, {'error': 'too many failed attempts; try again later', 'retry_after': _rem}, headers={'Retry-After': str(_rem)}); return
                req = self._json_body() or {}
                rec, _rh = store.verify_login(ident['username'], req.get('current', ''))
                if rec is None:
                    store.record_failure_key(_pkey)
                    self._send(401, {'error': 'current password is incorrect'}); return
                err = store.set_password(ident['username'], req.get('new', ''))
                if err: self._send(400, {'error': err}); return
                store.record_success_key(_pkey)
                store.revoke_other_sessions(ident['username'], ident.get('sid'))
                # (#279): rotate the caller's own session too -- the
                # pre-change session id must not survive a credential
                # change. The new csrf rides the response so the UI
                # can keep working without a reload.
                store.revoke_session(ident.get('sid'))
                sid, csrf = store.create_session(ident['username'], ident['role'])
                store.audit.write(ident['username'], self._client_ip(), 'password_change', '', True)
                self._send(200, {'ok': True, 'csrf': csrf}, headers={'Set-Cookie': self._session_cookie_header(sid)}); return
            if path == '/api/users':
                req = self._json_body() or {}
                rec, err = auth_store().create_user(req.get('username', ''), req.get('password', ''), req.get('role', 'viewer'), must_change_pw=True)
                if err: self._send(400, {'error': err}); return
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'user_add', rec['username'], True)
                self._send(200, {'ok': True, 'user': rec}); return
            _uparts = _path_parts(path)
            if len(_uparts) == 4 and _uparts[:2] == ['api', 'users'] and _uparts[3] == 'reset-password':
                name = _uparts[2]
                req = self._json_body() or {}
                err = auth_store().set_password(name, req.get('password', ''), must_change_pw=True)
                if err: self._send(404 if err == 'no such user' else 400, {'error': err}); return
                auth_store().revoke_user(name)
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'password_reset', name, True)
                self._send(200, {'ok': True}); return
            if path == '/api/token/rotate':
                with _cfg_rmw_lock:
                    cfg = self._cfg()
                    cfg['auth_token'] = secrets.token_hex(24)
                    save_config(cfg)
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'token_rotate', '', True)
                self._send(200, {'ok': True, 'auth_token': cfg['auth_token'],
                                 'warning': 'update the stored token in every plugin config'}); return
            if path == '/api/config':
                upd = self._json_body()
                _bad = _validate_config_update(upd)
                if _bad:
                    self._send(400, {'error': _bad[1], 'field': _bad[0]}); return
                if self._ident['role'] != 'admin':
                    for _sec in ('allowed_hosts', 'retention', 'auth'):
                        if _sec in upd:
                            self._send(403, {'error': 'forbidden: %s requires admin' % _sec}); return
                with _cfg_rmw_lock:
                    cfg = self._cfg()
                    llm = upd.get('llm') or {}
                    _key_cleared = False
                    if 'endpoint' in llm:
                        # (#312): a stored api_key was entered for
                        # the endpoint it was saved with. When the
                        # endpoint changes and the update carries
                        # no replacement key, clear the stored one
                        # -- it must never silently start flowing
                        # to a different endpoint. Picked over
                        # making llm.endpoint admin-only: POST
                        # /api/config is operator-level in the role
                        # matrix, so an admin-only endpoint would
                        # split the settings form across roles;
                        # clearing enforces the invariant for
                        # every editor, admins included.
                        if llm['endpoint'] != cfg['llm'].get('endpoint') and not llm.get('api_key'):
                            cfg['llm']['api_key'] = ''; _key_cleared = True
                        cfg['llm']['endpoint'] = llm['endpoint']
                    if 'model' in llm: cfg['llm']['model'] = llm['model']
                    if llm.get('api_key'): cfg['llm']['api_key'] = llm['api_key']
                    if llm.get('clear_api_key'): cfg['llm']['api_key'] = ''
                    rt = upd.get('routing') or {}
                    for k in ('mode', 'max_passes', 'work', 'no_tracks_on', 'layer_cost', 'strip_existing', 'engine_portfolio', 'layer_law_policy', 'reroute_window_cap', 'reroute_accept', 'reroute_margin', 'pass_advice', 'advice_regions', 'first_nets_policy', 'finish_signal_cap', 'finish_pour_cap', 'long_finish_cap', 'ilp_repair_cap', 'attempt_select', 'deterministic', 'route_open_only', 'finish_rip_walls', 'pair_negotiate', 'time_limit_s'):  # v1.9.6 (#40): Phase 1 keys were silently dropped; v1.12.2 (#171): the Phase 2 run actions
                        if k in rt: cfg['routing'][k] = rt[k]
                    if 'allowed_hosts' in upd: cfg['allowed_hosts'] = upd['allowed_hosts']
                    if 'retention' in upd: cfg['retention'] = upd['retention']
                    if isinstance(upd.get('auth'), dict):
                        acfg = cfg.setdefault('auth', {})
                        for k in ('legacy_token_login', 'cookie_secure', 'trust_proxy'):
                            if k in upd['auth']: acfg[k] = upd['auth'][k]
                    save_config(cfg)
                _names = _config_change_names(upd)
                if _key_cleared and 'llm.api_key' not in _names.split(','):
                    _names = (_names + ',llm.api_key') if _names else 'llm.api_key'  # the clear is an effect of the save; audit it too
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'config_save', _names, True)
                self._send(200, {'ok': True}); return
            if path == '/api/tracemaker/select':
                ver = (self._json_body() or {}).get('version', '')
                if ver not in tm_versions(): self._send(400, {'error': 'version not installed'}); return
                with _cfg_rmw_lock:
                    cfg = self._cfg(); cfg['tracemaker']['selected_version'] = ver; save_config(cfg)
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'tracemaker_select', ver, True)
                self._send(200, {'ok': True, 'selected': ver}); return
            if path == '/api/tracemaker/update':
                url = (self._json_body() or {}).get('url') or self._cfg().get('tracemaker', {}).get('url', '')
                res = tm_update(url)
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'tracemaker_update', str(res.get('version', '')), True)
                self._send(200, res); return
            if path == '/api/runs':
                # (#284): client input errors are 400, not 500 --
                # malformed JSON, a non-object body, and undecodable
                # base64 used to fall into the catch-all below.
                try: req = self._json_body()
                except _BodyTooLarge: raise  # (#311): the cap refusal is a 413, not a JSON error -- do_POST's catch-all maps it
                except Exception: self._send(400, {'error': 'request body must be valid JSON'}); return
                if not isinstance(req, dict):
                    self._send(400, {'error': 'request body must be a JSON object'}); return
                try:
                    board = base64.b64decode(req.get('board_b64') or '')
                    pro = base64.b64decode(req['pro_b64']) if req.get('pro_b64') else None
                    dru = base64.b64decode(req['dru_b64']) if req.get('dru_b64') else None
                except (ValueError, TypeError, binascii.Error):
                    self._send(400, {'error': 'board_b64/pro_b64/dru_b64 must be valid base64'}); return
                if not board: self._send(400, {'error': 'board_b64 required'}); return
                _ov = req.get('overrides') or {}
                if not isinstance(_ov, dict):
                    self._send(400, {'error': 'overrides must be a JSON object'}); return
                try:
                    jid, dup = submit_job(board, pro, req.get('board_name', 'board.kicad_pcb'), _ov, dru_bytes=dru)
                except _QueueFull as e:
                    self._send(429, {'error': str(e), 'retry_after': _QUEUE_RETRY_AFTER_S}, headers={'Retry-After': str(_QUEUE_RETRY_AFTER_S)}); return
                self._send(200, {'job_id': jid, 'duplicate': dup}); return
            if path.startswith('/api/runs/') and path.endswith('/cancel'):
                jid = path.split('/')[3]; rec = _jobs.get(jid)
                if not rec: self._send(404, {'error': 'no such job'}); return
                # S1 (backend-ui P0): only a queued or running job can
                # be cancelled -- the old code overwrote a finished
                # job's terminal status with 'cancelled' (only the UI
                # hiding the link masked it).
                # (#297): the status flip and the process lookup
                # are one atomic step against the worker's
                # registration (same lock) -- a cancel can no
                # longer slip between 'running' and _procs[jid].
                with _jobs_lock:
                    _st = rec.get('status')
                    if _st in ('queued', 'running'):
                        rec['status'] = 'cancelled'; proc = _procs.get(jid)
                    else:
                        proc = None
                if _st not in ('queued', 'running'):
                    self._send(409, {'error': 'job is not cancellable', 'status': _st}); return
                _write_status(jid)
                if proc:
                    try: os.killpg(os.getpgid(proc.pid), 15)
                    except Exception: pass
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'job_cancel', jid, True)
                self._send(200, {'ok': True}); return
            if path == '/api/selftest/run':
                ids = []
                try:
                    for f in sorted(os.listdir(selftest_dir())):
                        if f.endswith('.kicad_pcb'):
                            b = open(os.path.join(selftest_dir(), f), 'rb').read()
                            pro = None
                            pp = os.path.join(selftest_dir(), f.replace('.kicad_pcb', '.kicad_pro'))
                            if os.path.exists(pp): pro = open(pp, 'rb').read()
                            jid, _d = submit_job(b, pro, f, {'max_passes': 2}, kind='selftest')
                            ids.append(jid)
                except _QueueFull as e:
                    self._send(429, {'error': str(e), 'retry_after': _QUEUE_RETRY_AFTER_S}, headers={'Retry-After': str(_QUEUE_RETRY_AFTER_S)}); return
                self._send(200, {'job_ids': ids}); return
            if path == '/api/selftest/record':
                base = {}
                for row in selftest_status():
                    if row.get('last'): base[row['board']] = row['last']
                _atomic_write(os.path.join(DATA, 'selftest', 'baselines.json'), json.dumps(base, indent=1).encode())
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'baseline_record', '', True)
                self._send(200, {'ok': True, 'baselines': base}); return
            self._send(404, {'error': 'not found'})
        except _BodyError as e:
            self._send(400, {'error': str(e)})
        except _BodyTooLarge as e:
            self._send(413, {'error': str(e), 'limit_bytes': e.cap})
        except Exception as e:
            self._send(500, {'error': str(e)[:400]})

    def do_PATCH(self):
        self._body_taken = False
        if self.headers.get('Transfer-Encoding') is not None:
            self._refuse_te(); return
        path = urlparse(self.path).path
        try:
            if not self._guard(): return
            _uparts = _path_parts(path)
            if len(_uparts) == 3 and _uparts[:2] == ['api', 'users']:
                name = _uparts[2]
                req = self._json_body() or {}
                rec, err = auth_store().update_user(name, role=req.get('role'), disabled=req.get('disabled'))
                if err: self._send(400, {'error': err}); return
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'user_update', name, True)
                self._send(200, {'ok': True, 'user': rec}); return
            self._send(404, {'error': 'not found'})
        except _BodyError as e:
            self._send(400, {'error': str(e)})
        except _BodyTooLarge as e:
            self._send(413, {'error': str(e), 'limit_bytes': e.cap})
        except Exception as e:
            self._send(500, {'error': str(e)[:400]})

    def do_DELETE(self):
        self._body_taken = False
        if self.headers.get('Transfer-Encoding') is not None:
            self._refuse_te(); return
        path = urlparse(self.path).path
        try:
            if not self._guard(): return
            _uparts = _path_parts(path)
            if len(_uparts) == 3 and _uparts[:2] == ['api', 'users']:
                name = _uparts[2]
                err = auth_store().delete_user(name)
                if err: self._send(400, {'error': err}); return
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'user_delete', name, True)
                self._send(200, {'ok': True}); return
            if path == '/api/sessions/all':
                auth_store().revoke_all()
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'session_revoke', 'all', True)
                self._send(200, {'ok': True}); return
            if len(_uparts) == 4 and _uparts[:3] == ['api', 'sessions', 'user']:
                name = _uparts[3]
                auth_store().revoke_user(name)
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'session_revoke', name, True)
                self._send(200, {'ok': True}); return
            if len(_uparts) == 3 and _uparts[:2] == ['api', 'sessions']:
                pub = _uparts[2]
                auth_store().revoke_session_public(pub)  # (#273): public id, never the raw sid
                auth_store().audit.write(self._ident['username'], self._client_ip(), 'session_revoke', pub[:8], True)
                self._send(200, {'ok': True}); return
            self._send(404, {'error': 'not found'})
        except Exception as e:
            self._send(500, {'error': str(e)[:400]})

def _user_cli(args):
    # Recovery CLI (Phase 1): python3 server.py user add <name>
    # [--role R] | user passwd <name> | user list | user disable
    # <name>. Passwords are read via getpass, never from argv.
    # (refs #313 review): docker exec defaults to root now
    # that the image has no USER directive. A root-run CLI
    # rewrote users.json as root:root 0600; the server (uid
    # 1001) could not read it, #285 failed every login closed,
    # and the next server-side account write set the
    # unreadable file aside and lost every other account.
    # Drop to the server's uid BEFORE touching /data -- the
    # entrypoint's drop, shared via docker/privdrop.py.
    _privdrop.drop_privileges()
    import getpass
    store = auth_store()
    def _usage():
        print('usage: server.py user add <name> [--role admin|operator|viewer] | passwd <name> | list | disable <name>')
        sys.exit(2)
    if not args: _usage()
    cmd = args[0]
    if cmd == 'list':
        for u in store.list_users():
            print('%-20s %-9s %s' % (u['username'], u['role'], 'disabled' if u['disabled'] else 'enabled'))
        return
    if cmd not in ('add', 'passwd', 'disable') or len(args) < 2: _usage()
    name = args[1]
    if cmd == 'disable':
        rec, err = store.update_user(name, disabled=True)
        print(('disabled %s' % name) if not err else ('error: %s' % err))
        sys.exit(0 if not err else 1)
    pw = getpass.getpass('Password for %s: ' % name)
    if getpass.getpass('Repeat password: ') != pw:
        print('error: passwords do not match'); sys.exit(1)
    if cmd == 'passwd':
        err = store.set_password(name, pw)
        print(('password updated for %s' % name) if not err else ('error: %s' % err))
        sys.exit(0 if not err else 1)
    role = 'viewer'
    if '--role' in args:
        i = args.index('--role')
        if i + 1 < len(args): role = args[i + 1]
    rec, err = store.create_user(name, pw, role)
    print(('created %s (%s)' % (name, role)) if not err else ('error: %s' % err))
    sys.exit(0 if not err else 1)

# (#311): bound concurrent connections. ThreadingHTTPServer
# spawns a thread per connection with no ceiling, so a connection
# flood is an unbounded thread/memory flood. At the cap a new
# connection is answered 503 and closed -- it never queues a
# thread. 64 is far above this LAN backend's real concurrency
# (the plugin polls one run at a time; the web UI is a handful of
# browsers); job workers are subprocesses and unaffected.
# The global cap alone lets ONE client hold every slot: the
# handler timeout fires only on silence, so a slow (not silent)
# client keeps its slots alive indefinitely and the plugin is
# locked out with 503s. A per-client cap of 16 under the global
# 64, keyed on the socket peer address -- never the spoofable
# X-Forwarded-For -- means no single client can hold more than
# a quarter of the slots. Accounting is exact: a slot (global
# and per-IP) is taken in process_request before the handler
# thread starts and released in process_request_thread's finally,
# or in process_request itself if the thread never starts.
MAX_CONNECTIONS = 64
MAX_CONNECTIONS_PER_IP = 16

class BackendHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, *a, **kw):
        self._conn_slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._ip_lock = threading.Lock()
        self._ip_counts = {}
        super().__init__(*a, **kw)
    def _refuse_conn(self, request):
        try:
            body = b'{"error": "server busy: connection limit reached"}'
            request.sendall(b'HTTP/1.1 503 Service Unavailable\r\n'
                            b'Content-Type: application/json\r\n'
                            b'Content-Length: ' + str(len(body)).encode('ascii') + b'\r\n'
                            b'Retry-After: 1\r\nConnection: close\r\n\r\n' + body)
        except OSError: pass
        self.shutdown_request(request)
    def _release_conn(self, client_address):
        ip = client_address[0] if client_address else ''
        with self._ip_lock:
            n = self._ip_counts.get(ip, 0)
            if n <= 1: self._ip_counts.pop(ip, None)
            else: self._ip_counts[ip] = n - 1
        self._conn_slots.release()
    def process_request(self, request, client_address):
        ip = client_address[0] if client_address else ''
        if not self._conn_slots.acquire(blocking=False):
            self._refuse_conn(request); return
        with self._ip_lock:
            over_ip = self._ip_counts.get(ip, 0) >= MAX_CONNECTIONS_PER_IP
            if not over_ip: self._ip_counts[ip] = self._ip_counts.get(ip, 0) + 1
        if over_ip:
            self._conn_slots.release()
            self._refuse_conn(request); return
        try: super().process_request(request, client_address)
        except Exception:
            self._release_conn(client_address); raise
    def process_request_thread(self, request, client_address):
        try: super().process_request_thread(request, client_address)
        finally: self._release_conn(client_address)

def main():
    global _WORKERS
    os.makedirs(os.path.join(DATA, 'config'), exist_ok=True)
    os.makedirs(tm_root(), exist_ok=True)
    os.makedirs(runs_root(), exist_ok=True)
    os.makedirs(os.path.join(DATA, 'selftest'), exist_ok=True)
    cfg = load_config()
    _store = auth_store()
    _uname, _uerr = _store.bootstrap_from_env()
    if _uname: print('auth: created admin user %s from AIR_ADMIN_USER' % _uname, flush=True)
    elif _uerr: print('auth bootstrap failed: %s' % _uerr, flush=True)
    if not _store.users_exist():
        print('auth: no users configured -- first-run setup is available on the web page (auth_token-gated)', flush=True)
    _kicad_cli_version()  # v1.11.5 (#126): warm the /health cache at startup
    _load_existing_jobs()
    if not tm_versions() or tm_pinned_install_missing(cfg):
        # v1.12.2 (#173): the second disjunct is the in-band upgrade
        # of an existing volume -- the installed tree can hold a
        # different build reporting the same version string as the
        # pin, which the empty-volume test alone would keep forever.
        url = tm_bootstrap_url(cfg)
        if url:
            try:
                r = tm_update(url); print('TraceMaker bootstrap: installed %s' % r['version'], flush=True)
            except Exception as e:
                print('TraceMaker bootstrap failed: %s' % e, flush=True)
    nworkers = max(1, min(64, int(cfg.get('max_concurrent_jobs', 1))))  # ceiling 64 (was 8, 2026-11-22): config is the knob
    _WORKERS = nworkers
    for _ in range(nworkers):
        threading.Thread(target=_worker_loop, daemon=True).start()
    print('job workers: %d' % nworkers, flush=True)
    srv = BackendHTTPServer(('0.0.0.0', PORT), Handler)
    print('ai-router backend %s on :%d (data %s)' % (BACKEND_VERSION, PORT, DATA), flush=True)
    srv.serve_forever()

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'user':
        _user_cli(sys.argv[2:])
    else:
        main()
