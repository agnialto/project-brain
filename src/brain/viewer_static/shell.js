/* Project Brain app screens. Active only inside the desktop app window (window.pywebview); in a normal browser this
   file does nothing. Management actions go through the in-process bridge, never over HTTP. */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const TABS = ['projects', 'add', 'connect', 'health', 'settings'];
  const EDITORS = [['claude-code', 'Claude Code'], ['cursor', 'Cursor'], ['antigravity', 'Antigravity'], ['claude-app', 'Claude app']];
  const W = { projects: [], add: { step: 'folder' }, notice: '' };

  function bridge(name) {
    const args = Array.prototype.slice.call(arguments, 1);
    return window.pywebview.api[name].apply(null, args).catch((e) => ({ ok: false, error: String(e && e.message || e) }));
  }
  function say(el, msg, isError) {
    el.textContent = msg || '';
    el.hidden = !msg;
    el.classList.toggle('error', !!isError);
  }
  let noticeTimer = null;
  function notice(msg, isError) {
    say($('app-notice'), msg, isError);
    clearTimeout(noticeTimer);
    if (msg && !isError) { noticeTimer = setTimeout(() => { say($('app-notice'), ''); }, 7000); }
  }
  const skeleton = '<div class="skeleton line"></div><div class="skeleton block"></div><div class="skeleton block"></div>';
  const enter = (el) => { if (window.__brainEnter) { window.__brainEnter(el); } };

  function showApp(name) {
    ['graph', 'brief', 'review', 'doctor'].forEach((t) => { $('tab-' + t).hidden = true; $('tabbtn-' + t).setAttribute('aria-selected', 'false'); });
    TABS.forEach((t) => { const on = t === name; $('tab-' + t).hidden = !on; $('tabbtn-' + t).setAttribute('aria-selected', on ? 'true' : 'false'); });
    notice('');
    const body = $('tab-' + name);
    if (name !== 'add' && name !== 'settings') { body.innerHTML = skeleton; }
    enter(body);
    ({ projects: renderProjects, add: renderAdd, connect: renderConnect, health: renderHealth, settings: renderSettings })[name]();
  }
  function hideApp() { TABS.forEach((t) => { $('tab-' + t).hidden = true; $('tabbtn-' + t).setAttribute('aria-selected', 'false'); }); }

  /* ---------- projects ---------- */
  function renderProjects() {
    return bridge('list_projects').then((res) => {
      if (!res.ok) { notice(res.error, true); return; }
      W.projects = res.projects;
      let h = '<h2>Projects</h2><div class="muted small">Each project has its own memory. Nothing is shared between them.</div>';
      if (!res.projects.length) { h += '<div class="empty">No projects yet. Use "Add project" to start.</div>'; }
      res.projects.forEach((p) => {
        h += '<div class="card" data-pid="' + esc(p.id) + '"><strong>' + esc(p.name) + '</strong> <span class="chip">' + esc(p.state) + '</span>';
        if (p.problem) { h += '<div class="muted small">Problem: ' + esc(p.problem) + '</div></div>'; return; }
        h += '<div class="muted small mono">' + esc(p.folder || 'folder not found') + '</div><div class="muted small" data-folders></div>';
        h += '<div class="small">' + esc(p.nodes) + ' notes' + (p.pending ? ', <b>' + esc(p.pending) + ' waiting for review</b>' : '') + '</div>';
        h += '<div class="actions">';
        if (p.pending) { h += '<button type="button" data-do="review">Review</button>'; }
        if (p.state === 'active') { h += '<button type="button" data-do="pause">Pause</button>'; }
        if (p.state === 'paused') { h += '<button type="button" data-do="resume">Resume</button>'; }
        h += '<label class="small muted">Capture <select data-do="mode"><option value="confirm"' + (p.mode === 'confirm' ? ' selected' : '') + '>confirm each note</option><option value="auto"' + (p.mode === 'auto' ? ' selected' : '') + '>auto</option></select></label>';
        h += '<button type="button" data-do="addfolder">Add folder</button><button type="button" data-do="export">Export</button><button type="button" class="btn-no" data-do="forget">Forget</button></div>';
        h += '<div class="edit" data-forget hidden><label>Type the project name to delete its memory<input type="text" data-field="typed" autocomplete="off"></label><div class="actions"><button type="button" class="btn-no" data-do="forget-go">Delete memory</button><button type="button" data-do="forget-cancel">Cancel</button></div></div>';
        h += '</div>';
      });
      $('tab-projects').innerHTML = h;
      res.projects.forEach((p) => {
        if (p.problem) { return; }
        bridge('project_folders', p.id).then((f) => {
          const card = document.querySelector('[data-pid="' + p.id + '"] [data-folders]');
          if (card && f.ok && f.folders.length > 1) { card.innerHTML = 'Also includes: ' + f.folders.slice(1).map((x) => '<span class="mono">' + esc(x.path) + (x.exists ? '' : ' (missing)') + '</span>').join(', '); }
        });
      });
    });
  }
  function onProjects(ev) {
    const t = ev.target.closest('[data-do]'); if (!t) { return; }
    const card = t.closest('[data-pid]'); const pid = card && card.getAttribute('data-pid'); const act = t.getAttribute('data-do');
    const done = (res, ok) => { if (!res.ok) { notice(res.error, true); } else { notice(ok || '', false); } return renderProjects(); };
    if (act === 'mode') { if (ev.type === 'change') { bridge('set_mode', pid, t.value).then((r) => done(r, 'Capture mode saved.')); } return; }
    if (ev.type === 'change') { return; }
    if (act === 'pause') { bridge('set_state', pid, 'paused').then((r) => done(r, 'Paused. Editors get no memory until you resume.')); }
    if (act === 'resume') { bridge('set_state', pid, 'active').then((r) => done(r, 'Resumed.')); }
    if (act === 'review') { gotoReview(pid); }
    if (act === 'addfolder') {
      bridge('pick_folder').then((p) => {
        if (!p.ok || !p.path) { if (!p.ok) { notice(p.error, true); } return; }
        notice('Adding and scanning ' + p.path + '...');
        bridge('add_folder', pid, p.path, true).then((r) => done(r, r.ok ? 'Added. ' + (r.scanned ? r.notes_added + ' new notes from the scan.' : 'Not scanned.') : ''));
      });
    }
    if (act === 'forget') { card.querySelector('[data-forget]').hidden = false; }
    if (act === 'forget-cancel') { card.querySelector('[data-forget]').hidden = true; }
    if (act === 'forget-go') { bridge('forget', pid, card.querySelector('[data-field=typed]').value).then((r) => done(r, 'Deleted.')); }
    if (act === 'export') {
      bridge('pick_save_path', 'project-brain-export.json').then((p) => {
        if (!p.ok || !p.path) { if (!p.ok) { notice(p.error, true); } return; }
        bridge('export', pid, /\.md$/i.test(p.path) ? 'md' : 'json', p.path, true).then((r) => done(r, 'Exported to ' + p.path));
      });
    }
  }
  function gotoReview(pid) {
    const sel = $('project'); sel.value = pid; sel.dispatchEvent(new Event('change'));
    hideApp(); $('tabbtn-review').click();
  }

  /* ---------- add project ---------- */
  function renderAdd() {
    const a = W.add; let h = '<h2>Add a project</h2>';
    const order = { folder: 0, choose: 0, interview: 1, review: 2, done: 3 };
    const labels = ['Folder', 'Questions', 'Review notes', 'Done'];
    h += '<ol class="steps" aria-label="Progress">' + labels.map((l, i) => '<li class="' + (i < order[a.step] ? 'done' : i === order[a.step] ? 'now' : '') + '"' + (i === order[a.step] ? ' aria-current="step"' : '') + '>' + l + '</li>').join('') + '</ol>';
    if (a.step === 'folder') {
      h += '<div class="muted small">Pick the project folder. A free local scan reads file names and manifests only; nothing leaves this computer.</div>';
      h += '<div class="edit"><label>Folder<input type="text" id="add-folder" value="' + esc(a.folder || '') + '"></label><label>Name<input type="text" id="add-name" value="' + esc(a.name || '') + '"></label>';
      h += '<div class="actions"><button type="button" data-add="pick">Choose folder...</button><button type="button" class="btn-ok" data-add="scan">Scan</button></div></div>';
    } else if (a.step === 'choose') {
      h += '<div class="note">This folder looks like a project that already exists. Brain does not guess: choose.</div>';
      a.rows.forEach((r) => { h += '<div class="card"><strong>' + esc(r.name) + '</strong> <span class="muted small mono">' + esc((r.paths || []).join(', ')) + '</span><div class="actions"><button type="button" data-add="link" data-id="' + esc(r.id) + '">It is the same project: link this folder</button></div></div>'; });
      h += '<div class="actions"><button type="button" data-add="new">No, create a new project</button><button type="button" data-add="back">Back</button></div>';
    } else if (a.step === 'interview') {
      h += '<div class="muted small">Answer what you can. Skip anything you do not know yet.</div><div class="edit" id="add-qs">';
      a.questions.forEach((q) => { h += '<label>' + esc(q.text) + (q.answered ? ' <span class="chip">answered</span>' : '') + '<textarea data-q="' + esc(q.id) + '"></textarea></label>'; });
      h += '</div><div class="actions"><button type="button" class="btn-ok" data-add="answer">Save answers</button><button type="button" data-add="skip">Skip</button></div>';
    } else if (a.step === 'review') {
      h += '<div class="muted small">Approve or reject each note. Brain only remembers what you approve. ' + esc(a.undecided) + ' still need a decision.</div>';
      a.items.forEach((i) => {
        h += '<div class="card" data-iid="' + esc(i.id) + '"><span class="chip">' + esc(i.type) + '</span> <strong>' + esc(i.title) + '</strong> <span class="chip">' + esc(i.decision || 'undecided') + '</span><div class="muted small body-text">' + esc(i.summary) + '</div>';
        h += '<div class="actions"><button type="button" class="btn-ok" data-add="approve">Approve</button><button type="button" class="btn-no" data-add="reject">Reject</button></div></div>';
      });
      h += '<div class="actions"><button type="button" data-add="approve-all">Approve all</button><button type="button" class="btn-ok" data-add="commit"' + (a.undecided ? ' disabled' : '') + '>Finish: remember these notes</button></div>';
    } else if (a.step === 'done') {
      h += '<div class="note">Done. ' + esc(a.committed) + ' notes are remembered. Next, connect your editor.</div><div class="actions"><button type="button" data-add="connect">Connect my editors</button><button type="button" data-add="restart">Add another project</button></div>';
    }
    $('tab-add').innerHTML = h;
  }
  function loadReview() {
    return bridge('review_items', W.add.pid).then((r) => {
      if (!r.ok) { notice(r.error, true); return; }
      W.add.items = r.items; W.add.undecided = r.undecided; W.add.step = 'review'; renderAdd();
    });
  }
  function onAdd(ev) {
    const t = ev.target.closest('[data-add]'); if (!t) { return; }
    const act = t.getAttribute('data-add'); const a = W.add;
    const fail = (r) => { notice(r.error, true); };
    if (act === 'pick') {
      bridge('pick_folder').then((r) => { if (!r.ok) { return fail(r); } if (r.path) { $('add-folder').value = r.path; if (!$('add-name').value) { $('add-name').value = r.path.split(/[\\/]/).filter(Boolean).pop() || ''; } } });
    } else if (act === 'scan') {
      a.folder = $('add-folder').value; a.name = $('add-name').value; notice('Scanning...');
      bridge('inspect_folder', a.folder).then((r) => {
        if (!r.ok) { return fail(r); }
        if (!a.name) { a.name = r.name; }
        if (r.needs_choice) { a.rows = r.rows; a.step = 'choose'; notice(''); return renderAdd(); }
        create({});
      });
    } else if (act === 'new') { create({ new: true });
    } else if (act === 'link') { create({ link: t.getAttribute('data-id') });
    } else if (act === 'back') { a.step = 'folder'; renderAdd();
    } else if (act === 'answer') {
      const answers = {}; document.querySelectorAll('#add-qs [data-q]').forEach((el) => { if (el.value.trim()) { answers[el.getAttribute('data-q')] = el.value; } });
      bridge('interview_answer', a.pid, answers).then((r) => { if (!r.ok) { return fail(r); } notice(''); loadReview(); });
    } else if (act === 'skip') { loadReview();
    } else if (act === 'approve' || act === 'reject') {
      bridge('review_decide', a.pid, t.closest('[data-iid]').getAttribute('data-iid'), act).then((r) => { if (!r.ok) { return fail(r); } loadReview(); });
    } else if (act === 'approve-all') {
      const todo = a.items.filter((i) => i.decision !== 'approved' && i.decision !== 'rejected');
      todo.reduce((p, i) => p.then(() => bridge('review_decide', a.pid, i.id, 'approve')), Promise.resolve()).then(loadReview);
    } else if (act === 'commit') {
      bridge('commit', a.pid).then((r) => { if (!r.ok) { return fail(r); } a.committed = r.committed; a.step = 'done'; notice(''); renderAdd(); });
    } else if (act === 'connect') { W.connectPid = a.pid; showApp('connect');
    } else if (act === 'restart') { W.add = { step: 'folder' }; renderAdd(); }
  }
  function create(how) {
    const a = W.add;
    bridge('create_project', a.folder, a.name, how.link || null, !!how.new).then((r) => {
      if (!r.ok) { notice(r.error, true); return; }
      a.pid = r.project.id; notice('');
      if (r.linked) { a.committed = 0; a.step = 'done'; return renderAdd(); }
      bridge('interview_questions', a.pid).then((q) => { if (!q.ok) { notice(q.error, true); return; } a.questions = q.questions; a.step = 'interview'; renderAdd(); });
    });
  }

  /* ---------- connect editors ---------- */
  function renderConnect() {
    return bridge('list_projects').then((res) => {
      if (!res.ok) { notice(res.error, true); return; }
      const ps = res.projects.filter((p) => !p.problem);
      let h = '<h2>Connect editors</h2><div class="muted small">Writes a small config file in the project folder (the Claude app: its one global config) so the editor can read this project\'s memory. You see the exact change first.</div>';
      if (!ps.length) { $('tab-connect').innerHTML = h + '<div class="empty">Add a project first.</div>'; return; }
      h += '<div class="card"><strong>Quick connect</strong> <span class="chip">recommended</span><div class="muted small">Finds the editors installed on this computer (Claude Code, Cursor, Antigravity, Claude app) and connects them all. You see the list first.</div><div class="actions"><button type="button" data-quick="plan">Connect everything I have</button></div><div id="quick-result" class="small"></div><div class="actions" id="quick-apply" hidden><button type="button" class="btn-ok" data-quick="apply">Yes, connect these</button></div></div>';
      h += '<div class="edit"><label>Project<select id="conn-project">' + ps.map((p) => '<option value="' + esc(p.id) + '"' + (p.id === W.connectPid ? ' selected' : '') + '>' + esc(p.name) + '</option>').join('') + '</select></label>';
      h += '<label class="row"><input type="checkbox" id="conn-hooks"> Also add session hooks (Claude Code)</label></div>';
      EDITORS.forEach((e) => { h += '<div class="card" data-editor="' + e[0] + '"><strong>' + e[1] + '</strong><div class="actions"><button type="button" data-conn="plan">Show changes</button></div><pre class="brief" hidden></pre><div class="actions" hidden><button type="button" class="btn-ok" data-conn="apply">Apply</button></div></div>'; });
      h += '<div class="card"><strong>Chat window without tools</strong> <span class="chip">any chat</span><div class="muted small">For a chat that cannot run local tools (a website chat, any assistant). Copy the prompt into the chat. When it answers with a BRAIN NOTES block, paste that block here and Brain records it. The Claude app and the editors above do this automatically.</div>';
      h += '<div class="actions"><button type="button" data-chat="copy">Copy prompt for chat</button></div><textarea id="chat-prompt" readonly hidden rows="8"></textarea>';
      h += '<div class="edit"><label>Paste the BRAIN NOTES block from the chat<textarea id="chat-paste" rows="6"></textarea></label><div class="actions"><button type="button" class="btn-ok" data-chat="capture">Add notes from chat</button></div><div id="chat-result" class="small"></div></div></div>';
      $('tab-connect').innerHTML = h;
    });
  }
  function onChat(t) {
    const pid = $('conn-project').value;
    if (t.getAttribute('data-chat') === 'copy') {
      bridge('chat_prompt', pid).then((r) => {
        if (!r.ok) { notice(r.error, true); return; }
        const box = $('chat-prompt'); box.hidden = false; box.value = r.text; box.select();
        const done = () => notice('Prompt copied. Paste it at the start of your chat.');
        if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(r.text).then(done, () => notice('Select the text below and copy it (Ctrl+C).')); } else { notice('Select the text below and copy it (Ctrl+C).'); }
      });
      return;
    }
    bridge('chat_capture', pid, $('chat-paste').value).then((r) => {
      if (!r.ok) { notice(r.error, true); return; }
      notice('');
      let h = '<ul class="plain">';
      r.recorded.forEach((n) => { h += '<li>' + esc(n.kind) + ': <strong>' + esc(n.title) + '</strong> ' + (n.queued ? '<span class="chip">waiting in Review</span>' : '<span class="chip">saved</span>') + '</li>'; });
      r.rejected.forEach((n) => { h += '<li>' + esc(n.kind) + ': ' + esc(n.title) + ' <span class="chip warn">not saved: ' + esc(n.why) + '</span></li>'; });
      r.problems.forEach((p) => { h += '<li><span class="chip warn">skipped</span> ' + esc(p) + '</li>'; });
      $('chat-result').innerHTML = h + '</ul>';
    });
  }
  function onQuick(t) {
    const pid = $('conn-project').value; const go = t.getAttribute('data-quick') === 'apply';
    bridge('connect_all', pid, null, go).then((r) => {
      if (!r.ok) { notice(r.error, true); return; }
      notice('');
      let h = r.editors.length ? '<ul class="plain">' : '<div class="empty">No supported editor was found on this computer. Use the cards below.</div>';
      r.editors.forEach((e) => { h += '<li><strong>' + esc(e.editor) + '</strong> ' + (e.blocked ? '<span class="chip warn">not done</span> <span class="small">' + esc(e.blocked) + '</span>' : e.up_to_date ? '<span class="chip">already connected</span>' : (go ? '<span class="chip">connected</span>' : '<span class="chip">will write ' + esc(e.changes.length) + ' file(s)</span>')) + '</li>'; });
      $('quick-result').innerHTML = h + (r.editors.length ? '</ul>' : '');
      $('quick-apply').hidden = go || !r.editors.some((e) => !e.up_to_date && !e.blocked);
      if (go) { notice(r.editors.some((e) => e.blocked) ? 'Connected what could be connected. Quit the Claude app, then click again to finish it.' : 'Done. Restart your editors so they pick Brain up.'); }
    });
  }
  function onConnect(ev) {
    const q = ev.target.closest('[data-quick]'); if (q) { onQuick(q); return; }
    const c = ev.target.closest('[data-chat]'); if (c) { onChat(c); return; }
    const t = ev.target.closest('[data-conn]'); if (!t) { return; }
    const card = t.closest('[data-editor]'); const editor = card.getAttribute('data-editor');
    const pid = $('conn-project').value; const hooks = $('conn-hooks').checked;
    const glob = editor === 'claude-app';  // the Claude app has one global config; the diff is shown first either way
    if (t.getAttribute('data-conn') === 'plan') {
      bridge('plan_integration', pid, editor, hooks, glob, null).then((r) => {
        if (!r.ok) { notice(r.error, true); return; }
        notice('');
        const pre = card.querySelector('pre'); pre.hidden = false;
        pre.textContent = r.diff || r.snippet || (r.notes || []).join('\n') || 'Already up to date.';
        card.querySelector('.actions + pre + .actions').hidden = !(r.changes && r.changes.length);
      });
    } else {
      bridge('apply_integration', pid, editor, hooks, glob, null).then((r) => { if (!r.ok) { notice(r.error, true); return; } notice(r.message + (r.written.length ? ': ' + r.written.join(', ') : '') + (r.notes && r.notes.length ? ' ' + r.notes.join(' ') : ''), false); card.querySelector('.actions + pre + .actions').hidden = true; });
    }
  }

  /* ---------- health ---------- */
  function renderHealth() {
    return bridge('health').then((r) => {
      if (!r.ok) { notice(r.error, true); return; }
      let h = '<h2>Health</h2><div class="muted small">Checked ' + esc(r.checked) + ' project' + (r.checked === 1 ? '' : 's') + '. For the full memory check, use the Doctor tab.</div>';
      if (!r.problems.length) { h += '<div class="note">Everything looks fine.</div>'; }
      r.problems.forEach((p, i) => {
        h += '<div class="card" data-hp="' + i + '"><strong>' + esc(p.project) + '</strong>' + (p.editor ? ' <span class="chip">' + esc(p.editor) + '</span>' : '') + '<div class="small">' + esc(p.problem) + '</div>' + (p.file ? '<div class="muted small mono">' + esc(p.file) + '</div>' : '');
        if (p.fix === 'reconnect') { h += '<div class="actions"><button type="button" data-hfix="reconnect">Reconnect</button></div>'; }
        if (p.fix === 'rebuild') { h += '<div class="muted small">Run in a terminal: brain rebuild --vector-store sqlite-vec</div>'; }
        h += '</div>';
      });
      W.problems = r.problems;
      $('tab-health').innerHTML = h;
    });
  }
  function onHealth(ev) {
    const t = ev.target.closest('[data-hfix]'); if (!t) { return; }
    const p = W.problems[+t.closest('[data-hp]').getAttribute('data-hp')];
    bridge('apply_integration', p.project_id, p.editor, false, false, null).then((r) => { if (!r.ok) { notice(r.error, true); return; } notice('Reconnected ' + p.editor + '.'); renderHealth(); });
  }

  /* ---------- settings ---------- */
  function renderSettings() {
    return bridge('get_settings').then((s) => {
      if (!s.ok) { notice(s.error, true); return; }
      let h = '<h2>Settings</h2>';
      h += '<label class="row"><input type="checkbox" id="set-auto"' + (s.autostart ? ' checked' : '') + (s.frozen ? '' : ' disabled') + '> Start Project Brain with Windows (hidden in the tray)</label>';
      if (!s.frozen) { h += '<div class="muted small">Available in the installed app.</div>'; }
      h += '<dl><dt>Version</dt><dd>' + esc(s.version) + '</dd><dt>Data folder</dt><dd class="mono">' + esc(s.data_dir) + '</dd></dl>';
      h += '<div class="actions"><button type="button" id="set-open">Open data folder</button></div>';
      h += '<div class="muted small">Closing the window keeps Project Brain in the tray. Quit from the tray menu. Editors keep working either way.</div>';
      h += '<h3>Backups</h3><div id="backup-box"><div class="skeleton line"></div><div class="skeleton block"></div></div>';
      $('tab-settings').innerHTML = h;
      renderBackups();
    });
  }
  const when = (iso) => { try { return new Date(iso).toLocaleString(); } catch (e) { return iso || '?'; } };
  const mb = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1000)) + ' KB');
  function renderBackups() {
    return bridge('backup_list').then((r) => {
      const box = $('backup-box'); if (!box) { return; }
      if (!r.ok) { box.textContent = r.error; return; }
      let h = '<div>Project Brain backs up everything once a week while it is running (kept: the last 8). ' + (r.last ? 'Last backup: ' + esc(when(r.last)) + '.' : 'No backup yet.') + '</div>';
      h += '<div class="actions"><button type="button" class="btn-ok" id="bk-now">Back up now</button><button type="button" id="bk-open">Open backup folder</button></div>';
      r.backups.forEach((b, i) => {
        h += '<div class="card" data-backup="' + esc(b.name) + '"><strong>' + esc(b.ok ? when(b.created) : b.name) + '</strong> <span class="chip">' + esc(mb(b.size)) + '</span> ' + (b.ok ? '<span class="chip">' + esc(b.projects.length) + ' project(s)</span>' : '<span class="chip warn">damaged</span>');
        if (b.ok) {
          h += '<div class="muted small">' + esc(b.projects.map((p) => p.name).join(', ')) + '</div><div class="actions"><button type="button" data-bk="restore">Restore missing projects</button><label class="small muted row"><input type="checkbox" data-bk-replace> replace projects that exist (they are backed up first)</label></div>';
        }
        h += '</div>';
      });
      box.innerHTML = h;
    });
  }
  function onBackup(ev) {
    const t = ev.target;
    if (t.id === 'bk-now') { notice('Backing up...'); bridge('backup_now').then((r) => { notice(r.ok ? 'Backed up: ' + r.name : r.error, !r.ok); renderBackups(); }); }
    if (t.id === 'bk-open') { bridge('open_backup_folder').then((r) => { if (!r.ok) { notice(r.error, true); } }); }
    if (t.getAttribute && t.getAttribute('data-bk') === 'restore') {
      const card = t.closest('[data-backup]'); const replace = card.querySelector('[data-bk-replace]').checked;
      bridge('backup_restore', card.getAttribute('data-backup'), null, replace).then((r) => {
        if (!r.ok) { notice(r.error, true); return; }
        const parts = [];
        if (r.restored.length) { parts.push('restored ' + r.restored.length); }
        if (r.replaced.length) { parts.push('replaced ' + r.replaced.length + ' (old copy saved in ' + r.safety_backup + ')'); }
        if (r.skipped.length) { parts.push('skipped ' + r.skipped.length + ' that already exist'); }
        notice('Backup restore: ' + (parts.join(', ') || 'nothing to do') + '.');
      });
    }
  }
  function onSettings(ev) {
    onBackup(ev);
    if (ev.target.id === 'set-auto') { bridge('set_autostart', ev.target.checked).then((r) => { if (!r.ok) { notice(r.error, true); ev.target.checked = !ev.target.checked; } else { notice(r.autostart ? 'Will start with Windows.' : 'Will not start with Windows.'); } }); }
    if (ev.target.id === 'set-open') { bridge('open_data_folder').then((r) => { if (!r.ok) { notice(r.error, true); } }); }
  }

  /* ---------- live: keep the Projects list current while it is on screen ---------- */
  setInterval(() => {
    const el = $('tab-projects');
    if (!el || el.hidden || document.hidden || el.contains(document.activeElement) || el.querySelector('[data-forget]:not([hidden])')) { return; }
    renderProjects();
  }, 6000);

  /* ---------- start ---------- */
  function init() {
    $('app-notice').addEventListener('click', () => { say($('app-notice'), ''); });
    document.querySelectorAll('.appmode').forEach((el) => { el.hidden = false; });
    $('tab-projects').addEventListener('click', onProjects); $('tab-projects').addEventListener('change', onProjects);
    $('tab-add').addEventListener('click', onAdd);
    $('tab-connect').addEventListener('click', onConnect);
    $('tab-health').addEventListener('click', onHealth);
    $('tab-settings').addEventListener('click', onSettings); $('tab-settings').addEventListener('change', onSettings);
    document.querySelector('.tabs').addEventListener('click', (ev) => {
      const b = ev.target.closest('button'); if (!b) { return; }
      if (b.hasAttribute('data-apptab')) { showApp(b.getAttribute('data-apptab')); } else if (b.hasAttribute('data-tab')) { hideApp(); notice(''); }
    });
    // With no project yet the graph has nothing to show: open on Projects/Add instead.
    bridge('list_projects').then((r) => { showApp(r.ok && r.projects.length ? 'projects' : 'add'); });
  }
  if (window.pywebview && window.pywebview.api) { init(); } else { window.addEventListener('pywebviewready', init); }
})();
