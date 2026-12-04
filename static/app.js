// Portfolio Hierarchies – single-page UI (no build step).

const $ = (sel, root = document) => root.querySelector(sel);
const view = $('#view');
let info = { today: new Date().toISOString().slice(0, 10) };
let asOf = null; // global "as of" date (null = today)

// ------------------------------------------------------------------ helpers

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else if (typeof v === 'boolean' && k in el) el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

// Like el.replaceChildren(), but skips null/false children.
function fill(el, ...kids) {
  el.replaceChildren(...kids.flat(Infinity).filter((k) => k != null && k !== false));
}

async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = data.detail ?? res.statusText;
    if (Array.isArray(msg)) msg = msg.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ');
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

const today = () => info.today;
const currentAsOf = () => asOf ?? today();
const withAsOf = (url, day = currentAsOf()) => `${url}${url.includes('?') ? '&' : '?'}as_of=${day}`;
const fmt = (d) => d ?? '—';
const range = (from, until) => `${from ?? '−∞'} – ${until ?? '∞'}`;
const isValidOn = (item, day) => (!item.valid_from || item.valid_from <= day) && (!item.valid_until || day < item.valid_until);
const addDays = (iso, n) => {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
};
// A date inside the version [from, until), preferring `preferred`.
const dayInside = (v, preferred) => (isValidOn(v, preferred) ? preferred : v.valid_from ?? addDays(v.valid_until, -1));

function statusBadge(item, day = currentAsOf()) {
  if (isValidOn(item, day)) return h('span', { class: 'badge ok' }, 'Valid');
  if (item.valid_from && item.valid_from > day) return h('span', { class: 'badge warn' }, 'Not yet valid');
  return h('span', { class: 'badge danger' }, 'Ended');
}

function versionBadge(v, day = today()) {
  if (isValidOn(v, day)) return h('span', { class: 'badge ok' }, 'Current');
  if (v.valid_from && v.valid_from > day) return h('span', { class: 'badge warn' }, 'Planned');
  return h('span', { class: 'badge' }, 'Past');
}

function toast(msg, kind = '') {
  const t = h('div', { class: `toast ${kind}` }, msg);
  $('#toasts').append(t);
  setTimeout(() => t.remove(), kind ? 8000 : 4000);
}

// Toast for a dated change result (applied period + warnings).
function reportChange(res, what) {
  if (res.applied_from !== undefined) {
    toast(`${what} saved, effective ${range(res.applied_from, res.applied_until)}.`);
  } else toast(`${what} saved.`);
  (res.warnings || []).forEach((w) => toast(w, 'warn'));
}

const tagBadge = (tag) => (tag ? h('span', { class: 'badge tag', title: `Tag: ${tag}` }, tag) : null);
const descLine = (item) => (item.description ? h('div', { class: 'desc', title: item.description }, item.description) : null);
const tooltip = (item) => [item.name, item.code && `Code: ${item.code}`, item.tag && `Tag: ${item.tag}`, item.description,
  `#${item.id} · lifespan ${range(item.valid_from, item.valid_until)}`,
  item.next_change && `Next change: ${item.next_change}`].filter(Boolean).join('\n');
const versionsCell = (item) => [
  h('span', { class: 'num' }, item.version_count), ' ',
  item.next_change ? h('span', { class: 'badge warn', title: 'The values change on this date' }, `→ ${item.next_change}`) : null];

const byName = (a, b) => a.name.localeCompare(b.name, 'en', { sensitivity: 'base' }) || a.id - b.id;
const plural = (kind) => (kind === 'node' ? 'nodes' : 'trees');

// ------------------------------------------------------------------ edit dialog
//
// mode 'create'   – new node/tree: values + lifespan
// mode 'change'   – values effective from a date (new version) or correction of the version valid on a date
// mode 'lifespan' – only the lifespan (start / end of the time series)

function openEditDialog({ kind, mode, title, entity = null, values = {}, extra = null, onSave }) {
  const dlg = $('#edit-dialog');
  const form = $('#edit-form');
  const err = $('#edit-error');
  const isNode = kind === 'node';
  const show = (sel, on) => { $(sel).hidden = !on; };
  $('#edit-title').textContent = title;

  show('#name-field', mode !== 'lifespan');
  show('#desc-field', mode !== 'lifespan');
  show('#tag-field', isNode && mode !== 'lifespan');
  show('#code-field', isNode && mode !== 'lifespan');
  show('#effective-fields', mode === 'change');
  show('#lifespan-fields', mode === 'create' || mode === 'lifespan');
  form.name.required = mode !== 'lifespan';
  form.code.required = isNode && mode !== 'lifespan';

  const setValues = (v) => {
    form.name.value = v.name ?? '';
    form.description.value = v.description ?? '';
    form.tag.value = v.tag ?? '';
  };
  setValues(values);
  form.code.value = values.code ?? '';
  $('#code-hint').textContent = mode !== 'create'
    ? 'Unique business key used to link the node to other systems. Not versioned: a change applies to all versions, and systems using the old code must be updated.'
    : 'Unique business key used to link the node to other systems. Not versioned.';
  form.valid_from.value = values.valid_from ?? '';
  form.valid_until.value = values.valid_until ?? '';
  form.effective_from.value = values.effective_from ?? currentAsOf();
  form.mode.value = values.mode ?? 'change';
  fill($('#edit-extra'), ...(extra ? [extra] : []));
  err.hidden = true;

  // Explain which period the change applies to; in correct mode load the values of that version.
  let hintSeq = 0;
  const updateHint = async (refill) => {
    const hint = $('#effective-hint');
    if (mode !== 'change' || !entity) return;
    const day = form.effective_from.value;
    hint.classList.remove('warn-text');
    if (!day) { hint.textContent = 'Choose a date.'; return; }
    const seq = ++hintSeq;
    let e;
    try { e = await api('GET', withAsOf(`/api/${plural(kind)}/${entity.id}`, day)); } catch { return; }
    if (seq !== hintSeq) return;
    if (!e.active) {
      hint.textContent = `The ${kind} does not exist on ${day} (lifespan ${range(e.valid_from, e.valid_until)}). Change the lifespan first.`;
      hint.classList.add('warn-text');
      return;
    }
    if (form.mode.value === 'correct') {
      hint.textContent = `Corrects the version valid ${range(e.version_from, e.version_until)} in place – no new version, the old values are overwritten.`;
      if (refill) setValues(e);
    } else {
      let t = `The new values apply from ${day} until ${e.version_until ?? 'further notice'}`;
      t += e.version_until ? ` (a later version starts on ${e.version_until} and is kept).` : '.';
      t += ` Before ${day} the old values remain.`;
      if (day < today()) { t += ' Retroactive: this rewrites the history.'; hint.classList.add('warn-text'); }
      hint.textContent = t;
    }
  };
  form.effective_from.onchange = () => updateHint(form.mode.value === 'correct');
  form.mode.onchange = () => updateHint(true);
  updateHint(false);

  form.onsubmit = async (e) => {
    e.preventDefault();
    let body;
    if (mode === 'lifespan') {
      body = { valid_from: form.valid_from.value || null, valid_until: form.valid_until.value || null };
    } else {
      body = { name: form.name.value.trim(), description: form.description.value.trim() || null };
      if (isNode) {
        body.tag = form.tag.value.trim() || null;
        body.code = form.code.value.trim();
      }
      if (mode === 'create') {
        body.valid_from = form.valid_from.value || null;
        body.valid_until = form.valid_until.value || null;
      } else {
        body.effective_from = form.effective_from.value || null;
        body.mode = form.mode.value;
        if (body.mode === 'change' && body.effective_from && body.effective_from < today()
          && !confirm(`The change is retroactive (from ${body.effective_from}). It rewrites history that other systems may already have loaded. Continue?`)) return;
      }
    }
    try {
      await onSave(body);
      dlg.close();
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
    }
  };
  $('#edit-cancel').onclick = () => dlg.close();
  dlg.showModal();
  (mode === 'lifespan' ? form.valid_from : form.name).focus();
}

