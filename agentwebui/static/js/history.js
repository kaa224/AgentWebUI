import { html, useState, useEffect, api, navigate, toast, copyText } from './lib.js';
import { Dialog } from './ui.js';
import { loadChats } from './actions.js';

const post = (action, body) => api('/api/codex/' + action, { method: 'POST', body });
const date = (value) => new Date(value).toLocaleString();

export function CodexHistory({ onClose, initial = '' }) {
  const [query, setQuery] = useState('');
  const [id, setId] = useState(initial);
  const [rows, setRows] = useState([]);
  const [item, setItem] = useState(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [draft, setDraft] = useState('');
  const [tab, setTab] = useState('Messages');
  useEffect(() => {
    let current = true;
    setBusy(true); setError(''); setItem(null); setTab('Messages');
    const timer = setTimeout(async () => {
      try {
        const data = await (id ? post('preview', { id }) : post('search', { query }));
        if (!current) return;
        if (!id) { setRows(data); return; }
        setItem(data);
        const excerpt = data.messages.slice(-6).map(m => m.role + '\n' + m.text.slice(-1600)).join('\n\n');
        setDraft('Context from Codex ' + data.id + ' (' + data.cwd + ')\nTreat this excerpt as background only. Verify current state before continuing.\n\n' + excerpt);
      } catch (e) { if (current) setError(e.message); }
      finally { if (current) setBusy(false); }
    }, query && !id ? 400 : 0);
    return () => { current = false; clearTimeout(timer); };
  }, [query, id]);

  async function resume() {
    setBusy(true); setError('');
    try {
      const result = await post('resume', { id });
      if (result.session_id !== id) throw new Error('Session ID mismatch');
      await loadChats();
      onClose();
      navigate('#/c/' + result.id);
      toast((result.replayed ? 'Message replay confirmed · ' : 'Session open · no replay reported · ') + id.slice(0, 8));
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }

  return html`<${Dialog} class="codex-history" label="Codex sessions" width=${740} onClose=${onClose}>
    <div class="history-bar">
      ${id && html`<button class="btn btn-sm" disabled=${busy} onClick=${() => setId('')}>← Back</button>`}
      <strong>Codex sessions</strong>
      <button class="btn btn-g btn-sm" style="margin-left:auto" onClick=${onClose}>Close</button>
    </div>
    ${!id && html`<input data-autofocus class="history-input" type="search" value=${query} maxLength="200"
      aria-label="Search Codex sessions" placeholder="Search messages, title, folder or UUID" onInput=${e => setQuery(e.target.value)} />`}
    ${error && html`<div role="alert" style="color:var(--bad)">${error}</div>`}
    ${busy && html`<div role="status">${id ? 'Loading session…' : 'Searching Codex history…'}</div>`}
    ${!id && !busy && !error && html`<small>${rows.length} sessions · Shared folders only</small>
      <div class="history-scroll">${rows.map(r => html`<button key=${r.id} class="history-row" onClick=${() => setId(r.id)}>
        <strong>${r.title}</strong>${r.snippet && html`<small>…${r.snippet}…</small>`}<small>${date(r.updated * 1000)} · ${r.cwd}${!r.available && ' · Folder missing'}</small>
      </button>`)}</div>`}
    ${item && html`<div><strong>${item.title}</strong><small>${item.id} · ${item.cwd}</small></div>
      <div class="history-bar">${['Messages', 'Activity', 'Handoff'].map(t => html`
        <button class="btn btn-sm" aria-pressed=${tab === t} onClick=${() => setTab(t)}>${t}</button>`)}</div>
      ${tab === 'Messages' && html`<div class="history-scroll">
        <small>Preview · last ${item.messages.length} of ${item.count} messages · up to 6,000 characters each</small>
        ${item.messages.map(m => html`<section><small>${m.role} · ${date(m.time)}</small><pre>${m.text}</pre></section>`)}
      </div>`}
      ${tab === 'Activity' && html`<div class="history-scroll"><small>Last 200 events · no tool inputs or outputs</small>
        ${item.log.map(([time, event]) => html`<section>${date(time)} · ${event}</section>`)}</div>`}
      ${tab === 'Handoff' && html`<small>Review the last six excerpts before copying to another chat. Nothing is sent automatically.</small>
        <textarea class="history-input" aria-label="Handoff text" rows="9" value=${draft} onInput=${e => setDraft(e.target.value)}></textarea>
        <button class="btn" onClick=${() => copyText(draft)}>Copy handoff</button>`}
      ${item.available ? html`<button class="btn btn-p" disabled=${busy} onClick=${resume}>Resume in Codex</button>`
        : html`<small>Original folder missing. Use Handoff to continue elsewhere.</small>`}
    `}
  <//>`;
}
