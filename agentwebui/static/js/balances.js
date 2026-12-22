import { html, useState, useEffect, local, api, cx } from './lib.js';
import { Icon } from './icons.js';

const labels = { openai: 'OpenAI', polza: 'Polza AI', deepseek: 'DeepSeek', Token_Plan: 'Qwen Token Plan' };
const errors = { login: 'Нужен вход', no_key: 'Нет ключа', denied: 'Нет доступа', unavailable: 'Нет данных' };
const clock = (t) => new Date(t * 1000).toLocaleTimeString('ru', { hour: '2-digit', minute: '2-digit' });

function AccountValue({ id, row, loading }) {
  if (id === 'Token_Plan') return html`<a href="https://modelstudio.console.alibabacloud.com/ap-southeast-1/subscription/token-plan/personal/usage-detail"
    target="_blank" rel="noopener noreferrer">Расход ↗</a>`;
  if (id === 'odirouter') return html`<a class="quota-value warn" href="https://odirouter.ai/" target="_blank" rel="noopener noreferrer"
    title="OdiRouter объявил о прекращении обслуживания 25 декабря 2026 года">Закрытие 25.12.26 ↗</a>`;
  if (!row || row.status) return html`<span class="balance-note">${loading && !row ? '…' : errors[row?.status] || 'Нет данных'}</span>`;
  if (row.windows) return row.windows.map(({ minutes, left, reset }) => {
    const label = minutes % 1440 === 0 ? minutes / 1440 + 'д' : minutes % 60 === 0 ? minutes / 60 + 'ч' : minutes + 'м';
    const title = reset ? 'Сброс ' + new Date(reset * 1000).toLocaleString('ru') : 'Остаток квоты';
    return html`<span class=${cx('quota-value', left === 0 ? 'bad' : left <= 20 && 'warn')} title=${title}>
      <span class="balance-note">${label}</span> ${left}%</span>`;
  });
  return row.amounts.map(({ value, currency }) => html`<span class=${cx('quota-value', (row.blocked || value <= 0) && 'bad')}
    title=${row.blocked ? 'Запросы недоступны' : 'Доступно к использованию'}>
    ${row.blocked && '⚠ '}${value.toLocaleString('ru', { style: 'currency', currency, maximumFractionDigits: Math.abs(value) < 1 ? 6 : 2 })}</span>`);
}

export function Balances({ provider }) {
  const [open, setOpen] = useState(() => local.get('balancesOpen', true));
  const [rows, setRows] = useState(null);
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const ids = provider.providers.map((p) => p.id).join(',');
  useEffect(() => {
    if (!open) return;
    let cancelled = false, running = false;
    async function read(force = false) {
      if (running || document.hidden) return;
      running = true;
      setBusy(true);
      try {
        const data = await api('/api/agents/codex/balances' + (force ? '?refresh=1' : ''));
        if (!cancelled) setRows(data);
      } catch {
        if (!cancelled) setRows({});
      } finally {
        running = false;
        if (!cancelled) setBusy(false);
      }
    }
    const tick = () => read();
    read(refresh > 0);
    const timer = setInterval(tick, 120000);
    document.addEventListener('visibilitychange', tick);
    return () => { cancelled = true; clearInterval(timer); document.removeEventListener('visibilitychange', tick); };
  }, [open, refresh, ids]);
  const checked = Math.max(0, ...Object.values(rows || {}).map((r) => r.checked));
  const list = [...provider.providers].sort((a, b) => Number(b.id === provider.current) - Number(a.id === provider.current));
  return html`<section class="balances" aria-label="Балансы и квоты">
    <div class="balance-head">
      <button aria-expanded=${open} onClick=${() => { setOpen(!open); local.set('balancesOpen', !open); }}>
        <${Icon} name=${open ? 'chevron-down' : 'chevron-right'} size=${13} />Балансы и квоты
      </button>
      ${open && html`<span class="balance-note">${busy ? '…' : checked ? clock(checked) : '—'}</span>
        <button class="ib" disabled=${busy} aria-label="Обновить балансы" title="Обновить балансы" onClick=${() => setRefresh(refresh + 1)}>
          <${Icon} name="refresh" size=${14} /></button>`}
    </div>
    ${open && list.map(({ id, name }) => html`<div key=${id} class="balance-row" aria-current=${id === provider.current ? 'true' : undefined}>
      <span class="balance-name" title=${name}>${labels[id] || name}</span>
      <span class="balance-values"><${AccountValue} id=${id} row=${rows?.[id]} loading=${!rows} /></span>
    </div>`)}
  </section>`;
}