// Common dialogs for a node or tree
const createDialog = (kind, onDone, defaults = {}) => openEditDialog({
  kind, mode: 'create', title: `New ${kind}`,
  values: { valid_from: currentAsOf(), ...defaults },
  onSave: async (body) => {
    const e = await api('POST', `/api/${plural(kind)}`, body);
    toast(`${kind === 'node' ? 'Node' : 'Tree'} "${e.name}" created.`);
    onDone(e);
  },
});

const changeDialog = (kind, e, onDone, opts = {}) => openEditDialog({
  kind, mode: 'change', entity: e, extra: opts.extra,
  title: `${opts.mode === 'correct' ? 'Correct' : 'Change'} ${kind} #${e.id}`,
  values: { ...e, effective_from: opts.day ?? (e.active ? currentAsOf() : e.valid_from ?? currentAsOf()), mode: opts.mode },
  onSave: async (body) => {
    const res = await api('PUT', `/api/${plural(kind)}/${e.id}`, body);
    reportChange(res, kind === 'node' ? 'Node' : 'Tree');
    onDone(res);
  },
});

const lifespanDialog = (kind, e, onDone, defaults = {}) => openEditDialog({
  kind, mode: 'lifespan', title: `Lifespan of ${kind} "${e.name}"`,
  values: { valid_from: e.valid_from, valid_until: e.valid_until, ...defaults },
  extra: h('p', { class: 'hint' }, 'Moving the start or end stretches the first / last version. Versions entirely outside the new lifespan are removed.'),
  onSave: async (body) => {
    const res = await api('PUT', withAsOf(`/api/${plural(kind)}/${e.id}/lifespan`), body);
    reportChange(res, 'Lifespan');
    onDone(res);
  },
});

// ------------------------------------------------------------------ router

let leaveGuard = null; // { dirty(): boolean } of the current view
let asOfListener = null; // the tree editor handles as-of changes itself
let currentHash = null;

window.addEventListener('beforeunload', (e) => {
  if (leaveGuard && leaveGuard.dirty()) {
    e.preventDefault();
    e.returnValue = '';
  }
});

