/* Meridian Core Runtime — Theme, Toasts, Fetch Helpers, Modals & Command Palette */
(function () {
  const THEME_KEY = 'meridian_theme';
  const chartCallbacks = [];

  function getTheme() {
    return document.documentElement.getAttribute('data-theme') || 'dark';
  }

  function getChartColors() {
    const cs = getComputedStyle(document.documentElement);
    const v = (name, fallback) => (cs.getPropertyValue(name) || '').trim() || fallback;
    return {
      text: v('--txt-sec', '#9ba3b5'),
      title: v('--txt', '#eaedf3'),
      mut: v('--mut', '#727b8f'),
      surface: v('--chart-border', '#1d222b'),
      grid: v('--chart-grid', 'rgba(255,255,255,0.045)'),
      tooltipBg: v('--bg-elevated', '#252b36'),
      tooltipBorder: v('--line-strong', '#394253'),
      tooltipBody: v('--txt-sec', '#c7cddb'),
      good: v('--good', '#52ad8c'),
      bad: v('--bad', '#d66e78'),
      warn: v('--warn', '#cfa054'),
      acc: v('--acc', '#7b6ea8'),
      info: v('--info', '#6d95bd'),
    };
  }

  function applyChartDefaults() {
    if (typeof Chart === 'undefined') return;
    const c = getChartColors();
    Chart.defaults.color = c.text;
    Chart.defaults.borderColor = c.grid;
    Chart.defaults.font.family = "'Plus Jakarta Sans', system-ui, sans-serif";
  }

  function setTheme(theme) {
    const next = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem(THEME_KEY, next); } catch (_) {}
    applyChartDefaults();
    chartCallbacks.forEach((fn) => { try { fn(next, getChartColors()); } catch (_) {} });
    window.dispatchEvent(new CustomEvent('meridian:themechange', { detail: { theme: next, colors: getChartColors() } }));
  }

  function toggleTheme() {
    setTheme(getTheme() === 'dark' ? 'light' : 'dark');
  }

  function onThemeChange(fn) {
    if (typeof fn === 'function') chartCallbacks.push(fn);
  }

  // Toast Manager
  function toast(message, opts = {}) {
    const region = document.getElementById('toast-region');
    if (!region || !message) return null;
    const type = opts.type || 'good';
    const duration = typeof opts.duration === 'number' ? opts.duration : 4200;

    const el = document.createElement('div');
    el.className = `toast toast-${type}`;
    el.setAttribute('role', 'status');

    const msgSpan = document.createElement('span');
    msgSpan.className = 'toast-msg';
    msgSpan.textContent = message;
    el.appendChild(msgSpan);

    const actions = document.createElement('div');
    actions.className = 'toast-actions';
    if (opts.actionLabel && typeof opts.onAction === 'function') {
      const actBtn = document.createElement('button');
      actBtn.type = 'button';
      actBtn.className = 'sec sm';
      actBtn.textContent = opts.actionLabel;
      actBtn.addEventListener('click', () => {
        dismiss();
        opts.onAction();
      });
      actions.appendChild(actBtn);
    }
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'toast-close';
    closeBtn.setAttribute('aria-label', 'Dismiss');
    closeBtn.textContent = '×';
    closeBtn.addEventListener('click', dismiss);
    actions.appendChild(closeBtn);
    el.appendChild(actions);

    region.appendChild(el);

    let timer = null;
    function dismiss() {
      if (timer) clearTimeout(timer);
      el.classList.add('is-leaving');
      setTimeout(() => el.remove(), 160);
    }
    if (duration > 0) timer = setTimeout(dismiss, duration);
    return { dismiss };
  }

  // CSRF-aware JSON fetch helper
  function getCsrf() {
    if (window.MERIDIAN_CTX && window.MERIDIAN_CTX.csrf) return window.MERIDIAN_CTX.csrf;
    const inp = document.querySelector('input[name="csrf_token"]');
    return inp ? inp.value : '';
  }

  async function postJSON(url, payload) {
    const csrf = getCsrf();
    const isFD = payload instanceof FormData;
    const headers = {
      'X-Requested-With': 'fetch',
      'Accept': 'application/json',
      'X-CSRF-Token': csrf,
    };
    let body;
    if (isFD) {
      if (!payload.has('csrf_token')) payload.append('csrf_token', csrf);
      body = payload;
    } else if (payload instanceof URLSearchParams) {
      if (!payload.has('csrf_token')) payload.append('csrf_token', csrf);
      body = payload;
    } else {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(payload || {});
    }
    const res = await fetch(url, { method: 'POST', headers, body });
    const ct = res.headers.get('content-type') || '';
    const data = ct.includes('application/json') ? await res.json() : { ok: res.ok, message: await res.text() };
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || data.message || `Request failed (${res.status})`);
    }
    return data;
  }

  function setLoading(btn, loading, labelWhileLoading) {
    if (!btn) return;
    if (loading) {
      if (!btn.dataset.origHtml) btn.dataset.origHtml = btn.innerHTML;
      btn.classList.add('is-loading');
      btn.disabled = true;
      btn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span><span>${labelWhileLoading || 'Saving…'}</span>`;
    } else {
      btn.classList.remove('is-loading');
      btn.disabled = false;
      if (btn.dataset.origHtml) {
        btn.innerHTML = btn.dataset.origHtml;
        delete btn.dataset.origHtml;
      }
    }
  }

  // Accessible Confirmation Dialog
  function confirmModal({ title = 'Confirm action', body = '', confirmLabel = 'Confirm', danger = false } = {}) {
    return new Promise((resolve) => {
      const dlg = document.getElementById('confirm-dialog');
      if (!dlg) return resolve(window.confirm(body || title));
      document.getElementById('confirm-dialog-title').textContent = title;
      document.getElementById('confirm-dialog-body').textContent = body;
      const okBtn = document.getElementById('confirm-dialog-ok');
      const cancelBtn = document.getElementById('confirm-dialog-cancel');
      okBtn.textContent = confirmLabel;
      okBtn.className = danger ? 'danger' : '';

      const cleanup = (val) => {
        okBtn.removeEventListener('click', onOk);
        cancelBtn.removeEventListener('click', onCancel);
        dlg.removeEventListener('cancel', onCancel);
        if (dlg.open) dlg.close();
        resolve(val);
      };
      const onOk = () => cleanup(true);
      const onCancel = () => cleanup(false);

      okBtn.addEventListener('click', onOk);
      cancelBtn.addEventListener('click', onCancel);
      dlg.addEventListener('cancel', onCancel);
      dlg.showModal();
    });
  }

  // Command Palette
  const baseCommands = [];
  let extraCommands = [];
  function registerCommands(items) {
    extraCommands = Array.isArray(items) ? items : [];
  }

  function initCmdK() {
    const dlg = document.getElementById('cmdk-dialog');
    const inp = document.getElementById('cmdk-input');
    const list = document.getElementById('cmdk-list');
    const trigger = document.getElementById('cmdk-trigger-btn');
    if (!dlg || !inp || !list) return;

    const ctx = window.MERIDIAN_CTX || {};
    if (ctx.loggedIn) {
      baseCommands.push(
        { label: ctx.hasPlaid ? 'Live Budget' : 'Overview Report', group: 'Navigate', href: ctx.hasPlaid ? '/r/plaid' : (ctx.hasAny ? '/r/all' : '/') },
        { label: '50/30/20 Budget Rule', group: 'Navigate', href: '/budget' },
        { label: 'Recurring Bills & Subscriptions', group: 'Navigate', href: '/recurring' },
        { label: 'Categories & Transfer Rules', group: 'Navigate', href: '/categories' },
        { label: 'Debts & Credit Cards', group: 'Navigate', href: '/debt' },
        { label: 'Accounts & Net Worth', group: 'Navigate', href: '/accounts' },
        { label: 'Import & Statements', group: 'Navigate', href: '/' },
        { label: 'Account & Security Settings', group: 'Navigate', href: '/account' },
        { label: '50/30/20 Public Calculator', group: 'Tools', href: '/tools/50-30-20-calculator' },
        { label: 'Toggle Dark / Light Theme', group: 'Preferences', action: () => toggleTheme() }
      );
    }

    let activeIdx = 0;
    let filtered = [];

    function render(q) {
      const needle = (q || '').trim().toLowerCase();
      const all = [...extraCommands, ...baseCommands];
      filtered = needle
        ? all.filter((it) => `${it.label} ${it.group || ''} ${it.keywords || ''}`.toLowerCase().includes(needle))
        : all;
      activeIdx = 0;
      list.innerHTML = '';
      if (!filtered.length) {
        list.innerHTML = '<div class="cmdk-empty">No matching pages or actions.</div>';
        return;
      }
      filtered.forEach((it, idx) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'cmdk-item' + (idx === activeIdx ? ' is-active' : '');
        btn.innerHTML = `<span class="cmdk-item-left"><span>${escapeHtml(it.label)}</span></span><span class="cmdk-item-group">${escapeHtml(it.group || '')}</span>`;
        btn.addEventListener('click', () => runItem(it));
        list.appendChild(btn);
      });
    }

    function runItem(it) {
      dlg.close();
      if (typeof it.action === 'function') it.action();
      else if (it.href) window.location.href = it.href;
    }

    function openCmdk() {
      inp.value = '';
      render('');
      dlg.showModal();
      inp.focus();
    }

    if (trigger) trigger.addEventListener('click', openCmdk);
    const mobileSearch = document.getElementById('mb-cmdk-btn');
    if (mobileSearch) mobileSearch.addEventListener('click', openCmdk);

    inp.addEventListener('input', () => render(inp.value));
    inp.addEventListener('keydown', (e) => {
      const items = list.querySelectorAll('.cmdk-item');
      if (!items.length) return;
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        activeIdx = (activeIdx + 1) % items.length;
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        activeIdx = (activeIdx - 1 + items.length) % items.length;
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (filtered[activeIdx]) runItem(filtered[activeIdx]);
        return;
      }
      items.forEach((el, i) => el.classList.toggle('is-active', i === activeIdx));
      if (items[activeIdx]) items[activeIdx].scrollIntoView({ block: 'nearest' });
    });

    dlg.addEventListener('click', (e) => {
      if (e.target === dlg) dlg.close();
    });

    document.addEventListener('keydown', (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (dlg.open) dlg.close();
        else openCmdk();
      }
    });
  }

  function escapeHtml(str) {
    return String(str || '').replace(/[&<>"']/g, (ch) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
    ));
  }

  // Password show/hide & strength meter
  function initPasswordFields() {
    document.querySelectorAll('input[type="password"][data-pw-toggle]').forEach((inp) => {
      if (inp.parentElement && inp.parentElement.classList.contains('pw-wrap')) return;
      const wrap = document.createElement('div');
      wrap.className = 'pw-wrap';
      inp.parentNode.insertBefore(wrap, inp);
      wrap.appendChild(inp);

      const eye = document.createElement('button');
      eye.type = 'button';
      eye.className = 'pw-eye';
      eye.setAttribute('aria-label', 'Show password');
      eye.innerHTML = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
      eye.addEventListener('click', () => {
        const show = inp.type === 'password';
        inp.type = show ? 'text' : 'password';
        eye.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
      });
      wrap.appendChild(eye);
    });

    document.querySelectorAll('input[data-pw-strength]').forEach((inp) => {
      const meter = document.createElement('div');
      meter.className = 'pw-meter';
      const fill = document.createElement('i');
      meter.appendChild(fill);
      const hint = document.createElement('div');
      hint.className = 'mut';
      hint.style.cssText = 'font-size:0.74rem;margin-top:0.25rem';
      const host = inp.closest('.pw-wrap') || inp;
      host.insertAdjacentElement('afterend', hint);
      host.insertAdjacentElement('afterend', meter);

      inp.addEventListener('input', () => {
        const v = inp.value || '';
        let score = 0;
        if (v.length >= 8) score += 1;
        if (v.length >= 12) score += 1;
        if (/[A-Z]/.test(v) && /[a-z]/.test(v)) score += 1;
        if (/[0-9]/.test(v) || /[^A-Za-z0-9]/.test(v)) score += 1;
        const pct = v.length ? Math.max(15, score * 25) : 0;
        const colors = ['var(--bad)', 'var(--bad)', 'var(--warn)', 'var(--info)', 'var(--good)'];
        const labels = ['', 'Too short', 'Fair — add numbers or symbols', 'Good password', 'Strong password'];
        fill.style.width = pct + '%';
        fill.style.backgroundColor = colors[score] || 'var(--bad)';
        hint.textContent = v.length ? (v.length < 8 ? 'At least 8 characters required' : labels[score]) : '';
      });
    });
  }

  function enhanceFlashes() {
    document.querySelectorAll('.flash[data-toast-enhance]').forEach((el) => {
      const msg = el.textContent.trim();
      if (msg) toast(msg, { type: 'good', duration: 4800 });
      el.remove();
    });
  }

  function pulseRow(tr) {
    if (!tr) return;
    tr.classList.remove('tx-row-flash');
    void tr.offsetWidth;
    tr.classList.add('tx-row-flash');
    setTimeout(() => tr.classList.remove('tx-row-flash'), 950);
  }

  document.addEventListener('DOMContentLoaded', () => {
    applyChartDefaults();
    document.querySelectorAll('[data-theme-toggle]').forEach((btn) => {
      btn.addEventListener('click', toggleTheme);
    });
    initCmdK();
    initPasswordFields();
    enhanceFlashes();
  });

  window.Meridian = {
    getTheme,
    setTheme,
    toggleTheme,
    getChartColors,
    onThemeChange,
    toast,
    postJSON,
    setLoading,
    confirmModal,
    registerCommands,
    escapeHtml,
    pulseRow,
  };
})();
