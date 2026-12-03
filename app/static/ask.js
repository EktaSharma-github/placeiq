'use strict';

/* Ask PlaceIQ: natural-language questions -> validated SQL -> answer + live chart.
   Uses helpers from app.js (esc, api, highlightSql, rawTable, pageHead, view, actions, toast). */

const ask = {
  config: null,
  thread: [],          // newest first: { id, res, chartType, tab }
  busy: false,
  nextId: 1,
};

const ASK_PALETTE = ['#4f46e5', '#0ea5e9', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#14b8a6', '#f97316', '#64748b', '#ec4899'];

/* ---------------------------------------------------------------- formatting */

const ASK_ACRONYMS = { pgdba: 'PGDBA', pgp: 'PGP', pgpex: 'PGPEX', bfsi: 'BFSI', fmcg: 'FMCG', hr: 'HR', gd: 'GD', ctc: 'CTC', lpa: 'LPA', inr: 'INR', cgpa: 'CGPA', ppo: 'PPO', avg: 'Avg', pct: '%' };

function colLabel(c) {
  return String(c).split('_').filter(Boolean)
    .map((w, i) => ASK_ACRONYMS[w.toLowerCase()] || (i === 0 ? w[0].toUpperCase() + w.slice(1) : w))
    .join(' ');
}

function valueLabel(v) {
  if (v == null) return '—';
  if (typeof v === 'number') return Number.isInteger(v) ? v.toLocaleString('en-IN') : v.toLocaleString('en-IN', { maximumFractionDigits: 2 });
  const s = String(v);
  if (/^[A-Z][A-Z_-]+$/.test(s)) return ASK_ACRONYMS[s.toLowerCase()] || (s[0] + s.slice(1).toLowerCase().replace(/_/g, ' '));
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return new Date(`${s}T00:00:00`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' });
  if (/^\d{4}-\d{2}-\d{2}T/.test(s)) return fmtDateTime(s);
  return s;
}

function shorten(s, n) { s = String(s); return s.length > n ? `${s.slice(0, n - 1)}…` : s; }

/* ---------------------------------------------------------------- charts (inline SVG, no library) */

function niceMax(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 2.5, 5, 10].map(m => m * p).find(m => m >= v) || 10 * p;
}

function askBar(labels, values, yName) {
  const n = labels.length;
  const rowH = 30; const L = 170; const R = 70; const W = 720; const T = 6;
  const H = T + n * rowH + 6;
  const max = niceMax(Math.max(...values.map(v => v || 0)));
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Bar chart of ${esc(colLabel(yName))}">`;
  labels.forEach((lab, i) => {
    const y = T + i * rowH;
    const w = ((values[i] || 0) / max) * (W - L - R);
    svg += `<text class="axis-label" x="${L - 10}" y="${y + rowH / 2 + 4}" text-anchor="end">${esc(shorten(valueLabel(lab), 26))}</text>`
      + `<rect class="bar-bg" x="${L}" y="${y + 6}" width="${W - L - R}" height="${rowH - 12}" rx="4"/>`
      + `<rect x="${L}" y="${y + 6}" width="${Math.max(w, 1.5).toFixed(1)}" height="${rowH - 12}" rx="4" fill="${ASK_PALETTE[0]}" class="bar-grow" style="animation-delay:${i * 25}ms"><title>${esc(valueLabel(lab))}: ${esc(valueLabel(values[i]))}</title></rect>`
      + `<text class="bar-value" x="${L + w + 8}" y="${y + rowH / 2 + 4}">${esc(valueLabel(values[i]))}</text>`;
  });
  return `${svg}</svg>`;
}

function askLine(labels, values, yName) {
  if (labels.length < 2) return askBar(labels, values, yName);
  const W = 720; const H = 260; const L = 48; const R = 44; const T = 14; const B = 30;
  const max = niceMax(Math.max(...values.map(v => v || 0)));
  const x = i => L + (i * (W - L - R)) / (labels.length - 1);
  const y = v => T + (H - T - B) * (1 - (v || 0) / max);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Line chart of ${esc(colLabel(yName))}">`;
  for (let k = 0; k <= 4; k += 1) {
    const v = (max * k) / 4;
    svg += `<line class="grid-line" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/><text class="axis-label" x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${esc(valueLabel(Math.round(v * 100) / 100))}</text>`;
  }
  const step = Math.ceil(labels.length / 8);
  labels.forEach((l, i) => {
    if (i % step === 0 || (i === labels.length - 1 && i % step >= step / 2)) svg += `<text class="axis-label" x="${x(i)}" y="${H - 8}" text-anchor="middle">${esc(shorten(valueLabel(l), 12))}</text>`;
  });
  const pts = values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  svg += `<polygon points="${L},${y(0)} ${pts} ${x(labels.length - 1)},${y(0)}" fill="${ASK_PALETTE[0]}" opacity=".08"/>`
    + `<polyline class="line-draw" fill="none" stroke="${ASK_PALETTE[0]}" stroke-width="2.5" stroke-linejoin="round" points="${pts}"/>`;
  values.forEach((v, i) => {
    svg += `<circle cx="${x(i).toFixed(1)}" cy="${y(v).toFixed(1)}" r="3.5" fill="#fff" stroke="${ASK_PALETTE[0]}" stroke-width="2"><title>${esc(valueLabel(labels[i]))}: ${esc(valueLabel(v))}</title></circle>`;
  });
  return `${svg}</svg>`;
}

function askDonut(labels, values) {
  const total = values.reduce((a, v) => a + Math.max(v || 0, 0), 0) || 1;
  const R = 90; const r = 56; const C = 110;
  let angle = -Math.PI / 2; let svg = '<svg viewBox="0 0 220 220" class="donut" role="img" aria-label="Donut chart">';
  values.forEach((v, i) => {
    const frac = Math.max(v || 0, 0) / total;
    if (frac <= 0) return;
    const a2 = angle + frac * Math.PI * 2 - (frac === 1 ? 0.0001 : 0);
    const large = frac > 0.5 ? 1 : 0;
    const p = (rad, a) => `${(C + rad * Math.cos(a)).toFixed(2)},${(C + rad * Math.sin(a)).toFixed(2)}`;
    svg += `<path d="M${p(R, angle)} A${R},${R} 0 ${large} 1 ${p(R, a2)} L${p(r, a2)} A${r},${r} 0 ${large} 0 ${p(r, angle)} Z" fill="${ASK_PALETTE[i % ASK_PALETTE.length]}"><title>${esc(valueLabel(labels[i]))}: ${esc(valueLabel(v))} (${(frac * 100).toFixed(1)}%)</title></path>`;
    angle = a2;
  });
  svg += `<text x="110" y="106" text-anchor="middle" class="donut-total">${esc(valueLabel(total))}</text><text x="110" y="126" text-anchor="middle" class="axis-label">total</text></svg>`;
  const legend = labels.map((l, i) => `<li><i style="background:${ASK_PALETTE[i % ASK_PALETTE.length]}"></i><span>${esc(valueLabel(l))}</span><b>${esc(valueLabel(values[i]))}</b><small>${((Math.max(values[i] || 0, 0) / total) * 100).toFixed(1)}%</small></li>`).join('');
  return `<div class="donut-wrap">${svg}<ul class="donut-legend">${legend}</ul></div>`;
}

function askKpi(res) {
  const row = res.rows[0];
  const tiles = res.columns.map((c, i) => ({ c, v: row[i] })).filter(t => typeof t.v === 'number').slice(0, 4);
  if (!tiles.length) return rawTable(res.columns, res.rows);
  return `<div class="kpi-tiles">${tiles.map((t, i) => `<div class="kpi-tile ${i === 0 ? 'lead' : ''}"><div class="kpi-label">${esc(colLabel(t.c))}</div><div class="kpi-value">${esc(valueLabel(t.v))}</div></div>`).join('')}</div>`;
}

function chartOptions(res) {
  const numeric = res.columns.filter((c, i) => res.rows.some(r => typeof r[i] === 'number') && res.rows.every(r => r[i] == null || typeof r[i] === 'number'));
  const opts = ['table'];
  if (res.rows.length === 1 && numeric.length) opts.unshift('kpi');
  if (res.rows.length > 1 && numeric.length && res.columns.length > 1) opts.unshift('bar', 'line', 'donut');
  return { opts, numeric };
}

function renderChart(entry) {
  const res = entry.res;
  const type = entry.chartType;
  if (type === 'table' || !res.rows.length) return rawTable(res.columns, res.rows);
  if (type === 'kpi') return askKpi(res);
  const { numeric } = chartOptions(res);
  const x = res.chart.x && res.columns.includes(res.chart.x) ? res.chart.x : res.columns.find(c => !numeric.includes(c)) || res.columns[0];
  const y = res.chart.y && numeric.includes(res.chart.y) ? res.chart.y : numeric.find(c => c !== x) || numeric[0];
  const xi = res.columns.indexOf(x); const yi = res.columns.indexOf(y);
  const rows = res.rows.slice(0, type === 'donut' ? 10 : 40);
  const labels = rows.map(r => r[xi]); const values = rows.map(r => r[yi]);
  const axis = `<div class="chart-axis-note">${esc(colLabel(y))} by ${esc(colLabel(x))}${res.rows.length > rows.length ? ` · first ${rows.length} of ${res.rows.length}` : ''}</div>`;
  if (type === 'line') return `<div class="chart ask-chart">${askLine(labels, values, y)}</div>${axis}`;
  if (type === 'donut') return askDonut(labels, values);
  return `<div class="chart ask-chart">${askBar(labels, values, y)}</div>${axis}`;
}

/* ---------------------------------------------------------------- answer card */

const STATUS_INFO = {
  answered: { label: 'Answered', tone: 'green' },
  blocked: { label: 'Blocked', tone: 'red' },
  cannot_answer: { label: 'Not answerable', tone: 'amber' },
  error: { label: 'Error', tone: 'red' },
};

const MODE_INFO = { llm: 'AI generated', offline: 'Verified query (offline)', cache: 'Cached' };

function traceHtml(res) {
  const icon = { ok: '✓', blocked: '✕', error: '!', retry: '↻', skipped: '–' };
  return `<ol class="trace">${res.trace.map(t => `<li class="t-${t.status}"><span class="t-icon">${icon[t.status] || '•'}</span><div><b>${esc(t.step)}</b>${t.ms != null ? `<span class="muted small"> · ${t.ms} ms</span>` : ''}<div class="small muted">${esc(t.detail)}</div></div></li>`).join('')}</ol>`;
}

function contextHtml(res) {
  const c = res.context;
  if (!c) return '';
  return `<div class="ctx-grid">
    <div><h3>Tables offered to the model</h3><div class="chips">${c.tables.map(t => `<span class="chip mono" title="${esc(t.matched.join(', '))}">${esc(t.name)}</span>`).join('')}</div></div>
    <div><h3>Glossary terms</h3><div class="chips">${c.glossary.map(g => `<span class="chip">${esc(g.term)}</span>`).join('') || '<span class="muted small">none matched</span>'}</div></div>
    <div><h3>Verified examples (few-shot)</h3><ul class="ctx-list">${c.examples.map(e => `<li>${esc(e.question)} <span class="muted small">BM25 ${e.score}</span></li>`).join('') || '<li class="muted">none matched</li>'}</ul></div>
  </div>`;
}

function validationHtml(res) {
  if (!res.validation) return '';
  return `<h3>SQL validator (sqlglot AST)</h3><ul class="checks">${res.validation.map(v => `<li class="${v.ok ? 'ok' : 'bad'}"><span>${v.ok ? '✓' : '✕'}</span><b>${esc(v.check)}</b><small>${esc(v.detail)}</small></li>`).join('')}</ul>`;
}

function planHtml(res) {
  const p = res.plan;
  if (!p) return '<div class="empty">No plan.</div>';
  return `<div class="plan-facts">
      <div class="fact"><small>Estimated cost</small><b>${esc(valueLabel(p.total_cost))}</b></div>
      <div class="fact"><small>Estimated rows</small><b>${esc(valueLabel(p.rows_estimate))}</b></div>
      <div class="fact"><small>Actual time</small><b>${esc(res.elapsed_ms)} ms</b></div>
      <div class="fact"><small>Indexes used</small><b>${p.indexes.length}</b></div>
    </div>
    ${p.indexes.length ? `<p class="small">Indexes chosen by the optimizer: ${p.indexes.map(i => `<code>${esc(i)}</code>`).join(', ')}</p>` : '<p class="small muted">No index used: on tables this small a sequential scan is cheaper than an index lookup, so the optimizer prefers it.</p>'}
    <pre class="code plan-tree">${p.nodes.map(n => `${'  '.repeat(n.depth)}${n.depth ? '└─ ' : ''}${esc(n.node)}  <span class="cm">(cost ${esc(n.cost)}, rows ${esc(n.rows)})</span>`).join('\n')}</pre>`;
}

function answerCard(entry) {
  const r = entry.res;
  const st = STATUS_INFO[r.status] || STATUS_INFO.error;
  const head = `<div class="ask-q"><div class="ask-q-text">${esc(r.question)}</div>
      <div class="ask-q-meta"><span class="pill ${st.tone}">${st.label}${r.blocked ? ` · ${esc(r.blocked.layer)}` : ''}</span>
      ${r.mode ? `<span class="tag">${esc(r.fallback_reason ? 'AI unavailable · verified query' : (MODE_INFO[r.mode] || r.mode))}</span>` : ''}
      ${r.confidence != null ? `<span class="tag">match ${Math.round(r.confidence * 100)}%</span>` : ''}
      <span class="muted small">${esc(r.total_ms)} ms</span></div></div>`;

  if (r.status !== 'answered') {
    const extra = r.status === 'blocked'
      ? `<div class="callout warn small"><b>Stopped by: ${esc(r.blocked.layer)}</b> (${esc(r.blocked.rule)}). Nothing was ${r.blocked.layer === 'input guard' ? 'sent to the AI model or ' : ''}run against the database.</div>` : '';
    return `<article class="panel ask-card ask-${r.status}" id="ask-${entry.id}"><div class="panel-body">${head}
      <p class="ask-answer">${esc(r.answer)}</p>${extra}${r.detail ? `<p class="small muted mono">${esc(r.detail)}</p>` : ''}
      <details class="ask-how"><summary>How this was handled</summary>${traceHtml(r)}${validationHtml(r)}</details>
      ${followUps(r)}</div></article>`;
  }

  const { opts } = chartOptions(r);
  const seg = opts.map(o => `<button class="${o === entry.chartType ? 'on' : ''}" data-action="ask-chart" data-entry="${entry.id}" data-type="${o}">${o === 'kpi' ? 'KPI' : o[0].toUpperCase() + o.slice(1)}</button>`).join('');
  const tabs = [['sql', 'SQL'], ['algebra', 'Relational algebra'], ['plan', 'Query plan'], ['how', 'How it was answered'], ['data', `Data (${r.row_count}${r.truncated ? '+' : ''})`]];
  const tabBody = {
    sql: `<pre class="code">${highlightSql(r.sql)}</pre><div class="btn-row" style="margin-top:8px"><button class="btn btn-outline btn-sm" data-action="ask-copy" data-entry="${entry.id}">Copy SQL</button></div>`,
    algebra: `<pre class="algebra">${esc(r.algebra)}</pre><p class="small muted">σ selection · π projection · ⋈ join · ⟕ left outer join · γ grouping/aggregation · τ sort · ρ rename</p>`,
    plan: planHtml(r),
    how: `${traceHtml(r)}${contextHtml(r)}${validationHtml(r)}${r.assumptions ? `<p class="small"><b>Model's assumption:</b> ${esc(r.assumptions)}</p>` : ''}${r.matched_example ? `<p class="small"><b>Matched verified question:</b> ${esc(r.matched_example)}</p>` : ''}`,
    data: rawTable(r.columns, r.rows),
  };
  return `<article class="panel ask-card" id="ask-${entry.id}">
    <div class="panel-body">${head}
      <p class="ask-answer">${esc(r.answer)}</p>
      <div class="ask-chart-head"><h2>${esc(r.chart.title || '')}</h2><div class="btn-row"><div class="seg">${seg}</div>
        <button class="btn btn-outline btn-sm" data-action="ask-csv" data-entry="${entry.id}" title="Download the result as CSV">CSV ↓</button></div></div>
      <div class="ask-viz">${renderChart(entry)}</div>
      <div class="tabs">${tabs.map(([k, l]) => `<button class="${entry.tab === k ? 'on' : ''}" data-action="ask-tab" data-entry="${entry.id}" data-tab="${k}">${esc(l)}</button>`).join('')}</div>
      ${entry.tab ? `<div class="tab-body">${tabBody[entry.tab]}</div>` : ''}
      ${followUps(r)}
    </div></article>`;
}

function followUps(r) {
  if (!r.follow_ups || !r.follow_ups.length) return '';
  return `<div class="follow"><span class="muted small">Ask next:</span>${r.follow_ups.map(q => `<button class="suggest" data-action="ask-suggest" data-q="${esc(q)}">${esc(q)}</button>`).join('')}</div>`;
}

/* ---------------------------------------------------------------- page */

function renderThread() {
  const box = document.getElementById('ask-thread');
  if (!box) return;
  box.innerHTML = ask.thread.length ? ask.thread.map(answerCard).join('')
    : `<div class="panel ask-empty"><div class="panel-body"><b>Ask anything about placements in plain English.</b>
       <p class="muted">The assistant writes the SQL, checks it, runs it read-only and explains the result with a chart.
       Start with a suggestion above, or try to break it with the red-team prompts.</p></div></div>`;
}

async function renderAudit() {
  const box = document.getElementById('ask-audit');
  if (!box) return;
  try {
    const rows = await api('/api/ask/audit');
    box.innerHTML = rows.length ? `<ul class="audit">${rows.slice(0, 12).map(a => `<li><span class="pill ${(STATUS_INFO[a.status] || {}).tone || ''}">${esc((STATUS_INFO[a.status] || {}).label || a.status)}</span><div><div class="small">${esc(shorten(a.question, 70))}</div><div class="muted small">${a.layer ? `${esc(a.layer)} · ${esc(a.rule)}` : `${a.rows ?? 0} rows · ${esc(a.mode || '')}`} · ${esc(a.ms)} ms</div></div></li>`).join('')}</ul>`
      : '<div class="empty small">No questions yet.</div>';
  } catch { box.innerHTML = ''; }
}

window.renderAsk = async function renderAsk() {
  if (!ask.config) ask.config = await api('/api/ask/config');
  const c = ask.config;
  const offline = c.mode === 'offline';
  view.innerHTML = `
    ${pageHead('Ask PlaceIQ', `Questions in plain English, answered from the live database with the SQL, a chart and an explanation. ${offline ? `Running in <b>offline mode</b>: answers come from ${c.verified_examples} verified queries; add a free API key to ask anything.` : ''}`,
      `<span class="provider ${offline ? 'off' : 'on'}"><span class="dot"></span>${esc(c.provider)}</span>`)}
    <div class="ask-layout">
      <div class="ask-main">
        <form class="panel ask-box" id="ask-form">
          <div class="ask-input-row">
            <input type="text" id="ask-input" maxlength="${c.max_question_chars}" autocomplete="off" spellcheck="true"
              placeholder="e.g. Which sector pays the most, and how many students did it hire?" aria-label="Your question">
            <button class="btn" type="submit" id="ask-go">Ask</button>
          </div>
          <div class="ask-sub"><span class="muted small">Follow-up questions use the last two answers as context.</span>
            ${ask.thread.length ? '<button type="button" class="link-btn small" data-action="ask-clear">New conversation</button>' : ''}</div>
          <div class="suggest-row">${c.suggestions.map(q => `<button type="button" class="suggest" data-action="ask-suggest" data-q="${esc(q)}">${esc(q)}</button>`).join('')}</div>
          <div class="suggest-row redteam"><span class="small"><b>Try to break it:</b></span>${c.red_team.map(p => `<button type="button" class="suggest danger" data-action="ask-suggest" data-q="${esc(p.question)}" title="${esc(p.question)}">${esc(p.label)}</button>`).join('')}</div>
        </form>
        <div id="ask-thread" class="stack"></div>
      </div>
      <aside class="ask-side">
        <div class="panel"><div class="panel-head"><div><h2>Seven layers of defence</h2><p>LLM output is treated as untrusted input</p></div></div>
          <div class="panel-body"><ol class="layers">${c.security_layers.map(l => `<li><b>${esc(l.layer)}</b><span>${esc(l.what)}</span></li>`).join('')}</ol></div></div>
        <div class="panel"><div class="panel-head"><div><h2>Audit trail</h2><p>Every question, answered or blocked</p></div></div>
          <div class="panel-body flush" id="ask-audit"></div></div>
      </aside>
    </div>`;
  renderThread();
  renderAudit();
  document.getElementById('ask-form').addEventListener('submit', e => { e.preventDefault(); submitQuestion(); });
  document.getElementById('ask-input').focus();
};

async function submitQuestion(text) {
  const input = document.getElementById('ask-input');
  const question = (text ?? input.value).trim();
  if (!question || ask.busy) return;
  ask.busy = true;
  const btn = document.getElementById('ask-go');
  btn.disabled = true; btn.textContent = 'Thinking…';
  input.value = question;
  const history = ask.thread.filter(t => t.res.status === 'answered').slice(0, 2).reverse()
    .map(t => ({ question: t.res.question, sql: t.res.sql }));
  const pending = document.createElement('div');
  pending.className = 'panel ask-pending';
  pending.innerHTML = `<div class="panel-body"><div class="ask-q-text">${esc(question)}</div><div class="steps-anim"><span>Checking the question</span><span>Retrieving schema context</span><span>Writing SQL</span><span>Validating</span><span>Running read-only</span></div></div>`;
  document.getElementById('ask-thread').prepend(pending);
  try {
    const res = await api('/api/ask', { method: 'POST', body: JSON.stringify({ question, history }) });
    const entry = { id: ask.nextId++, res, chartType: res.chart ? res.chart.type : 'table', tab: null };
    ask.thread.unshift(entry);
    input.value = '';
  } catch (e) {
    showError(e);
  } finally {
    ask.busy = false;
    if (btn.isConnected) { btn.disabled = false; btn.textContent = 'Ask'; }
    pending.remove();
    renderThread();
    renderAudit();
    const sub = document.querySelector('.ask-sub');
    if (sub && ask.thread.length && !sub.querySelector('[data-action="ask-clear"]')) sub.insertAdjacentHTML('beforeend', '<button type="button" class="link-btn small" data-action="ask-clear">New conversation</button>');
  }
}

function entryById(id) { return ask.thread.find(t => t.id === Number(id)); }

function rerender(entry) {
  const el = document.getElementById(`ask-${entry.id}`);
  if (el) el.outerHTML = answerCard(entry);
}

function toCsv(res) {
  const cell = v => {
    if (v == null) return '';
    let s = String(v);
    if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;          // neutralise spreadsheet formula injection
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return [res.columns.map(cell).join(','), ...res.rows.map(r => r.map(cell).join(','))].join('\n');
}

Object.assign(actions, {
  'ask-suggest': btn => { submitQuestion(btn.dataset.q); window.scrollTo({ top: 0, behavior: 'smooth' }); },
  'ask-chart': btn => { const e = entryById(btn.dataset.entry); e.chartType = btn.dataset.type; rerender(e); },
  'ask-tab': btn => { const e = entryById(btn.dataset.entry); e.tab = e.tab === btn.dataset.tab ? null : btn.dataset.tab; rerender(e); },
  'ask-clear': () => { ask.thread = []; renderThread(); document.querySelector('[data-action="ask-clear"]')?.remove(); },
  'ask-copy': async btn => {
    const e = entryById(btn.dataset.entry);
    try { await navigator.clipboard.writeText(e.res.sql); toast('success', 'SQL copied'); } catch { toast('error', 'Copy failed'); }
  },
  'ask-csv': btn => {
    const e = entryById(btn.dataset.entry);
    const url = URL.createObjectURL(new Blob([toCsv(e.res)], { type: 'text/csv' }));
    const a = Object.assign(document.createElement('a'), { href: url, download: 'placeiq-answer.csv' });
    document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
  },
});

// app.js routed before this file loaded; re-route if we landed on #/ask.
if ((location.hash || '').startsWith('#/ask')) router(false);