function route() {
  const hash = location.hash || '#/trees';
  if (leaveGuard && hash !== currentHash && leaveGuard.dirty() && !confirm('Discard unsaved changes?')) {
    history.replaceState(null, '', currentHash);
    return;
  }
  currentHash = hash;
  leaveGuard = null;
  asOfListener = null;
  document.querySelectorAll('[data-nav]').forEach((a) =>
    a.classList.toggle('active', hash.startsWith(`#/${a.dataset.nav}`)));
  let m;
  if (hash === '#/nodes') return renderNodes();
  if ((m = hash.match(/^#\/nodes\/(\d+)$/))) return renderVersions('node', Number(m[1]));
  if ((m = hash.match(/^#\/trees\/(\d+)\/versions$/))) return renderVersions('tree', Number(m[1]));
  if ((m = hash.match(/^#\/trees\/(\d+)$/))) return renderTreeEditor(Number(m[1]));
  if (hash !== '#/trees') history.replaceState(null, '', '#/trees');
  return renderTrees();
}
window.addEventListener('hashchange', route);

// The global "as of" date in the top bar
function setAsOf(day, { rerender = true } = {}) {
  asOf = !day || day === today() ? null : day;
  const input = $('#as-of');
  input.value = currentAsOf();
  const bar = input.closest('.asof-bar');
  bar.classList.toggle('past', currentAsOf() < today());
  bar.classList.toggle('future', currentAsOf() > today());
  bar.title = asOf ? `Showing the state on ${asOf} (today is ${today()})` : 'Showing today\'s state';
  if (rerender) route();
}

function initAsOfBar() {
  const input = $('#as-of');
  input.addEventListener('change', () => {
    const day = input.value || today();
    if (asOfListener) asOfListener(day);
    else setAsOf(day);
  });
  $('#as-of-today').addEventListener('click', () => {
    if (asOfListener) asOfListener(today());
    else setAsOf(today());
  });
  setAsOf(asOf, { rerender: false });
}

// ------------------------------------------------------------------ list views (nodes & trees)

const listState = {
  nodes: { q: '', filter: 'valid', tag: '' },
  trees: { q: '', filter: 'valid', tag: '' },
};
const NO_TAG = '__none__';

function filterRows(rows, st) {
  const q = st.q.trim().toLowerCase();
  return rows.filter((r) => {
    if (q && String(r.id) !== q
      && ![r.name, r.code, r.description, r.tag].some((v) => v && v.toLowerCase().includes(q))) return false;
    if (st.tag === NO_TAG && r.tag) return false;
    if (st.tag && st.tag !== NO_TAG && r.tag !== st.tag) return false;
    if (st.filter === 'valid') return r.active;
    if (st.filter === 'inactive') return !r.active;
    if (st.filter === 'changing') return !!r.next_change;
    return true;
  });
}

function listToolbar(st, rerender, placeholder, tags = null) {
  return h('div', { class: 'toolbar' },
    h('input', {
      type: 'search', placeholder, value: st.q,
      oninput: (e) => { st.q = e.target.value; rerender(); },
    }),
    h('select', { onchange: (e) => { st.filter = e.target.value; rerender(); } },
      [['valid', 'Existing on the date'], ['all', 'All'], ['inactive', 'Ended / not yet valid'], ['changing', 'With later changes']]
        .map(([v, label]) => h('option', { value: v, selected: st.filter === v }, label))),
    tags ? h('select', { 'aria-label': 'Filter by tag', onchange: (e) => { st.tag = e.target.value; rerender(); } },
      h('option', { value: '', selected: !st.tag }, 'All tags'),
      h('option', { value: NO_TAG, selected: st.tag === NO_TAG }, '(no tag)'),
      tags.map((t) => h('option', { value: t, selected: st.tag === t }, t))) : null,
  );
}

function asOfNote() {
  return asOf ? h('span', { class: 'badge warn', title: 'Names and other values are shown as they are on this date' }, `as of ${asOf}`) : null;
}

async function removeEntity(kind, e, reload) {
  const msg = kind === 'node'
    ? `Delete node "${e.name}" and all its versions permanently?`
    : `Delete tree "${e.name}", all its versions and its entire hierarchy history permanently?`;
  if (!confirm(msg)) return;
  try {
    await api('DELETE', `/api/${plural(kind)}/${e.id}`);
    toast(`"${e.name}" deleted.`);
    reload();
  } catch (ex) { toast(ex.message, 'error'); }
}

async function renderNodes() {
  fill(view, h('p', { class: 'muted' }, 'Loading…'));
  let nodes;
  try { nodes = await api('GET', withAsOf('/api/nodes')); } catch (ex) { return showError(ex); }
  const st = listState.nodes;
  const tableWrap = h('div', { class: 'card' });

  const edit = async (n) => {
    const usage = await api('GET', withAsOf(`/api/nodes/${n.id}/usage`)).catch(() => []);
    changeDialog('node', n, renderNodes, {
      extra: h('div', {},
        h('div', { class: 'hint' }, usage.length ? `Used on ${currentAsOf()} in trees:` : `Not used in any tree on ${currentAsOf()}.`),
        usage.length ? h('ul', { class: 'usage-list' },
          usage.map((t) => h('li', {}, h('a', { href: `#/trees/${t.id}`, onclick: () => $('#edit-dialog').close() }, t.name)))) : null),
    });
  };

  const draw = () => {
    const rows = filterRows(nodes, st).sort(byName);
    fill(tableWrap, rows.length === 0
      ? h('div', { class: 'empty' }, 'No nodes match the filter.')
      : h('table', { class: 'data' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'ID'), h('th', {}, 'Code'), h('th', {}, 'Name'), h('th', {}, 'Tag'), h('th', {}, 'Lifespan'),
          h('th', {}, 'Versions'), h('th', {}, 'Status'), h('th', {}, 'Trees'), h('th', {}))),
        h('tbody', {}, rows.map((n) => h('tr', { class: n.active ? '' : 'inactive' },
          h('td', { class: 'id' }, n.id),
          h('td', {}, h('code', { class: 'code' }, n.code)),
          h('td', { class: 'name' }, h('a', { href: `#/nodes/${n.id}`, title: 'Show versions' }, n.name), descLine(n)),
          h('td', {}, tagBadge(n.tag) ?? h('span', { class: 'muted' }, '—')),
          h('td', { class: 'num' }, range(n.valid_from, n.valid_until)),
          h('td', {}, versionsCell(n)),
          h('td', {}, statusBadge(n)),
          h('td', { class: 'num' }, n.tree_count || h('span', { class: 'muted' }, '0')),
          h('td', { class: 'actions' },
            h('button', { class: 'btn small', onclick: () => edit(n) }, 'Change…'), ' ',
            h('a', { class: 'btn small', href: `#/nodes/${n.id}`, style: 'text-decoration:none' }, 'Versions'), ' ',
            h('button', { class: 'btn small danger', onclick: () => removeEntity('node', n, renderNodes) }, 'Delete')))))));
  };

  fill(view,
    h('div', { class: 'page-head' },
      h('h1', {}, 'Nodes'), asOfNote(),
      h('span', { class: 'sub' }, `${nodes.length} in total`),
      h('div', { class: 'spacer' }),
      h('button', { class: 'btn primary', onclick: () => createDialog('node', renderNodes) }, '+ New node')),
    listToolbar(st, draw, 'Search name, code, tag, description or ID',
      [...new Set(nodes.map((n) => n.tag).filter(Boolean))].sort()),
    tableWrap,
  );
  draw();
}

async function renderTrees() {
  fill(view, h('p', { class: 'muted' }, 'Loading…'));
  let trees;
  try { trees = await api('GET', withAsOf('/api/trees')); } catch (ex) { return showError(ex); }
  const st = listState.trees;
  const tableWrap = h('div', { class: 'card' });

  const draw = () => {
    const rows = filterRows(trees, st).sort(byName);
    fill(tableWrap, rows.length === 0
      ? h('div', { class: 'empty' }, 'No trees match the filter.')
      : h('table', { class: 'data' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'ID'), h('th', {}, 'Name'), h('th', {}, 'Lifespan'), h('th', {}, 'Versions'),
          h('th', {}, 'Status'), h('th', {}, 'Nodes'), h('th', {}))),
        h('tbody', {}, rows.map((t) => h('tr', { class: t.active ? '' : 'inactive' },
          h('td', { class: 'id' }, t.id),
          h('td', { class: 'name' }, h('a', { href: `#/trees/${t.id}` }, t.name), descLine(t)),
          h('td', { class: 'num' }, range(t.valid_from, t.valid_until)),
          h('td', {}, versionsCell(t)),
          h('td', {}, statusBadge(t)),
          h('td', { class: 'num' }, t.node_count),
          h('td', { class: 'actions' },
            h('a', { class: 'btn small primary', href: `#/trees/${t.id}`, style: 'text-decoration:none' }, 'Open hierarchy'), ' ',
            h('button', { class: 'btn small', onclick: () => changeDialog('tree', t, renderTrees) }, 'Change…'), ' ',
            h('a', { class: 'btn small', href: `#/trees/${t.id}/versions`, style: 'text-decoration:none' }, 'Versions'), ' ',
            h('button', { class: 'btn small danger', onclick: () => removeEntity('tree', t, renderTrees) }, 'Delete')))))));
  };

  fill(view,
    h('div', { class: 'page-head' },
      h('h1', {}, 'Trees'), asOfNote(),
      h('span', { class: 'sub' }, `${trees.length} in total`),
      h('div', { class: 'spacer' }),
      h('button', { class: 'btn primary', onclick: () => createDialog('tree', (t) => { location.hash = `#/trees/${t.id}`; }) }, '+ New tree')),
    listToolbar(st, draw, 'Search name, description or ID'),
    tableWrap,
  );
  draw();
}

// ------------------------------------------------------------------ versions view (node or tree)

async function renderVersions(kind, id) {
  fill(view, h('p', { class: 'muted' }, 'Loading…'));
  const base = `/api/${plural(kind)}/${id}`;
  const isNode = kind === 'node';
  let e; let versions; let usage;
  try {
    [e, versions, usage] = await Promise.all([
      api('GET', withAsOf(base)),
      api('GET', `${base}/versions`),
      isNode ? api('GET', withAsOf(`${base}/usage`)) : Promise.resolve([]),
    ]);
  } catch (ex) { return showError(ex); }
  const reload = () => renderVersions(kind, id);

  const removeVersion = async (v) => {
    const day = dayInside(v, currentAsOf());
    if (!confirm(`Remove the version valid ${range(v.valid_from, v.valid_until)}? The neighbouring version takes over its period.`)) return;
    try {
      await api('DELETE', withAsOf(`${base}/versions/${day}`));
      toast('Version removed.');
      reload();
    } catch (ex) { toast(ex.message, 'error'); }
  };

  fill(view,
    h('div', { class: 'page-head' },
      h('a', { href: isNode ? '#/nodes' : '#/trees' }, isNode ? '← Nodes' : '← Trees'),
      h('h1', {}, e.name), asOfNote(),
      isNode ? h('code', { class: 'code' }, e.code) : null,
      statusBadge(e),
      h('span', { class: 'sub' }, `#${e.id} · lifespan ${range(e.valid_from, e.valid_until)}`),
      h('div', { class: 'spacer' }),
      isNode ? null : h('a', { class: 'btn', href: `#/trees/${id}`, style: 'text-decoration:none' }, 'Open hierarchy'),
      h('button', { class: 'btn primary', onclick: () => changeDialog(kind, e, reload) }, 'Change from date…'),
      h('button', { class: 'btn', onclick: () => lifespanDialog(kind, e, reload) }, 'Change lifespan…'),
      e.description ? h('p', { class: 'tree-desc' }, e.description) : null),
    h('section', { class: 'card' },
      h('div', { class: 'panel-head' }, h('h2', {}, `Versions (${versions.length})`), h('div', { class: 'spacer' }),
        h('span', { class: 'hint' }, 'Each row is one version of the values; together they form the time series. The highlighted row is valid on the as-of date.')),
      h('table', { class: 'data' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'Valid from'), h('th', {}, 'Valid until'), h('th', {}, 'Name'),
          isNode ? h('th', {}, 'Tag') : null, h('th', {}, 'Description'), h('th', {}, 'Status'), h('th', {}))),
        h('tbody', {}, versions.map((v) => h('tr', { class: isValidOn(v, currentAsOf()) ? 'current' : '' },
          h('td', { class: 'num' }, fmt(v.valid_from)),
          h('td', { class: 'num' }, fmt(v.valid_until)),
          h('td', { class: 'name' }, v.name),
          isNode ? h('td', {}, tagBadge(v.tag) ?? h('span', { class: 'muted' }, '—')) : null,
          h('td', {}, v.description ? h('div', { class: 'desc', title: v.description }, v.description) : h('span', { class: 'muted' }, '—')),
          h('td', {}, versionBadge(v)),
          h('td', { class: 'actions' },
            h('button', {
              class: 'btn small', title: 'Edit this version in place',
              onclick: () => changeDialog(kind, e, reload, { mode: 'correct', day: dayInside(v, currentAsOf()) }),
            }, 'Correct…'), ' ',
            h('button', {
              class: 'btn small', title: 'Start a new version within this one',
              onclick: () => changeDialog(kind, e, reload, { day: dayInside(v, currentAsOf()) }),
            }, 'Change from…'), ' ',
            versions.length > 1 ? h('button', { class: 'btn small danger', onclick: () => removeVersion(v) }, 'Remove') : null)))))),
    isNode ? h('section', { class: 'card', style: 'margin-top:16px' },
      h('div', { class: 'panel-head' }, h('h2', {}, `Used in trees on ${currentAsOf()}`)),
      h('div', { class: 'palette-body' }, usage.length
        ? h('ul', { class: 'usage-list' }, usage.map((t) => h('li', {}, h('a', { href: `#/trees/${t.id}` }, t.name))))
        : h('span', { class: 'muted' }, 'Not used in any tree on this date.'))) : null,
  );
}

function showError(ex) {
  fill(view, h('div', { class: 'banner error' }, `Error: ${ex.message}`));
}

// ------------------------------------------------------------------ hierarchy editor

const ROOT = 'root';
const keyOf = (parentId) => (parentId == null ? ROOT : parentId);

async function renderTreeEditor(treeId) {
  const s = {
    treeId,
    asOf: currentAsOf(),
    tree: null,
    version: null,
    period: { from: null, until: null }, // the state shown is valid during this period
    changeDates: [],                     // dates on which the tree's hierarchy changes
    nodes: new Map(),        // id -> node
    children: new Map(),     // parentKey -> [childId]
    parentOf: new Map(),     // childId -> parentId|null  (presence = in tree)
    original: '',
    originalPos: new Map(),  // childId -> "parent:order"
    rows: new Map(),         // childId -> saved hierarchy row valid on asOf (valid_from / valid_until)
    collapsed: new Set(),
    selected: null,
    paletteQuery: '',
    history: [],
    conflict: null,
    drag: null,
    saving: false,
  };
  // Every date can be edited (changes apply from the as-of date); only a date outside the tree's lifespan cannot.
  const readOnly = () => !s.tree || !s.tree.active;

  // ---- model operations
  const kids = (key) => s.children.get(key) ?? [];
  const setKids = (key, arr) => (arr.length ? s.children.set(key, arr) : s.children.delete(key));
  const inTree = (id) => s.parentOf.has(id);
  const isDescendantOf = (id, ancestor) => {
    for (let p = s.parentOf.get(id); p != null; p = s.parentOf.get(p)) if (p === ancestor) return true;
    return false;
  };
  const detach = (id) => {
    const key = keyOf(s.parentOf.get(id));
    setKids(key, kids(key).filter((c) => c !== id));
  };
  const attach = (id, parentId, index) => {
    const arr = [...kids(keyOf(parentId))];
    arr.splice(index ?? arr.length, 0, id);
    setKids(keyOf(parentId), arr);
    s.parentOf.set(id, parentId);
    if (parentId != null) s.collapsed.delete(parentId);
  };
  const removeSubtree = (id) => {
    detach(id);
    const walk = (n) => { kids(n).forEach(walk); s.children.delete(n); s.parentOf.delete(n); s.collapsed.delete(n); };
    walk(id);
  };
  // Place `id` relative to `targetId` ('before' | 'after' | 'inside') or at the root end (targetId = null).
  const place = (id, targetId, pos) => {
    if (targetId === id) return false;
    if (targetId != null && inTree(id) && isDescendantOf(targetId, id)) return false;
    if (inTree(id)) detach(id);
    if (targetId == null) attach(id, null);
    else if (pos === 'inside') attach(id, targetId);
    else {
      const parent = s.parentOf.get(targetId);
      const idx = kids(keyOf(parent)).indexOf(targetId);
      attach(id, parent, pos === 'before' ? idx : idx + 1);
    }
    return true;
  };
  const moveBy = (id, delta) => {
    const key = keyOf(s.parentOf.get(id));
    const arr = [...kids(key)];
    const i = arr.indexOf(id);
    const j = i + delta;
    if (j < 0 || j >= arr.length) return;
    [arr[i], arr[j]] = [arr[j], arr[i]];
    setKids(key, arr);
    changed();
  };
  const indent = (id) => {
    const arr = kids(keyOf(s.parentOf.get(id)));
    const i = arr.indexOf(id);
    if (i <= 0) return;
    detach(id);
    attach(id, arr[i - 1]);
    changed();
  };
  const outdent = (id) => {
    const parent = s.parentOf.get(id);
    if (parent == null) return;
    place(id, parent, 'after');
    changed();
  };
  const serialize = () => {
    const items = [];
    const walk = (key) => kids(key).forEach((id, i) => {
      items.push({ child_node_id: id, parent_node_id: key === ROOT ? null : key, child_sort_order: i + 1 });
      walk(id);
    });
    walk(ROOT);
    return items;
  };
  const fingerprint = (items) => JSON.stringify([...items].sort((a, b) => a.child_node_id - b.child_node_id));
  const isDirty = () => !readOnly() && fingerprint(serialize()) !== s.original;
  leaveGuard = { dirty: isDirty };

  const visibleOrder = () => {
    const out = [];
    const walk = (key) => kids(key).forEach((id) => { out.push(id); if (!s.collapsed.has(id)) walk(id); });
    walk(ROOT);
    return out;
  };

  // ---- data loading
  async function load() {
    const [nodes, hier, hist] = await Promise.all([
      api('GET', withAsOf('/api/nodes', s.asOf)),
      api('GET', withAsOf(`/api/trees/${treeId}/hierarchy`, s.asOf)),
      api('GET', `/api/trees/${treeId}/history`),
    ]);
    s.nodes = new Map(nodes.map((n) => [n.id, n]));
    s.tree = hier.tree;
    s.version = hier.version;
    s.period = { from: hier.period_from, until: hier.period_until };
    s.changeDates = hier.change_dates;
    s.history = hist;
    s.rows = new Map(hier.items.map((it) => [it.child_node_id, it]));
    s.children = new Map();
    s.parentOf = new Map();
    s.originalPos = new Map();
    const items = [...hier.items].sort((a, b) => a.child_sort_order - b.child_sort_order);
    for (const it of items) {
      const key = keyOf(it.parent_node_id);
      s.children.set(key, [...kids(key), it.child_node_id]);
      s.parentOf.set(it.child_node_id, it.parent_node_id);
    }
    const norm = serialize();
    s.original = fingerprint(norm);
    norm.forEach((it) => s.originalPos.set(it.child_node_id, `${it.parent_node_id}:${it.child_sort_order}`));
    if (s.selected != null && !inTree(s.selected)) s.selected = null;
    s.conflict = null;
  }

  // ---- layout
  const headEl = h('div', { class: 'page-head' });
  const bannerEl = h('div');
  const toolbarEl = h('div', { class: 'toolbar' });
  const treeEl = h('div', { class: 'tree-root', tabindex: '0', 'aria-label': 'Tree hierarchy' });
  const treeCard = h('section', { class: 'card' },
    h('div', { class: 'panel-head' }, h('h2', {}, 'Hierarchy'), h('div', { class: 'spacer' }), h('span', { class: 'muted', id: 'tree-count' })),
    treeEl,
    h('div', { class: 'kbd-help' },
      'Drag nodes to reorder: drop on the upper/lower edge of a row to place before/after it, on the middle to make it a child. Keys: ',
      h('kbd', {}, 'Alt'), '+', h('kbd', {}, '↑'), h('kbd', {}, '↓'), ' move, ',
      h('kbd', {}, 'Alt'), '+', h('kbd', {}, '→'), ' indent, ',
      h('kbd', {}, 'Alt'), '+', h('kbd', {}, '←'), ' outdent, ',
      h('kbd', {}, 'Del'), ' remove.'));
  const paletteListEl = h('ul', { class: 'palette-list' });
  const paletteHintEl = h('div', { class: 'hint' });
  const paletteCard = h('aside', { class: 'card' },
    h('div', { class: 'panel-head' }, h('h2', {}, 'Available nodes')),
    h('div', { class: 'palette-body' },
      h('input', {
        type: 'search', placeholder: 'Filter nodes', style: 'width:100%',
        oninput: (e) => { s.paletteQuery = e.target.value; drawPalette(); },
      }),
      paletteListEl,
      paletteHintEl),
    h('div', { class: 'palette-new' },
      h('button', {
        class: 'btn', style: 'width:100%',
        onclick: () => createDialog('node', (n) => { s.nodes.set(n.id, n); drawPalette(); }, { valid_from: s.asOf }),
      }, '+ New node')));
  const historyEl = h('details', { class: 'history card' });

  fill(view, headEl, bannerEl, toolbarEl,
    h('div', { class: 'editor' }, treeCard, paletteCard), historyEl);

  function changed() {
    drawTree();
    drawPalette();
    drawToolbar();
  }

  function drawAll() {
    drawHead();
    drawBanner();
    drawToolbar();
    drawTree();
    drawPalette();
    drawHistory();
  }

  function drawHead() {
    const t = s.tree;
    fill(headEl,
      h('a', { href: '#/trees' }, '← Trees'),
      h('h1', {}, t.name),
      statusBadge(t, s.asOf),
      h('span', { class: 'sub' }, `#${t.id} · lifespan ${range(t.valid_from, t.valid_until)}`),
      h('div', { class: 'spacer' }),
      h('button', { class: 'btn', onclick: () => changeDialog('tree', t, () => reload(false), { day: t.active ? s.asOf : undefined }) }, 'Change tree…'),
      h('a', { class: 'btn', href: `#/trees/${t.id}/versions`, style: 'text-decoration:none' }, `Versions (${t.version_count})`),
      t.description ? h('p', { class: 'tree-desc' }, t.description) : null);
  }

  function drawBanner() {
    const parts = [];
    if (readOnly()) {
      parts.push(h('div', { class: 'banner warn' },
        `The tree does not exist on ${s.asOf} (lifespan ${range(s.tree.valid_from, s.tree.valid_until)}), so its hierarchy cannot be edited on this date.`,
        h('button', { class: 'btn small', onclick: () => changeDate(today()) }, 'Back to today')));
    } else {
      const until = s.period.until;
      const retro = s.asOf < today();
      parts.push(h('div', { class: `banner ${retro ? 'warn' : 'info'}` },
        h('div', {},
          h('strong', {}, `Hierarchy as of ${s.asOf}. `),
          `This state is valid ${range(s.period.from, until)}. `,
          `Saving applies your changes from ${s.asOf} until ${until ?? 'further notice'}`,
          until ? ` – the change already planned for ${until} is kept.` : '.',
          retro ? ' The date is in the past: saving rewrites the history.' : ''),
        s.asOf !== today() ? h('button', { class: 'btn small', onclick: () => changeDate(today()) }, 'Back to today') : null));
    }
    if (s.conflict) {
      parts.push(h('div', { class: 'banner error' }, s.conflict,
        h('button', { class: 'btn small', onclick: () => reload(true) }, 'Reload (discards your changes)')));
    }
    fill(bannerEl, ...parts);
  }

  function drawToolbar() {
    const dirty = isDirty();
    fill(toolbarEl, 
      h('label', { class: 'muted' }, 'Edit as of ',
        h('input', { type: 'date', value: s.asOf, max: '9999-12-31', onchange: (e) => changeDate(e.target.value || today()) })),
      s.changeDates.length ? h('div', { class: 'timeline', title: 'Dates on which this tree\'s hierarchy changes' },
        h('span', { class: 'muted' }, 'Changes:'),
        s.changeDates.map((d) => h('button', {
          class: `btn small${s.period.from === d ? ' on' : ''}`,
          title: d > today() ? 'Planned change' : 'Past change',
          onclick: () => changeDate(d),
        }, d > today() ? `${d} ⏵` : d))) : null,
      h('button', { class: 'btn', onclick: () => { s.collapsed.clear(); drawTree(); } }, 'Expand all'),
      h('button', {
        class: 'btn', onclick: () => {
          s.children.forEach((arr, key) => { if (key !== ROOT) s.collapsed.add(key); });
          drawTree();
        },
      }, 'Collapse all'),
      h('div', { class: 'spacer' }),
      dirty ? h('span', { class: 'dirty-flag' }, 'Unsaved changes') : null,
      readOnly() ? null : h('button', { class: 'btn', disabled: !dirty || s.saving, onclick: () => reload(true) }, 'Discard changes'),
      readOnly() ? null : h('button', { class: 'btn primary', disabled: !dirty || s.saving, onclick: save }, s.saving ? 'Saving…' : 'Save'),
    );
  }

  function nodeName(id) {
    return s.nodes.get(id)?.name ?? `#${id}`;
  }

  function drawTree() {
    treeEl.classList.toggle('readonly', readOnly());
    const total = s.parentOf.size;
    $('#tree-count', treeCard).textContent = `${total} node${total === 1 ? '' : 's'}`;

    const build = (key) => h('ul', { class: 'tree', role: key === ROOT ? 'tree' : 'group' },
      kids(key).map((id) => {
        const hasKids = kids(id).length > 0;
        const open = !s.collapsed.has(id);
        const node = s.nodes.get(id);
        const pos = `${s.parentOf.get(id)}:${kids(keyOf(s.parentOf.get(id))).indexOf(id) + 1}`;
        const isChanged = !readOnly() && s.originalPos.get(id) !== pos;
        const row = h('div', {
          class: `node-row${s.selected === id ? ' selected' : ''}${isChanged ? ' changed' : ''}`,
          draggable: !readOnly(),
          dataset: { id },
          onclick: () => { s.selected = s.selected === id ? null : id; drawTree(); drawPalette(); treeEl.focus({ preventScroll: true }); },
        },
        h('button', {
          class: `caret${hasKids ? '' : ' leaf'}`, title: open ? 'Collapse' : 'Expand', tabindex: '-1',
          onclick: (e) => { e.stopPropagation(); open ? s.collapsed.add(id) : s.collapsed.delete(id); drawTree(); },
        }, open ? '▼' : '▶'),
        h('span', { class: 'handle', 'aria-hidden': 'true' }, '⋮⋮'),
        h('span', { class: 'name', title: node ? tooltip(node) : null }, nodeName(id)),
        hasKids && !open ? h('span', { class: 'badge' }, kids(id).length) : null,
        tagBadge(node?.tag),
        node && !isValidOn(node, s.asOf) ? h('span', { class: 'badge danger', title: `Node validity ${fmt(node.valid_from)} – ${node.valid_until ?? '∞'}` }, 'not valid') : null,
        s.rows.get(id)?.valid_until && !isChanged
          ? h('span', { class: 'badge warn', title: `Position valid ${range(s.rows.get(id).valid_from, s.rows.get(id).valid_until)}` }, `until ${s.rows.get(id).valid_until}`)
          : null,
        h('code', { class: 'code' }, node?.code ?? `#${id}`),
        h('span', { class: 'ops' },
          s.rows.has(id) && !isChanged
            ? opBtn('📅', `Validity in this tree: ${range(s.rows.get(id).valid_from, s.rows.get(id).valid_until)}…`, () => editRowValidity(s.rows.get(id)))
            : null,
          opBtn('↑', 'Move up (Alt+↑)', () => moveBy(id, -1)),
          opBtn('↓', 'Move down (Alt+↓)', () => moveBy(id, 1)),
          opBtn('←', 'Outdent (Alt+←)', () => outdent(id)),
          opBtn('→', 'Indent under previous sibling (Alt+→)', () => indent(id)),
          opBtn('✕', 'Remove from tree, including children (Del)', () => removeNode(id))));
        wireDrag(row, id);
        return h('li', { role: 'treeitem', 'aria-expanded': hasKids ? String(open) : null },
          row, hasKids && open ? build(id) : null);
      }));

    const rootDrop = readOnly() ? null : h('div', { class: 'root-drop' }, 'Drop here to add at the root level');
    if (rootDrop) wireRootDrop(rootDrop);
    fill(treeEl, 
      total === 0 ? h('div', { class: 'empty' }, readOnly() ? 'The tree had no nodes on this date.' : 'The tree is empty. Drag nodes here from the list on the right.') : build(ROOT),
      rootDrop);
  }

  function opBtn(label, title, fn) {
    return h('button', { class: 'btn icon', title, 'aria-label': title, onclick: (e) => { e.stopPropagation(); fn(); } }, label);
  }

  function removeNode(id) {
    const count = (n) => 1 + kids(n).reduce((sum, c) => sum + count(c), 0);
    const n = count(id);
    if (n > 1 && !confirm(`Remove "${nodeName(id)}" and its ${n - 1} descendant node(s) from the tree?`)) return;
    removeSubtree(id);
    if (s.selected != null && !inTree(s.selected)) s.selected = null;
    changed();
  }

  // ---- drag & drop
  function clearDropMarks() {
    treeEl.querySelectorAll('.drop-before,.drop-after,.drop-inside,.over').forEach((el) =>
      el.classList.remove('drop-before', 'drop-after', 'drop-inside', 'over'));
  }
  function dropPos(row, e) {
    const r = row.getBoundingClientRect();
    const y = (e.clientY - r.top) / r.height;
    return y < 0.28 ? 'before' : y > 0.72 ? 'after' : 'inside';
  }
  function canDrop(targetId) {
    if (!s.drag || readOnly()) return false;
    const id = s.drag.id;
    if (id === targetId) return false;
    if (inTree(id) && isDescendantOf(targetId, id)) return false;
    return true;
  }
  function startDrag(e, id) {
    s.drag = { id };
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(id));
  }
  function endDrag() {
    s.drag = null;
    clearDropMarks();
    treeEl.querySelectorAll('.dragging').forEach((el) => el.classList.remove('dragging'));
  }
  function wireDrag(row, id) {
    if (readOnly()) return;
    row.addEventListener('dragstart', (e) => { e.stopPropagation(); startDrag(e, id); row.classList.add('dragging'); });
    row.addEventListener('dragend', endDrag);
    row.addEventListener('dragover', (e) => {
      if (!canDrop(id)) return;
      e.preventDefault();
      const pos = dropPos(row, e);
      if (!row.classList.contains(`drop-${pos}`)) { clearDropMarks(); row.classList.add(`drop-${pos}`); }
    });
    row.addEventListener('dragleave', (e) => {
      if (!row.contains(e.relatedTarget)) row.classList.remove('drop-before', 'drop-after', 'drop-inside');
    });
    row.addEventListener('drop', (e) => {
      if (!canDrop(id)) return;
      e.preventDefault();
      const dragged = s.drag.id;
      const pos = dropPos(row, e);
      endDrag();
      if (place(dragged, id, pos)) { s.selected = dragged; changed(); }
    });
  }
  function wireRootDrop(el) {
    el.addEventListener('dragover', (e) => { if (s.drag) { e.preventDefault(); el.classList.add('over'); } });
    el.addEventListener('dragleave', () => el.classList.remove('over'));
    el.addEventListener('drop', (e) => {
      if (!s.drag) return;
      e.preventDefault();
      const dragged = s.drag.id;
      endDrag();
      if (place(dragged, null)) { s.selected = dragged; changed(); }
    });
  }

  // ---- keyboard
  treeEl.addEventListener('keydown', (e) => {
    const id = s.selected;
    if (id == null || !inTree(id)) return;
    const order = visibleOrder();
    let handled = true;
    if (e.altKey && !readOnly()) {
      if (e.key === 'ArrowUp') moveBy(id, -1);
      else if (e.key === 'ArrowDown') moveBy(id, 1);
      else if (e.key === 'ArrowRight') indent(id);
      else if (e.key === 'ArrowLeft') outdent(id);
      else handled = false;
    } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      const i = order.indexOf(id) + (e.key === 'ArrowUp' ? -1 : 1);
      if (i >= 0 && i < order.length) { s.selected = order[i]; drawTree(); }
    } else if (e.key === 'ArrowRight') { s.collapsed.delete(id); drawTree(); }
    else if (e.key === 'ArrowLeft') { s.collapsed.add(id); drawTree(); }
    else if ((e.key === 'Delete' || e.key === 'Backspace') && !readOnly()) removeNode(id);
    else if (e.key === 'Escape') { s.selected = null; drawTree(); drawPalette(); }
    else handled = false;
    if (handled) {
      e.preventDefault();
      treeEl.querySelector('.node-row.selected')?.scrollIntoView({ block: 'nearest' });
    }
  });

  // ---- palette
  function drawPalette() {
    const q = s.paletteQuery.trim().toLowerCase();
    const avail = [...s.nodes.values()]
      .filter((n) => !inTree(n.id))
      .filter((n) => !q || String(n.id) === q
        || [n.name, n.code, n.tag, n.description].some((v) => v && v.toLowerCase().includes(q)))
      .sort((a, b) => (isValidOn(b, s.asOf) - isValidOn(a, s.asOf)) || byName(a, b));
    const target = s.selected != null && inTree(s.selected) ? nodeName(s.selected) : null;
    paletteHintEl.textContent = readOnly() ? ''
      : target ? `“+” adds the node under “${target}”.` : '“+” adds the node at the root level. Select a node in the tree to add under it.';
    fill(paletteListEl, ...(avail.length === 0
      ? [h('li', { class: 'muted', style: 'cursor:default' }, q ? 'No matches.' : 'All nodes are in the tree.')]
      : avail.map((n) => {
        const valid = isValidOn(n, s.asOf);
        const li = h('li', { class: valid ? '' : 'inactive', draggable: !readOnly(), title: tooltip(n) },
          h('span', { class: 'name' }, n.name),
          tagBadge(n.tag),
          valid ? null : h('span', { class: 'badge danger' }, 'not valid'),
          h('code', { class: 'code' }, n.code),
          readOnly() ? null : h('button', {
            class: 'btn icon', title: 'Add to tree', 'aria-label': `Add ${n.name} to tree`,
            onclick: () => {
              const parent = s.selected != null && inTree(s.selected) ? s.selected : null;
              attach(n.id, parent);
              changed();
            },
          }, '+'));
        if (!readOnly()) {
          li.addEventListener('dragstart', (e) => startDrag(e, n.id));
          li.addEventListener('dragend', endDrag);
        }
        return li;
      })));
  }

  // ---- history
  function drawHistory() {
    const rows = s.history;
    fill(historyEl, 
      h('summary', {}, `Change history (${rows.length} rows)`),
      h('div', { class: 'scroll' }, rows.length === 0
        ? h('div', { class: 'empty' }, 'No hierarchy rows yet.')
        : h('table', { class: 'data' },
          h('thead', {}, h('tr', {},
            h('th', {}, 'Node'), h('th', {}, 'Parent'), h('th', {}, 'Order'),
            h('th', {}, 'Valid from'), h('th', {}, 'Valid until'), h('th', {}, 'Status'), h('th', {}))),
          h('tbody', {}, rows.map((r) => h('tr', { class: r.active ? '' : 'inactive' },
            h('td', { class: 'name' }, nodeName(r.child_node_id), ' ', h('code', { class: 'code' }, s.nodes.get(r.child_node_id)?.code ?? `#${r.child_node_id}`)),
            h('td', {}, r.parent_node_id == null ? h('span', { class: 'muted' }, '(root)') : nodeName(r.parent_node_id)),
            h('td', { class: 'num' }, r.child_sort_order),
            h('td', { class: 'num' }, fmt(r.valid_from)),
            h('td', { class: 'num' }, fmt(r.valid_until)),
            h('td', {}, versionBadge(r)),
            h('td', { class: 'actions' }, h('button', { class: 'btn small', onclick: () => editRowValidity(r) }, 'Validity…'))))))));
  }

  // ---- actions
  function editRowValidity(row) {
    if (isDirty()) { toast('Save or discard your changes to the hierarchy first.', 'warn'); return; }
    const parent = row.parent_node_id == null ? 'the root level' : `“${nodeName(row.parent_node_id)}”`;
    openEditDialog({
      kind: 'row', mode: 'lifespan',
      title: `“${nodeName(row.child_node_id)}” under ${parent}`,
      values: { valid_from: row.valid_from, valid_until: row.valid_until },
      extra: h('p', { class: 'hint' },
        `Currently valid ${range(row.valid_from, row.valid_until)}. Changes when the node is in this position of the tree. `,
        'An adjacent row of the same node (e.g. its previous or next position) is shortened if the new period overlaps it. ',
        'Child nodes must fit inside the period in which their parent is in the tree.'),
      onSave: async (body) => {
        const res = await api('PUT', `/api/trees/${treeId}/hierarchy/row-validity`, {
          version: s.version, child_node_id: row.child_node_id,
          row_valid_from: row.valid_from, row_valid_until: row.valid_until, ...body,
        });
        toast(`Validity saved: ${range(res.row.valid_from, res.row.valid_until)}.`);
        res.warnings.forEach((w) => toast(w, 'warn'));
        await reload(false);
      },
    });
  }

  async function changeDate(d) {
    if (d === s.asOf) { setAsOf(d, { rerender: false }); return; }
    if (isDirty() && !confirm('Discard unsaved changes?')) { drawToolbar(); setAsOf(s.asOf, { rerender: false }); return; }
    s.asOf = d;
    setAsOf(d, { rerender: false });
    await reload(false);
  }
  asOfListener = changeDate;

  async function reload(confirmDiscard) {
    if (confirmDiscard && isDirty() && !confirm('Discard unsaved changes?')) return;
    try {
      await load();
      drawAll();
    } catch (ex) { toast(ex.message, 'error'); }
  }

  async function save() {
    if (s.asOf < today() && !confirm(`The change is retroactive (from ${s.asOf}). It rewrites history that other systems may already have loaded. Continue?`)) return;
    s.saving = true;
    drawToolbar();
    try {
      const res = await api('PUT', `/api/trees/${treeId}/hierarchy`, { version: s.version, effective_from: s.asOf, items: serialize() });
      const parts = [];
      if (res.added) parts.push(`${res.added} added`);
      if (res.moved) parts.push(`${res.moved} moved`);
      if (res.removed) parts.push(`${res.removed} removed`);
      toast(`Saved, effective ${range(res.applied_from, res.applied_until)}: ${parts.join(', ') || 'no changes'}.`);
      res.warnings.forEach((w) => toast(w, 'warn'));
      await load();
    } catch (ex) {
      if (ex.status === 409) s.conflict = ex.message;
      else toast(ex.message, 'error');
    } finally {
      s.saving = false;
      drawAll();
    }
  }

  // ---- initial load
  view.prepend(h('p', { class: 'muted', id: 'loading' }, 'Loading…'));
  try {
    await load();
  } catch (ex) {
    leaveGuard = null;
    return showError(ex);
  }
  $('#loading')?.remove();
  drawAll();
}

// ------------------------------------------------------------------ start

(async () => {
  try {
    info = await api('GET', '/api/info');
    const badge = $('#db-badge');
    badge.textContent = info.in_memory ? 'Test mode: in-memory database' : `DB: ${info.database}`;
    badge.title = `${info.dialect} · ${info.database}`;
    badge.classList.toggle('memory', info.in_memory);
  } catch { /* use browser date */ }
  initAsOfBar();
  route();
})();
