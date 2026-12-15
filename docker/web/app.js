/*
Copyright (C) 2026 SiliconBrane Inc.

This file is part of KiCad AI Router.

KiCad AI Router is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

KiCad AI Router is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with KiCad AI Router. If not, see <https://www.gnu.org/licenses/>.

SPDX-License-Identifier: GPL-3.0-or-later
*/
/* AI Router backend web UI (Phases 2-3, backend-ui). Alpine.js app;
   every dynamic string reaches the DOM through x-text (never an
   HTML binding), and provenance text goes through prov() -- the
   line-join the legacy page used (#197); x-text itself supplies
   the safety the legacy page got from esc() (#283). */
'use strict';

function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
function prov(s){ return String(s == null ? '' : s).replace(/\s*\r?\n\s*/g, ' | '); }  // (#197, #283): provenance is multi-line text from an engine archive's PROVENANCE.txt -- join lines like the dialog does. NO esc(): every prov() binding is x-text, which never parses HTML; escaping here double-escapes (an & in the text showed as &amp;)
function fmtBytes(n){ if (n === undefined || n === null) return '—'; const u = ['B','KB','MB','GB','TB']; let i = 0; let v = Number(n); while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; } return v.toFixed(v >= 100 || i === 0 ? 0 : 1) + ' ' + u[i]; }
function fmtUptime(s){ if (s === undefined || s === null) return '—'; s = Number(s); const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return (d ? d + 'd ' : '') + h + 'h ' + m + 'm'; }
function fmtTime(s){ return s ? String(s).replace('T', ' ').slice(0, 19) : '—'; }
function shaPrefix(sha){ return sha ? String(sha).slice(0, 16) + '…' : '—'; }

const ADV_KEYS = [
  {key: 'engine_portfolio', label: 'Engine portfolio', type: 'text', help: 'Engine variants raced per pass, comma list (shipped default: tm_relax).'},
  {key: 'layer_law_policy', label: 'Layer-law policy', type: 'text', help: 'How layer bans and costs escalate across passes.'},
  {key: 'reroute_window_cap', label: 'Reroute window cap', type: 'int', help: 'Maximum nets in one reroute window.'},
  {key: 'reroute_accept', label: 'Reroute accept', type: 'text', help: 'Acceptance policy for reroute results.'},
  {key: 'reroute_margin', label: 'Reroute margin', type: 'int', help: 'Extra margin grown around a reroute window.'},
  {key: 'pass_advice', label: 'Pass advice', type: 'text', help: 'Advice payload forwarded to the router per pass (text or JSON).'},
  {key: 'advice_regions', label: 'Advice regions', type: 'text', help: 'Advice regions payload (text or JSON).'},
  {key: 'first_nets_policy', label: 'First-nets policy', type: 'text', help: 'Ordering policy for the first nets of a pass.'},
  {key: 'finish_signal_cap', label: 'Finish signal cap', type: 'int', help: 'Maximum signal nets per finish attempt.'},
  {key: 'finish_pour_cap', label: 'Finish pour cap', type: 'int', help: 'Maximum pour nets per finish attempt.'},
  {key: 'long_finish_cap', label: 'Long finish cap', type: 'int', help: 'Maximum nets in a long finish attempt.'},
  {key: 'ilp_repair_cap', label: 'ILP repair cap', type: 'int', help: 'Maximum nets per ILP repair round.'},
  {key: 'attempt_select', label: 'Attempt select', type: 'text', help: 'Attempt selection strategy for finish legs.'},
  {key: 'time_limit_s', label: 'Time limit (s)', type: 'int', help: 'Best-so-far deadline for a run, in seconds; 0 = no limit.'}
];
const ROLE_RANK = {viewer: 1, operator: 2, admin: 3};
let gateChart = null;  // Phase 3: dashboard gate-trend chart instance, kept off the reactive state (Chart.js objects do not belong in an Alpine proxy)

document.addEventListener('alpine:init', () => {
  Alpine.data('airApp', () => ({
    view: 'boot', section: 'dashboard', busy: false, theme: 'light',
    me: null, csrf: '', health: {}, sysinfo: {}, config: {},
    toasts: [], _toastSeq: 0, _poll: null,
    loginForm: {username: '', password: '', token: ''}, loginError: '', tokenError: '',
    setupForm: {token: '', username: '', password: ''}, setupError: '',
    pwForm: {current: '', next: ''}, pwError: '',
    form: {endpoint: '', model: '', apiKey: '', clearKey: false, keySet: false,
           mode: 'auto', maxPasses: 4, work: 40000000, ban: '', cost: '',
           strip: false, det: false, roo: false, frw: false, pn: false},
    advKeys: ADV_KEYS, advForm: {}, advLoaded: {}, saveMsg: '', saveOk: true,
    tm: {installed: [], pinned_sha256: '', url: ''}, tmMsg: '', tmOk: true,
    selftest: [], stMsg: '', stOk: true,
    jobs: [], jobFilter: {q: '', status: '', kind: ''}, jobPage: 1, jobPageSize: 15,
    confirmState: {title: '', body: '', confirmLabel: 'Confirm', danger: false, fn: null},
    detail: null, detailId: '', detailRaw: false, previewErr: false,
    logText: '', logOffset: 0, logEof: false, logFollow: true, logBusy: false,
    njFiles: {board: null, pro: null, dru: null}, njOverrides: '', njError: '', njDrag: false,
    secUsers: [], secSessions: [], auditEntries: [], auditMore: false,
    newUser: {username: '', password: '', role: 'viewer'}, secMsg: '', secOk: true,
    userPwForm: {username: '', password: ''}, userPwError: '',
    tokenMasked: '', rotatedToken: '', rotateText: '',
    hostsText: '', legacyChoice: 'auto', legacyRetired: false, legacyReason: '', proxyChoice: false, cookieChoice: false, notices: '', acctMsg: '', acctOk: true,

    async init() {
      try { const t = window.localStorage.getItem('air-theme'); if (t === 'dark' || t === 'light') this.theme = t; } catch (e) {}
      document.documentElement.setAttribute('data-bs-theme', this.theme);
      this._poll = window.setInterval(() => this.tick(), 4000);
      let needs = false;
      try { const r = await fetch('/auth/setup-status', {credentials: 'same-origin'}); if (r.ok) needs = !!(await r.json()).needs_setup; } catch (e) {}
      if (needs) { this.view = 'setup'; return; }
      await this.refreshMe();
      if (this.me) this.routeAfterAuth(); else this.view = 'login';
    },
    tick() {
      if (this.view !== 'app' || document.hidden) return;
      this.jobsLoad(true); this.healthLoad(true);
      if (this.section === 'jobdetail' && this.detailId) { this.detailLoad(); if (this.logFollow) this.logPoll(); }
    },
    go(section) {
      this.section = section;
      if (section === 'security') this.secLoad();
      if (section === 'about') this.aboutLoad();
      if (section === 'dashboard') this.drawGateChart();
    },
    routeAfterAuth() {
      // Phase 3: an account on a must-change password goes to the
      // forced change screen first; everyone else enters the app.
      if (this.me && this.me.kind === 'session' && this.me.must_change_pw) { this.view = 'forcepw'; return; }
      this.enterApp();
    },
    can(role) { return !!this.me && (ROLE_RANK[this.me.role] || 0) >= (ROLE_RANK[role] || 99); },
    toggleTheme() {
      this.theme = this.theme === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-bs-theme', this.theme);
      try { window.localStorage.setItem('air-theme', this.theme); } catch (e) {}
    },
    toast(text, kind) {
      const id = ++this._toastSeq;
      this.toasts.push({id: id, text: text, kind: kind || 'ok'});
      window.setTimeout(() => this.dropToast(id), 5000);
    },
    dropToast(id) { this.toasts = this.toasts.filter(t => t.id !== id); },
    askConfirm(title, body, confirmLabel, danger, fn) {
      this.confirmState = {title: title, body: body, confirmLabel: confirmLabel, danger: !!danger, fn: fn};
      window.bootstrap.Modal.getOrCreateInstance(document.getElementById('confirmModal')).show();
    },
    confirmYes() {
      const fn = this.confirmState.fn;
      window.bootstrap.Modal.getOrCreateInstance(document.getElementById('confirmModal')).hide();
      if (fn) fn();
    },
    async api(path, opts) {
      opts = opts || {};
      const headers = Object.assign({}, opts.headers || {});
      if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
      if (opts.method && opts.method !== 'GET' && this.csrf) headers['X-AIR-CSRF'] = this.csrf;
      let r;
      try { r = await fetch(path, Object.assign({}, opts, {headers: headers, credentials: 'same-origin'})); }
      catch (e) { if (!opts.quiet) this.toast('Network error: ' + e.message, 'err'); throw e; }
      if (r.status === 401 && this.view === 'app') { this.view = 'login'; this.loginError = 'Session expired — sign in again.'; }
      if (r.status === 403 && !opts.quiet) { const j = await r.clone().json().catch(() => ({})); this.toast(j.error || 'Forbidden: your role cannot do that.', 'err'); }
      return r;
    },
    async refreshMe() {
      try { const r = await fetch('/auth/me', {credentials: 'same-origin'});
        if (r.ok) { this.me = await r.json(); this.csrf = this.me.csrf || ''; this.legacyRetired = !!this.me.legacy_token_login_retired; this.legacyReason = this.me.legacy_token_login_reason || ''; }
        else { this.me = null; this.csrf = ''; }
      } catch (e) { this.me = null; this.csrf = ''; }
    },
    enterApp() {
      this.view = 'app';
      this.healthLoad(); this.sysLoad(); this.loadConfig(); this.tmLoad(); this.stLoad(); this.jobsLoad();
    },
    async doLogin() {
      this.loginError = ''; this.busy = true;
      try {
        const r = await fetch('/auth/login', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({username: this.loginForm.username, password: this.loginForm.password})});
        const j = await r.json().catch(() => ({}));
        if (r.status === 429) { this.loginError = 'Too many failed attempts — try again in about ' + Math.max(1, Math.ceil((j.retry_after || 900) / 60)) + ' min.'; return; }
        if (!r.ok) { this.loginError = j.error || 'Sign-in failed.'; return; }
        this.csrf = j.csrf || '';
        this.loginForm.password = '';
        await this.refreshMe();
        this.routeAfterAuth();
      } finally { this.busy = false; }
    },
    async doTokenLogin() {
      this.tokenError = ''; this.busy = true;
      try {
        const r = await fetch('/login', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({token: this.loginForm.token})});
        const j = await r.json().catch(() => ({}));
        if (!r.ok) { this.tokenError = j.error || 'Bad token.'; return; }
        this.loginForm.token = '';
        await this.refreshMe();
        if (this.me) this.routeAfterAuth(); else this.tokenError = 'Token accepted but no session could be established.';
      } finally { this.busy = false; }
    },
    async doSetup() {
      this.setupError = ''; this.busy = true;
      try {
        const r = await fetch('/auth/setup', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({token: this.setupForm.token, username: this.setupForm.username, password: this.setupForm.password})});
        const j = await r.json().catch(() => ({}));
        if (!r.ok) { this.setupError = j.error || 'Setup failed.'; return; }
        this.csrf = j.csrf || '';
        this.setupForm = {token: '', username: '', password: ''};
        await this.refreshMe();
        this.routeAfterAuth();
        this.toast('Administrator account created');
      } finally { this.busy = false; }
    },
    async doLogout() {
      try { await this.api('/auth/logout', {method: 'POST', body: '{}', quiet: true}); } catch (e) {}
      this.me = null; this.csrf = ''; this.view = 'login'; this.loginError = '';
    },
    openPassword() {
      this.pwForm = {current: '', next: ''}; this.pwError = '';
      window.bootstrap.Modal.getOrCreateInstance(document.getElementById('pwModal')).show();
    },
    async doPassword() {
      this.pwError = ''; this.busy = true;
      try {
        const r = await this.api('/auth/password', {method: 'POST', body: JSON.stringify({current: this.pwForm.current, new: this.pwForm.next}), quiet: true});
        const j = await r.json().catch(() => ({}));
        if (!r.ok) { this.pwError = j.error || 'Password change failed.'; return; }
        if (j.csrf) this.csrf = j.csrf;  // (#279): the change rotated the session; adopt its csrf
        window.bootstrap.Modal.getOrCreateInstance(document.getElementById('pwModal')).hide();
        if (this.me) this.me.must_change_pw = false;
        this.toast('Password changed');
        if (this.view === 'forcepw') { await this.refreshMe(); this.enterApp(); }
      } finally { this.busy = false; }
    },
    async healthLoad(quiet) {
      try { const r = await this.api('/health', {quiet: quiet}); if (r.ok) this.health = await r.json(); } catch (e) {}
    },
    async sysLoad() {
      try { const r = await this.api('/api/system', {quiet: true}); if (r.ok) this.sysinfo = await r.json(); } catch (e) {}
    },
    diskPct() { return this.sysinfo.disk_total ? Math.round(100 * this.sysinfo.disk_used / this.sysinfo.disk_total) : 0; },
    flagOff(key) {  // Step 2 hold round: /health carries the selected engine's probed opt-in flag support; false = the engine lacks the flag (its box disables). No probe result (null) leaves the box enabled -- the pipeline's run-time gate decides.
      const s = this.health && this.health.engine_flag_support;
      return !!(s && s[key] === false);
    },
    pinBadge() {
      const pin = this.tm.pinned_sha256, sel = this.health.tracemaker_selected_sha256;
      if (!pin) return {text: 'no pin', cls: 'text-bg-secondary'};
      if (sel && sel === pin) return {text: 'pinned', cls: 'text-bg-success'};
      return {text: 'unpinned', cls: 'text-bg-warning'};
    },

    async loadConfig() {
      const r = await this.api('/api/config', {quiet: true});
      if (!r.ok) return;
      const c = await r.json();
      this.config = c;
      const rt = c.routing || {}, llm = c.llm || {};
      this.form.endpoint = llm.endpoint || '';
      this.form.model = llm.model || '';
      this.form.keySet = !!llm.api_key_set;
      this.form.apiKey = ''; this.form.clearKey = false;
      this.form.mode = rt.mode || 'auto';
      this.form.maxPasses = (rt.max_passes === undefined ? 4 : rt.max_passes);
      this.form.work = (rt.work === undefined ? 40000000 : rt.work);
      this.form.ban = rt.no_tracks_on || '';
      this.form.cost = rt.layer_cost || '';
      this.form.strip = !!rt.strip_existing;
      this.form.det = !!rt.deterministic;
      this.form.roo = !!rt.route_open_only;
      this.form.frw = !!rt.finish_rip_walls;
      this.form.pn = !!rt.pair_negotiate;
      this.advLoaded = {}; this.advForm = {};
      for (const k of this.advKeys) {
        const v = rt[k.key];
        this.advLoaded[k.key] = v;
        this.advForm[k.key] = v === undefined ? '' : (typeof v === 'object' ? JSON.stringify(v) : String(v));
      }
      this.applyDetState(); this.applyRooState();
    },
    applyDetState() { if (this.form.mode === 'llm') { this.form.det = false; } },  // (#185): llm + deterministic is the poisoned pair -- clear it like the dialog does; the control is also :disabled in that state
    applyRooState() { if (this.form.roo) { this.form.strip = false; } },  // finish-this-board never strips; the strip control is also :disabled while roo is on
    advPlaceholder(k) { return this.advLoaded[k.key] === undefined ? 'default (not set)' : ''; },
    advState(key) {
      const v = this.advLoaded[key];
      if (v === undefined) return 'default';
      const s = typeof v === 'object' ? JSON.stringify(v) : String(v);
      return 'saved: ' + (s.length > 40 ? s.slice(0, 40) + '…' : s);
    },
    async saveSettings() {
      this.saveMsg = ''; this.busy = true;
      try {
        const routing = {
          mode: this.form.mode,
          max_passes: this.form.maxPasses,
          work: this.form.work,
          no_tracks_on: this.form.ban,
          layer_cost: this.form.cost,
          strip_existing: this.form.strip,
          deterministic: this.form.det,
          route_open_only: this.form.roo,
          finish_rip_walls: this.form.frw,
          pair_negotiate: this.form.pn
        };
        const skipped = [];
        for (const k of this.advKeys) {
          const raw = String(this.advForm[k.key] === undefined ? '' : this.advForm[k.key]).trim();
          const loaded = this.advLoaded[k.key];
          const loadedStr = loaded === undefined ? '' : (typeof loaded === 'object' ? JSON.stringify(loaded) : String(loaded));
          if (raw === loadedStr) continue;  // unchanged -- never write a value the operator did not set
          if (raw === '') { skipped.push(k.key); continue; }  // the API has no key-delete; clearing a saved advanced key stays a config.json edit
          let val;
          if (typeof loaded === 'number' || (loaded === undefined && k.type === 'int')) {
            val = Number(raw);
            if (!Number.isFinite(val)) { this.saveOk = false; this.saveMsg = k.key + ': not a number'; return; }
          } else if (typeof loaded === 'boolean') { val = raw === 'true'; }
          else if (typeof loaded === 'object' && loaded !== null) {
            try { val = JSON.parse(raw); } catch (e) { this.saveOk = false; this.saveMsg = k.key + ': invalid JSON'; return; }
          } else val = raw;
          routing[k.key] = val;
        }
        const body = {llm: {endpoint: this.form.endpoint, model: this.form.model, api_key: this.form.apiKey, clear_api_key: this.form.clearKey}, routing: routing};
        const r = await this.api('/api/config', {method: 'POST', body: JSON.stringify(body), quiet: true});
        const j = await r.json().catch(() => ({}));
        if (!r.ok) { this.saveOk = false; this.saveMsg = (j.field ? j.field + ': ' : '') + (j.error || ('Save failed (' + r.status + ')')); return; }
        await this.loadConfig();
        this.saveOk = true;
        this.saveMsg = 'Saved.' + (skipped.length ? ' (clearing a saved advanced key is not sent — edit config.json: ' + skipped.join(', ') + ')' : '');
        this.toast('Settings saved');
      } finally { this.busy = false; }
    },

    async tmLoad() {
      const r = await this.api('/api/tracemaker', {quiet: true});
      if (r.ok) this.tm = await r.json();
    },
    tmSelectAsk(version) {
      this.askConfirm('Set active TraceMaker', 'Make TraceMaker ' + version + ' the active engine version?', 'Set active', false, () => this.tmSelect(version));
    },
    async tmSelect(version) {
      const r = await this.api('/api/tracemaker/select', {method: 'POST', body: JSON.stringify({version: version}), quiet: true});
      const j = await r.json().catch(() => ({}));
      this.tmOk = r.ok; this.tmMsg = r.ok ? 'Active version: ' + version : (j.error || 'Select failed');
      this.tmLoad(); this.healthLoad(true);
    },
    async tmUpdate() {
      this.tmMsg = 'Downloading and smoke-testing… (can take a minute)'; this.tmOk = true; this.busy = true;
      try {
        const r = await this.api('/api/tracemaker/update', {method: 'POST', body: JSON.stringify({url: this.tm.url}), quiet: true});
        const j = await r.json().catch(() => ({}));
        this.tmOk = r.ok;
        this.tmMsg = r.ok ? 'Installed TraceMaker ' + j.version + ' · sha256 ' + shaPrefix(j.sha256) : 'Update failed: ' + (j.error || r.status);
        this.tmLoad();
      } finally { this.busy = false; }
    },

    async stLoad() {
      const r = await this.api('/api/selftest', {quiet: true});
      if (r.ok) this.selftest = await r.json();
    },
    stCell(x) { return x ? (x.unconnected_total + ' unc / ' + x.split_nets + ' split') : '—'; },
    stSummary() {
      const s = {pass: 0, drift: 0, other: 0};
      for (const r of this.selftest) { if (r.verdict === 'PASS') s.pass++; else if (r.verdict === 'DRIFT') s.drift++; else s.other++; }
      return s;
    },
    async stRun() {
      const r = await this.api('/api/selftest/run', {method: 'POST', body: '{}', quiet: true});
      this.stOk = r.ok; this.stMsg = r.ok ? 'Self-test queued — results appear as jobs finish.' : 'Failed to queue';
      this.jobsLoad(true);
    },
    stRecordAsk() {
      const lines = ['Record the current results as the new baselines?'];
      for (const r of this.selftest) if (r.last) lines.push(r.board + ': ' + this.stCell(r.baseline) + ' → ' + this.stCell(r.last));
      this.askConfirm('Record baselines', lines.join('\n'), 'Record baselines', true, () => this.stRecord());
    },
    async stRecord() {
      const r = await this.api('/api/selftest/record', {method: 'POST', body: '{}', quiet: true});
      this.stOk = r.ok; this.stMsg = r.ok ? 'Baselines recorded from the latest results.' : 'Record failed';
      this.stLoad();
    },

    async jobsLoad(quiet) {
      try { const r = await this.api('/api/runs', {quiet: quiet}); if (r.ok) { this.jobs = await r.json(); this.drawGateChart(); } } catch (e) {}
    },
    filteredJobs() {
      const q = this.jobFilter.q.trim().toLowerCase();
      return this.jobs.filter(r =>
        (!q || String(r.board_name || '').toLowerCase().includes(q)) &&
        (!this.jobFilter.status || r.status === this.jobFilter.status) &&
        (!this.jobFilter.kind || r.kind === this.jobFilter.kind));
    },
    jobPages() { return Math.max(1, Math.ceil(this.filteredJobs().length / this.jobPageSize)); },
    pagedJobs() {
      const all = this.filteredJobs();
      const p = Math.min(this.jobPage, Math.max(1, Math.ceil(all.length / this.jobPageSize)));
      return all.slice((p - 1) * this.jobPageSize, p * this.jobPageSize);
    },
    statusBadge(s) { return {'done': 'text-bg-success', 'running': 'text-bg-primary', 'queued': 'text-bg-secondary', 'failed': 'text-bg-danger', 'cancelled': 'text-bg-warning'}[s] || 'text-bg-secondary'; },
    gateText(r) { const g = r.gate; return g ? ((g.unconnected_total === undefined ? '—' : g.unconnected_total) + ' unc') : '—'; },
    gateNum(r, k) { const g = r.gate; return g && g[k] !== undefined && g[k] !== null ? g[k] : '—'; },
    gateSplits(r) { const g = r.gate; if (!g || g.split_nets === undefined || g.split_nets === null) return '—'; return Array.isArray(g.split_nets) ? g.split_nets.length : g.split_nets; },
    gateBanned(r) { const g = r.gate; if (!g) return '—'; const v = (g.banned_layer_tracks_delta === undefined || g.banned_layer_tracks_delta === null) ? g.banned_layer_tracks : g.banned_layer_tracks_delta; return v === undefined || v === null ? '—' : v; },
    jobCancelAsk(r) {
      this.askConfirm('Cancel job', 'Cancel the ' + r.status + ' job for ' + r.board_name + '?', 'Cancel job', true, () => this.jobCancel(r.id));
    },
    async jobCancel(id) {
      const r = await this.api('/api/runs/' + id + '/cancel', {method: 'POST', body: '{}', quiet: true});
      if (r.ok) this.toast('Job cancelled');
      else if (r.status === 409) this.toast('Job is no longer cancellable (already finished)', 'err');
      else this.toast('Cancel failed (' + r.status + ')', 'err');
      this.jobsLoad(true);
    },
    // ------------------------------------------------ Phase 3: job detail
    async openJob(id) {
      this.detailId = id; this.section = 'jobdetail'; this.detail = null;
      this.previewErr = false; this.detailRaw = false;
      this.logText = ''; this.logOffset = 0; this.logEof = false; this.logFollow = true;
      await this.detailLoad();
      this.logPoll();
    },
    async detailLoad() {
      if (!this.detailId) return;
      try { const r = await this.api('/api/runs/' + this.detailId, {quiet: true}); if (r.ok) this.detail = await r.json(); } catch (e) {}
    },
    async logPoll() {
      // Tail-follow on the chunked log endpoint: follow next_offset
      // until eof (bounded passes per poll), never re-reading what
      // is already on screen.
      if (this.logBusy || !this.detailId) return;
      this.logBusy = true;
      try {
        for (let i = 0; i < 8; i++) {
          const r = await this.api('/api/runs/' + this.detailId + '/log?offset=' + this.logOffset + '&limit=65536', {quiet: true});
          if (!r.ok) break;
          const j = await r.json();
          if (j.data) this.logText += j.data;
          this.logOffset = j.next_offset; this.logEof = j.eof;
          if (j.eof || !j.data) break;
        }
        if (this.logText.length > 262144) this.logText = '…(earlier log lines dropped from this view)…\n' + this.logText.slice(-200000);
      } catch (e) {}
      this.logBusy = false;
      if (this.logFollow) { const el = document.getElementById('jobLog'); if (el) el.scrollTop = el.scrollHeight; }
    },
    logClear() { this.logText = ''; },
    fmtVal(v) { if (v === null || v === undefined) return '—'; return typeof v === 'object' ? JSON.stringify(v) : String(v); },
    ledgerRows() { const l = this.detail && this.detail.ledger; if (!l) return []; return Array.isArray(l) ? l.slice(0, 200) : [l]; },
    ledgerCols() {
      const cols = [];
      for (const row of this.ledgerRows()) if (row && typeof row === 'object') for (const k of Object.keys(row)) if (!cols.includes(k)) cols.push(k);
      return cols.slice(0, 8);
    },
    splitNames() { const g = this.detail && this.detail.gate; return g && Array.isArray(g.split_nets) ? g.split_nets.join(', ') : ''; },
    nn(v) { return v === undefined || v === null ? '—' : v; },  // CSP build: the template parser has no ?? operator -- nullish display lives here instead
    ovCount() { const o = this.detail && this.detail.overrides; return o ? Object.keys(o).length : 0; },  // CSP build: no global Object in template expressions
    ledgerJson() { const l = this.detail && this.detail.ledger; return l ? JSON.stringify(l, null, 2) : ''; },

    // ------------------------------------------------ Phase 3: new job
    njDrop(ev) { this.njDrag = false; this.njTake(ev.dataTransfer.files); },
    njPick(ev) { this.njTake(ev.target.files); ev.target.value = ''; },
    njTake(fileList) {
      this.njError = '';
      for (const f of fileList) {
        if (f.name.endsWith('.kicad_pcb')) this.njFiles.board = f;
        else if (f.name.endsWith('.kicad_pro')) this.njFiles.pro = f;
        else if (f.name.endsWith('.kicad_dru')) this.njFiles.dru = f;
        else this.njError = 'Ignored ' + f.name + ' — only .kicad_pcb / .kicad_pro / .kicad_dru are used.';
      }
    },
    njB64(file) {
      return new Promise((resolve, reject) => {
        const rd = new FileReader();
        rd.onload = () => resolve(String(rd.result).split(',', 2)[1] || '');
        rd.onerror = () => reject(rd.error || new Error('file read failed'));
        rd.readAsDataURL(file);
      });
    },
    async njSubmit() {
      this.njError = ''; this.busy = true;
      try {
        let overrides = {};
        const raw = this.njOverrides.trim();
        if (raw) {
          try { overrides = JSON.parse(raw); } catch (e) { this.njError = 'Overrides are not valid JSON: ' + e.message; return; }
          if (!overrides || typeof overrides !== 'object' || Array.isArray(overrides)) { this.njError = 'Overrides must be a JSON object.'; return; }
        }
        const total = (this.njFiles.board ? this.njFiles.board.size : 0) + (this.njFiles.pro ? this.njFiles.pro.size : 0) + (this.njFiles.dru ? this.njFiles.dru.size : 0);
        if (Math.ceil(total / 3) * 4 + raw.length + 512 > 200 * 1024 * 1024) { this.njError = 'Too large: the encoded request would exceed the server cap of 200 MB.'; return; }
        const body = {board_name: this.njFiles.board.name, overrides: overrides, board_b64: await this.njB64(this.njFiles.board)};
        if (this.njFiles.pro) body.pro_b64 = await this.njB64(this.njFiles.pro);
        if (this.njFiles.dru) body.dru_b64 = await this.njB64(this.njFiles.dru);
        const r = await this.api('/api/runs', {method: 'POST', body: JSON.stringify(body), quiet: true});
        const j = await r.json().catch(() => ({}));
        if (!r.ok) { this.njError = j.error || ('Submit failed (' + r.status + ')'); return; }
        this.toast(j.duplicate ? 'That board is already queued or running — showing the existing job' : 'Job submitted');
        this.njFiles = {board: null, pro: null, dru: null}; this.njOverrides = '';
        this.jobsLoad(true);
        this.openJob(j.job_id);
      } finally { this.busy = false; }
    },

    // ------------------------------------------------ Phase 3: security & account
    async secLoad() {
      if (!this.can('admin')) return;
      // (#289): the four independent fetches run in parallel --
      // sequentially they stacked four round-trips before the
      // view settled (and before its screenshot could be taken).
      const [ru, rs, rt, rc] = await Promise.all([
        this.api('/api/users', {quiet: true}),
        this.api('/api/sessions', {quiet: true}),
        this.api('/api/token', {quiet: true}),
        this.api('/api/config', {quiet: true}),
      ]);
      if (ru.ok) this.secUsers = (await ru.json()).users || [];
      if (rs.ok) this.secSessions = (await rs.json()).sessions || [];
      if (rt.ok) this.tokenMasked = (await rt.json()).masked || '';
      if (rc.ok) {
        const c = await rc.json();
        this.hostsText = (c.allowed_hosts || []).join('\n');
        const lv = (c.auth || {}).legacy_token_login;
        this.legacyChoice = (lv === null || lv === undefined) ? 'auto' : (lv ? 'on' : 'off');
        this.proxyChoice = !!(c.auth || {}).trust_proxy;
        this.cookieChoice = !!(c.auth || {}).cookie_secure;
      }
      this.auditEntries = []; this.auditMore = false;
      await this.auditLoad();
    },
    async auditLoad() {
      let path = '/api/audit?limit=100';
      if (this.auditEntries.length) path += '&before=' + encodeURIComponent(this.auditEntries[this.auditEntries.length - 1].seq);  // (#287): page on the entry sequence, not its second-granularity ts
      const r = await this.api(path, {quiet: true});
      if (!r.ok) return;
      const rows = (await r.json()).entries || [];
      this.auditEntries = this.auditEntries.concat(rows);
      this.auditMore = rows.length === 100;
    },
    fmtEpoch(s) { return (s === undefined || s === null) ? '—' : new Date(Number(s) * 1000).toLocaleString(); },
    fmtIdle(s) { s = Number(s || 0); if (s < 90) return s + 's'; if (s < 5400) return Math.round(s / 60) + 'm'; return (Math.round(s / 360) / 10) + 'h'; },
    async userAdd() {
      const name = this.newUser.username;
      const r = await this.api('/api/users', {method: 'POST', body: JSON.stringify(this.newUser), quiet: true});
      const j = await r.json().catch(() => ({}));
      this.secOk = r.ok;
      this.secMsg = r.ok ? 'User ' + name + ' created — they must change the password at first sign-in.' : (j.error || 'Add user failed');
      if (r.ok) { this.newUser = {username: '', password: '', role: 'viewer'}; this.secLoad(); }
    },
    async userSetRole(u, role) {
      const r = await this.api('/api/users/' + encodeURIComponent(u.username), {method: 'PATCH', body: JSON.stringify({role: role}), quiet: true});
      const j = await r.json().catch(() => ({}));
      this.secOk = r.ok; this.secMsg = r.ok ? 'Role of ' + u.username + ' is now ' + role + '.' : (j.error || 'Role update failed');
      this.secLoad();
    },
    async userToggleDisabled(u) {
      const r = await this.api('/api/users/' + encodeURIComponent(u.username), {method: 'PATCH', body: JSON.stringify({disabled: !u.disabled}), quiet: true});
      const j = await r.json().catch(() => ({}));
      this.secOk = r.ok; this.secMsg = r.ok ? u.username + (u.disabled ? ' enabled.' : ' disabled.') : (j.error || 'Update failed');
      this.secLoad();
    },
    userResetAsk(u) {
      this.userPwForm = {username: u.username, password: ''}; this.userPwError = '';
      window.bootstrap.Modal.getOrCreateInstance(document.getElementById('userPwModal')).show();
    },
    async userResetDo() {
      const name = this.userPwForm.username;
      const r = await this.api('/api/users/' + encodeURIComponent(name) + '/reset-password', {method: 'POST', body: JSON.stringify({password: this.userPwForm.password}), quiet: true});
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { this.userPwError = j.error || 'Reset failed'; return; }
      window.bootstrap.Modal.getOrCreateInstance(document.getElementById('userPwModal')).hide();
      this.toast('Password reset for ' + name + ' — their sessions were revoked');
      this.secLoad();
    },
    userDeleteAsk(u) { this.askConfirm('Delete user', 'Delete the account ' + u.username + '? This cannot be undone.', 'Delete user', true, () => this.userDelete(u)); },
    async userDelete(u) {
      const r = await this.api('/api/users/' + encodeURIComponent(u.username), {method: 'DELETE', quiet: true});
      const j = await r.json().catch(() => ({}));
      this.secOk = r.ok; this.secMsg = r.ok ? 'User ' + u.username + ' deleted.' : (j.error || 'Delete failed');
      this.secLoad();
    },
    async sessRevoke(id) {
      const r = await this.api('/api/sessions/' + encodeURIComponent(id), {method: 'DELETE', quiet: true});
      if (r.ok) this.toast('Session revoked');
      this.secLoad();
    },
    sessRevokeUserAsk(name) { this.askConfirm('Revoke sessions', 'Sign out ' + name + ' on every device?', 'Revoke sessions', true, async () => { await this.api('/api/sessions/user/' + encodeURIComponent(name), {method: 'DELETE', quiet: true}); this.secLoad(); }); },
    sessRevokeAllAsk() { this.askConfirm('Revoke all sessions', 'Sign out every user, including yourself?', 'Revoke all', true, async () => { await this.api('/api/sessions/all', {method: 'DELETE', quiet: true}); this.secLoad(); }); },
    tokenRotateAsk() {
      this.rotateText = '';
      window.bootstrap.Modal.getOrCreateInstance(document.getElementById('rotateModal')).show();
    },
    async tokenRotateDo() {
      window.bootstrap.Modal.getOrCreateInstance(document.getElementById('rotateModal')).hide();
      const r = await this.api('/api/token/rotate', {method: 'POST', body: '{}', quiet: true});
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { this.toast('Token rotate failed (' + r.status + ')', 'err'); return; }
      this.rotatedToken = j.auth_token || '';
      this.toast('API token rotated — update every plugin config');
      this.secLoad();
    },
    async secAccessSave() {
      const hosts = this.hostsText.split('\n').map(s => s.trim()).filter(s => s.length);
      const lv = this.legacyChoice === 'auto' ? null : this.legacyChoice === 'on';
      const r = await this.api('/api/config', {method: 'POST', body: JSON.stringify({allowed_hosts: hosts, auth: {legacy_token_login: lv, trust_proxy: this.proxyChoice, cookie_secure: this.cookieChoice}}), quiet: true});
      const j = await r.json().catch(() => ({}));
      this.secOk = r.ok;
      this.secMsg = r.ok ? 'Access settings saved.' : ((j.field ? j.field + ': ' : '') + (j.error || 'Save failed'));
      if (r.ok) this.secLoad();
    },
    async doPasswordInline() {
      this.acctMsg = ''; this.busy = true;
      try {
        const r = await this.api('/auth/password', {method: 'POST', body: JSON.stringify({current: this.pwForm.current, new: this.pwForm.next}), quiet: true});
        const j = await r.json().catch(() => ({}));
        this.acctOk = r.ok;
        if (r.ok && j.csrf) this.csrf = j.csrf;  // (#279): adopt the rotated session's csrf
        this.acctMsg = r.ok ? 'Password changed.' : (j.error || 'Password change failed.');
        if (r.ok) { this.pwForm = {current: '', next: ''}; if (this.me) this.me.must_change_pw = false; }
      } finally { this.busy = false; }
    },
    async aboutLoad() {
      if (this.notices) return;
      try { const r = await fetch('/static/THIRD_PARTY_NOTICES.md', {credentials: 'same-origin'}); if (r.ok) this.notices = await r.text(); } catch (e) {}
    },

    // ------------------------------------------------ Phase 3: gate-trend chart
    gateTrend() {
      // Finished jobs with a gate record, oldest first, capped at
      // the 40 most recent -- the jobs list the dashboard already
      // polls, so the chart needs no extra endpoint.
      return this.jobs.filter(r => r.status === 'done' && r.gate && r.gate.unconnected_total !== undefined && r.gate.unconnected_total !== null)
        .slice().reverse().slice(-40);
    },
    drawGateChart() {
      const cv = document.getElementById('gateChart');
      if (!cv || !window.Chart) return;
      const rows = this.gateTrend();
      if (rows.length < 2) { if (gateChart) { gateChart.destroy(); gateChart = null; } return; }
      const labels = rows.map(r => (r.board_name || '') + ' · ' + fmtTime(r.created));
      const data = rows.map(r => r.gate.unconnected_total);
      if (gateChart) { gateChart.data.labels = labels; gateChart.data.datasets[0].data = data; gateChart.update(); return; }
      gateChart = new window.Chart(cv, {type: 'line',
        data: {labels: labels, datasets: [{label: 'Unconnected', data: data, borderColor: '#0d6efd', backgroundColor: 'rgba(13,110,253,.15)', fill: true, tension: 0.2, pointRadius: 2}]},
        options: {responsive: true, maintainAspectRatio: false, scales: {y: {beginAtZero: true, ticks: {precision: 0}}}, plugins: {legend: {display: false}}}});
    },
    fmtBytes: fmtBytes, fmtUptime: fmtUptime, fmtTime: fmtTime, shaPrefix: shaPrefix, prov: prov, esc: esc
  }));
});
