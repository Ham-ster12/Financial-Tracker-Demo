/* Meridian Report Interactive Ledger, Live Chart Updates, Bulk Actions & Transaction Drawer */
(function () {
  const cfgEl = document.getElementById('report-boot-data');
  if (!cfgEl) return;
  const BOOT = JSON.parse(cfgEl.textContent || '{}');

  const PAGE_SIZE = 25;
  let rows = BOOT.rows || [];
  let allCats = BOOT.allcats || [];
  let txKind = 'default';
  let txCat = null;
  let txChip = 'all';
  let txQuery = '';
  let txPage = 1;
  let sortCol = 'date';
  let sortDir = 'desc';
  let chartInstances = {};
  const pal = ['#8b7ec8', '#52ad8c', '#cfa054', '#6d95bd', '#d66e78', '#a389c4', '#729e96', '#b89f5d', '#737e96', '#9e7b99', '#6c8aa3', '#9a8474'];

  function getTooltipCfg() {
    const c = window.Meridian ? window.Meridian.getChartColors() : { tooltipBg: '#252b36', tooltipBorder: '#394253', title: '#eaedf3', tooltipBody: '#c7cddb' };
    return {
      backgroundColor: c.tooltipBg,
      borderColor: c.tooltipBorder,
      borderWidth: 1,
      titleColor: c.title,
      bodyColor: c.tooltipBody,
      padding: 10,
      cornerRadius: 8,
    };
  }

  // Expose legacy global helpers for inline handlers
  window.toggleBudgetDetails = function (forceOpen) {
    const panel = document.getElementById('budget-details-panel');
    const btn = document.getElementById('toggle-details-btn');
    if (!panel || !btn) return;
    const willOpen = typeof forceOpen === 'boolean' ? forceOpen : panel.style.display === 'none';
    panel.style.display = willOpen ? '' : 'none';
    btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    btn.textContent = willOpen ? 'Hide budgets & details ▴' : 'Budgets & details ▾';
  };

  window.switchChart = function (name) {
    ['category', 'budget', 'time'].forEach((k) => {
      document.getElementById('tab-' + k).classList.toggle('on', k === name);
      document.getElementById('chart-pane-' + k).style.display = k === name ? '' : 'none';
    });
    const helpers = {
      category: 'Click a slice to filter transactions and open budget details.',
      budget: 'Red bars are over budget. Click a bar to inspect and edit budgets.',
      time: 'Smooth spending trend across your selected date range with average line.',
    };
    document.getElementById('chart-helper').textContent = helpers[name] || '';
    if (chartInstances[name]) chartInstances[name].resize();
  };

  window.drillBudget = function () {
    window.switchChart('budget');
    window.toggleBudgetDetails(true);
    document.getElementById('unified-chart-card').scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  window.drillTransactions = function (kind) {
    txCat = null;
    txChip = 'all';
    txKind = kind;
    txPage = 1;
    document.getElementById('tx-type-select').value = kind;
    syncFilterPills();
    renderTxTable();
    document.getElementById('transactions-card').scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  window.setKindFilter = function (kind) {
    txKind = kind;
    txPage = 1;
    renderTxTable();
  };

  window.setQuickChip = function (chip) {
    txChip = chip;
    if (chip === 'uncat') { txKind = 'all'; document.getElementById('tx-type-select').value = 'all'; }
    else if (chip === 'all') { txKind = 'default'; document.getElementById('tx-type-select').value = 'default'; }
    txPage = 1;
    syncFilterPills();
    renderTxTable();
  };

  function syncFilterPills() {
    document.querySelectorAll('#tx-quick-pills .filter-pill').forEach((btn) => {
      btn.classList.toggle('on', btn.dataset.chip === txChip);
    });
  }

  window.onTxSearch = function () {
    txQuery = (document.getElementById('tx-search').value || '').trim().toLowerCase();
    txPage = 1;
    renderTxTable();
  };

  window.clearTxFilters = function () {
    txKind = 'default';
    txCat = null;
    txChip = 'all';
    txQuery = '';
    txPage = 1;
    document.getElementById('tx-search').value = '';
    document.getElementById('tx-type-select').value = 'default';
    syncFilterPills();
    renderTxTable();
  };

  window.changePage = function (delta) {
    txPage += delta;
    renderTxTable();
  };

  window.sortTransactions = function (col) {
    if (sortCol === col) sortDir = sortDir === 'desc' ? 'asc' : 'desc';
    else {
      sortCol = col;
      sortDir = col === 'desc' ? 'asc' : 'desc';
    }
    const tbody = document.getElementById('tx-tbody');
    const trs = Array.from(tbody.querySelectorAll('tr'));
    trs.sort((a, b) => {
      let va, vb;
      if (col === 'amount') {
        va = parseFloat(a.dataset.amount || '0');
        vb = parseFloat(b.dataset.amount || '0');
      } else if (col === 'desc') {
        va = (a.dataset.desc || '').toLowerCase();
        vb = (b.dataset.desc || '').toLowerCase();
      } else {
        va = a.dataset.date || '';
        vb = b.dataset.date || '';
      }
      if (va < vb) return sortDir === 'asc' ? -1 : 1;
      if (va > vb) return sortDir === 'asc' ? 1 : -1;
      return 0;
    });
    trs.forEach((tr) => tbody.appendChild(tr));
    document.querySelectorAll('th.sortable .sort-ind').forEach((el) => { el.textContent = '⇅'; });
    const activeTh = document.querySelector(`th.sortable[data-sort="${col}"] .sort-ind`);
    if (activeTh) activeTh.textContent = sortDir === 'asc' ? '▲' : '▼';
    txPage = 1;
    renderTxTable();
  };

  function getMatchedRows() {
    const allRows = Array.from(document.querySelectorAll('#tx-tbody tr'));
    return allRows.filter((tr) => {
      const kind = tr.dataset.kind;
      if (txKind === 'default' && kind === 'transfer') return false;
      if (txKind !== 'default' && txKind !== 'all' && kind !== txKind) return false;
      if (txCat) {
        const splits = (tr.dataset.splits || '').split(',').filter(Boolean);
        if (tr.dataset.cat !== txCat && !splits.includes(txCat)) return false;
      }
      if (txChip === 'uncat' && tr.dataset.cat && tr.dataset.cat !== 'Uncategorized') return false;
      if (txChip === 'split' && !tr.dataset.splits) return false;
      if (txChip === 'pending' && tr.dataset.pending !== '1') return false;
      if (txQuery && !(tr.dataset.search || '').includes(txQuery)) return false;
      return true;
    });
  }

  function renderTxTable() {
    const allRows = Array.from(document.querySelectorAll('#tx-tbody tr'));
    const matched = getMatchedRows();
    const totalPages = Math.max(1, Math.ceil(matched.length / PAGE_SIZE));
    if (txPage > totalPages) txPage = totalPages;
    if (txPage < 1) txPage = 1;
    const startIdx = (txPage - 1) * PAGE_SIZE;
    const visibleSet = new Set(matched.slice(startIdx, startIdx + PAGE_SIZE));
    allRows.forEach((tr) => { tr.style.display = visibleSet.has(tr) ? '' : 'none'; });

    const labels = { default: 'Spending & Income', spend: 'Spending', income: 'Income', transfer: 'Transfers', all: 'All' };
    const parts = [labels[txKind] || 'All'];
    if (txCat) parts.push(txCat);
    if (txChip === 'uncat') parts.push('Uncategorized');
    if (txChip === 'split') parts.push('Split');
    if (txChip === 'pending') parts.push('Pending');
    if (txQuery) parts.push(`"${txQuery}"`);
    document.getElementById('tx-summary').textContent = `${parts.join(' · ')} (${matched.length})`;
    document.getElementById('tx-clear-btn').style.display = (txKind !== 'default' || txCat || txQuery || txChip !== 'all') ? '' : 'none';

    document.getElementById('tx-page-info').textContent = matched.length
      ? `Page ${txPage} of ${totalPages} · ${startIdx + 1}–${Math.min(startIdx + PAGE_SIZE, matched.length)} of ${matched.length}`
      : 'No matching transactions';
    document.getElementById('tx-prev').disabled = txPage <= 1;
    document.getElementById('tx-next').disabled = txPage >= totalPages;

    updateBulkBar();
  }
  window.renderTxTable = renderTxTable;

  // Bulk Selection Bar
  function updateBulkBar() {
    const checked = Array.from(document.querySelectorAll('.tx-select-cb:checked'));
    const bar = document.getElementById('bulk-action-bar');
    const countEl = document.getElementById('bulk-count-label');
    if (!bar || !countEl) return;
    bar.style.display = checked.length ? 'flex' : 'none';
    countEl.textContent = `${checked.length} selected`;
  }

  window.toggleSelectAllVisible = function (master) {
    const matched = getMatchedRows();
    const startIdx = (txPage - 1) * PAGE_SIZE;
    const pageRows = matched.slice(startIdx, startIdx + PAGE_SIZE);
    pageRows.forEach((tr) => {
      const cb = tr.querySelector('.tx-select-cb');
      if (cb) cb.checked = master.checked;
    });
    updateBulkBar();
  };

  window.clearBulkSelection = function () {
    document.querySelectorAll('.tx-select-cb, #tx-select-all').forEach((cb) => { cb.checked = false; });
    updateBulkBar();
  };

  // Live Snapshot Application (Updates KPIs, Charts & Budget Panel with Zero Reload)
  function applyReportSnapshot(snap) {
    if (!snap) return;
    rows = snap.rows || rows;
    allCats = snap.allcats || allCats;

    // 1. Update KPI Stat Cards
    const spentEl = document.querySelector('#stat-spent b');
    if (spentEl) spentEl.textContent = `$${Number(snap.total_spent || 0).toFixed(2)}`;
    const spentSub = document.querySelector('#stat-spent .stat-sub');
    if (spentSub && snap.prev_total) {
      const d = snap.total_spent - snap.prev_total;
      spentSub.className = 'stat-sub ' + (d > 0 ? 'neg' : 'pos');
      spentSub.textContent = `${d > 0 ? '▲' : '▼'} $${Math.abs(d).toFixed(0)} vs previous ${(snap.period_label || '').toLowerCase()}`;
    }

    const budEl = document.querySelector('#stat-budget b');
    const budSub = document.querySelector('#stat-budget .stat-sub');
    if (budEl) budEl.textContent = snap.total_budget ? `$${Number(snap.total_budget).toFixed(2)}` : '—';
    if (budSub) {
      if (snap.total_budget) {
        const r = snap.total_budget - snap.total_spent;
        budSub.className = 'stat-sub ' + (r >= 0 ? 'pos' : 'neg');
        budSub.textContent = `$${Math.abs(r).toFixed(0)} ${r >= 0 ? 'left' : 'over'}`;
      } else {
        budSub.className = 'stat-sub';
        budSub.textContent = 'click to set budgets';
      }
    }

    const incEl = document.querySelector('#stat-income b');
    if (incEl) incEl.textContent = `$${Number(snap.income || 0).toFixed(2)}`;
    const trEl = document.querySelector('#stat-transfers b');
    const trSub = document.querySelector('#stat-transfers .stat-sub');
    if (trEl) trEl.textContent = `$${Number(snap.moved || 0).toFixed(2)}`;
    if (trSub) trSub.textContent = `${snap.moved_n || 0} internal moves (not counted)`;

    // 2. Update Charts
    const sp = rows.filter((r) => r.spent > 0);
    if (chartInstances.category) {
      chartInstances.category.data.labels = sp.map((r) => r.cat);
      chartInstances.category.data.datasets[0].data = sp.map((r) => r.spent);
      chartInstances.category.update();
    }
    if (chartInstances.budget) {
      chartInstances.budget.data.labels = rows.map((r) => r.cat);
      chartInstances.budget.data.datasets[0].data = rows.map((r) => r.spent);
      chartInstances.budget.data.datasets[0].backgroundColor = rows.map((r) => (r.budget && r.spent > r.budget ? '#d66e78' : '#7b6ea8'));
      chartInstances.budget.data.datasets[1].data = rows.map((r) => r.budget);
      chartInstances.budget.data.datasets[2].data = rows.map((r) => r.prev);
      chartInstances.budget.update();
    }
    if (chartInstances.time && Array.isArray(snap.trend_labels)) {
      const vals = snap.trend_vals || [];
      const avg = vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : 0;
      chartInstances.time.data.labels = snap.trend_labels;
      chartInstances.time.data.datasets[0].data = vals;
      chartInstances.time.data.datasets[1].label = `Average ($${avg.toFixed(0)})`;
      chartInstances.time.data.datasets[1].data = snap.trend_labels.map(() => Number(avg.toFixed(2)));
      chartInstances.time.update();
    }

    // 3. Update Budget Comparison Table rows
    rows.forEach((r) => {
      const bRow = document.querySelector(`tr[data-budget-cat="${CSS.escape(r.cat)}"]`);
      if (!bRow) return;
      const spentCell = bRow.querySelector('[data-col="spent"]');
      const budCell = bRow.querySelector('[data-col="budget"]');
      const progWrap = bRow.querySelector('[data-col="progress"]');
      if (spentCell) spentCell.textContent = `$${Number(r.spent).toFixed(2)}`;
      if (budCell) budCell.textContent = r.budget ? `$${Math.round(r.budget)}` : '—';
      if (progWrap) {
        if (r.budget > 0) {
          const p = (r.spent / r.budget) * 100;
          progWrap.innerHTML = `<div class="prog-wrap"><div class="prog"><i class="${p > 100 ? 'over' : ''}" style="width:${Math.min(p, 100)}%"></i></div><span class="tabular mut" style="font-size:0.8rem">${Math.round(p)}%</span></div>`;
        } else {
          progWrap.innerHTML = '';
        }
      }
    });
  }

  // Zero-Reload Single Transaction Recategorize
  async function recategorizeRow(tr, targetSid, idx, category, learn, prevCat) {
    const url = `/r/${encodeURIComponent(targetSid)}/recategorize`;
    const body = {
      i: idx,
      category,
      learn,
      view_sid: BOOT.sid,
      period: BOOT.period,
      start: BOOT.start,
      end: BOOT.end,
    };
    const data = await window.Meridian.postJSON(url, body);
    tr.dataset.cat = category;
    tr.dataset.kind = data.kind || tr.dataset.kind;
    tr.dataset.splits = '';
    const descBase = (tr.dataset.desc || '') + ' ' + category + ' ' + (tr.dataset.account || '');
    tr.dataset.search = descBase.toLowerCase();
    const sel = tr.querySelector('select[name="category"]');
    if (sel) sel.value = category;
    window.Meridian.pulseRow(tr);
    applyReportSnapshot(data.snapshot);
    renderTxTable();

    if (prevCat && prevCat !== category) {
      window.Meridian.toast(data.message || `Updated to ${category}`, {
        type: 'good',
        actionLabel: 'Undo',
        onAction: () => recategorizeRow(tr, targetSid, idx, prevCat, false, null).catch(() => {}),
      });
    } else {
      window.Meridian.toast(data.message || `Updated to ${category}`);
    }
  }

  // Wire up row selects & checkboxes
  document.getElementById('tx-tbody')?.addEventListener('change', (e) => {
    if (e.target.classList.contains('tx-select-cb')) {
      updateBulkBar();
      return;
    }
    if (e.target.matches('select[name="category"]')) {
      const form = e.target.closest('form');
      const tr = e.target.closest('tr');
      if (!form || !tr) return;
      const targetSid = tr.dataset.sid;
      const idx = parseInt(tr.dataset.idx, 10);
      const prevCat = tr.dataset.cat || '';
      const nextCat = e.target.value;
      const learnCb = form.querySelector('input[name="learn"]');
      const learn = learnCb ? learnCb.checked : false;
      recategorizeRow(tr, targetSid, idx, nextCat, learn, prevCat).catch((err) => {
        if (prevCat) e.target.value = prevCat;
        window.Meridian.toast(err.message || 'Could not update category', { type: 'bad' });
      });
    }
  });

  // Bulk Apply Handler
  document.getElementById('bulk-apply-btn')?.addEventListener('click', async () => {
    const btn = document.getElementById('bulk-apply-btn');
    const cat = document.getElementById('bulk-category-select')?.value;
    const learn = Boolean(document.getElementById('bulk-learn-cb')?.checked);
    const checked = Array.from(document.querySelectorAll('.tx-select-cb:checked'));
    if (!cat || !checked.length) {
      window.Meridian.toast('Pick a category first.', { type: 'warn' });
      return;
    }
    const items = checked.map((cb) => {
      const tr = cb.closest('tr');
      return { sid: tr.dataset.sid, i: parseInt(tr.dataset.idx, 10) };
    });
    window.Meridian.setLoading(btn, true, 'Applying…');
    try {
      const data = await window.Meridian.postJSON(`/r/${encodeURIComponent(BOOT.sid)}/bulk-recategorize`, {
        items,
        category: cat,
        learn,
        view_sid: BOOT.sid,
        period: BOOT.period,
        start: BOOT.start,
        end: BOOT.end,
      });
      checked.forEach((cb) => {
        const tr = cb.closest('tr');
        cb.checked = false;
        tr.dataset.cat = cat;
        tr.dataset.splits = '';
        const sel = tr.querySelector('select[name="category"]');
        if (sel) sel.value = cat;
        window.Meridian.pulseRow(tr);
      });
      document.getElementById('tx-select-all').checked = false;
      applyReportSnapshot(data.snapshot);
      renderTxTable();
      window.Meridian.toast(data.message || `Updated ${items.length} transactions.`);
    } catch (err) {
      window.Meridian.toast(err.message || 'Bulk update failed', { type: 'bad' });
    } finally {
      window.Meridian.setLoading(btn, false);
    }
  });

  // Transaction Slide-Over Drawer
  let activeDrawerRow = null;
  window.openTxDrawer = function (btn) {
    const tr = btn.closest('tr');
    if (!tr) return;
    activeDrawerRow = tr;
    document.getElementById('drawer-tx-desc').textContent = tr.dataset.desc || '';
    document.getElementById('drawer-tx-date').textContent = tr.dataset.date || '';
    document.getElementById('drawer-tx-acct').textContent = tr.dataset.account || 'Uploaded statement';
    const amt = parseFloat(tr.dataset.amount || '0');
    const amtEl = document.getElementById('drawer-tx-amt');
    amtEl.textContent = (amt < 0 ? '-$' : '+$') + Math.abs(amt).toFixed(2);
    amtEl.className = 'debt-balance ' + (amt < 0 ? 'neg' : 'pos');

    const sel = document.getElementById('drawer-tx-cat');
    if (sel) sel.value = tr.dataset.cat || allCats[0] || '';
    const learnCb = document.getElementById('drawer-tx-learn');
    if (learnCb) learnCb.checked = true;

    const splitBtn = document.getElementById('drawer-open-split-btn');
    if (splitBtn) {
      splitBtn.style.display = tr.dataset.sid && tr.dataset.sid !== 'all' ? '' : 'none';
    }

    const drawer = document.getElementById('tx-drawer');
    document.getElementById('tx-drawer-backdrop').classList.add('open');
    if (drawer) {
      drawer.removeAttribute('inert');
      drawer.setAttribute('aria-hidden', 'false');
      drawer.classList.add('open');
    }
  };

  window.closeTxDrawer = function () {
    document.getElementById('tx-drawer-backdrop')?.classList.remove('open');
    const drawer = document.getElementById('tx-drawer');
    if (drawer) {
      drawer.classList.remove('open');
      drawer.setAttribute('aria-hidden', 'true');
      drawer.setAttribute('inert', '');
    }
    activeDrawerRow = null;
  };

  document.getElementById('drawer-save-btn')?.addEventListener('click', async () => {
    if (!activeDrawerRow) return;
    const btn = document.getElementById('drawer-save-btn');
    const cat = document.getElementById('drawer-tx-cat').value;
    const learn = document.getElementById('drawer-tx-learn').checked;
    const prevCat = activeDrawerRow.dataset.cat || '';
    const tr = activeDrawerRow;
    window.Meridian.setLoading(btn, true, 'Saving…');
    try {
      await recategorizeRow(tr, tr.dataset.sid, parseInt(tr.dataset.idx, 10), cat, learn, prevCat);
      window.closeTxDrawer();
    } catch (err) {
      window.Meridian.toast(err.message || 'Save failed', { type: 'bad' });
    } finally {
      window.Meridian.setLoading(btn, false);
    }
  });

  document.getElementById('drawer-open-split-btn')?.addEventListener('click', () => {
    if (!activeDrawerRow) return;
    const tr = activeDrawerRow;
    const existing = tr.dataset.splitsJson ? JSON.parse(tr.dataset.splitsJson) : null;
    const amt = Math.abs(parseFloat(tr.dataset.amount || '0'));
    window.closeTxDrawer();
    window.openSplitModal(tr.dataset.sid, parseInt(tr.dataset.idx, 10), tr.dataset.desc, amt, existing, tr.dataset.cat);
  });

  // In-place AJAX for Split Form, Budgets Form, and Neutral Form
  document.getElementById('budgets-panel-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const btn = document.getElementById('save-budgets-btn');
    const fd = new FormData(form);
    fd.append('view_sid', BOOT.sid);
    fd.append('period', BOOT.period);
    fd.append('start', BOOT.start);
    fd.append('end', BOOT.end);
    window.Meridian.setLoading(btn, true, 'Saving…');
    try {
      const data = await window.Meridian.postJSON(form.action, fd);
      applyReportSnapshot(data.snapshot);
      window.Meridian.toast(data.message || 'Budgets saved.');
    } catch (err) {
      window.Meridian.toast(err.message || 'Could not save budgets', { type: 'bad' });
    } finally {
      window.Meridian.setLoading(btn, false);
    }
  });

  document.getElementById('neutral-panel-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const btn = document.getElementById('save-neutral-btn');
    const fd = new FormData(form);
    fd.append('view_sid', BOOT.sid);
    fd.append('period', BOOT.period);
    fd.append('start', BOOT.start);
    fd.append('end', BOOT.end);
    window.Meridian.setLoading(btn, true, 'Saving…');
    try {
      const data = await window.Meridian.postJSON(form.action, fd);
      applyReportSnapshot(data.snapshot);
      window.Meridian.toast(data.message || 'Excluded categories updated.');
    } catch (err) {
      window.Meridian.toast(err.message || 'Could not update excluded categories', { type: 'bad' });
    } finally {
      window.Meridian.setLoading(btn, false);
    }
  });

  // Charts Initialization
  function initCharts() {
    if (typeof Chart === 'undefined') return;
    const c = window.Meridian ? window.Meridian.getChartColors() : { surface: '#1d222b', grid: 'rgba(255,255,255,0.04)', text: '#9ba3b5' };
    const tt = getTooltipCfg();
    const sp = rows.filter((r) => r.spent > 0);

    chartInstances.category = new Chart('pie', {
      type: 'doughnut',
      data: {
        labels: sp.map((r) => r.cat),
        datasets: [{ data: sp.map((r) => r.spent), backgroundColor: pal, borderColor: c.surface, borderWidth: 2, hoverOffset: 6 }]
      },
      options: {
        maintainAspectRatio: false,
        cutout: '64%',
        plugins: {
          legend: { position: 'right', labels: { boxWidth: 12, padding: 12, color: c.text } },
          tooltip: { ...tt, callbacks: { label: (ctx) => ` ${ctx.label}: $${ctx.parsed.toFixed(2)}` } }
        },
        onClick: (e, els) => {
          if (!els.length) return;
          const spNow = rows.filter((r) => r.spent > 0);
          const clicked = spNow[els[0].index]?.cat;
          if (!clicked) return;
          txCat = txCat === clicked ? null : clicked;
          txKind = txCat ? 'spend' : 'default';
          txPage = 1;
          document.getElementById('tx-type-select').value = txKind;
          renderTxTable();
          window.toggleBudgetDetails(true);
        }
      }
    });

    chartInstances.budget = new Chart('bars', {
      type: 'bar',
      data: {
        labels: rows.map((r) => r.cat),
        datasets: [
          { label: 'Spent', data: rows.map((r) => r.spent), backgroundColor: rows.map((r) => (r.budget && r.spent > r.budget ? '#d66e78' : '#7b6ea8')), borderRadius: 5 },
          { label: 'Budget', data: rows.map((r) => r.budget), backgroundColor: 'rgba(82, 173, 140, 0.55)', borderRadius: 5 },
          { label: 'Previous', data: rows.map((r) => r.prev), backgroundColor: 'rgba(114, 123, 143, 0.45)', borderRadius: 5 }
        ]
      },
      options: {
        maintainAspectRatio: false,
        scales: {
          y: { beginAtZero: true, grid: { color: c.grid }, ticks: { color: c.text } },
          x: { grid: { display: false }, ticks: { color: c.text } }
        },
        plugins: {
          legend: { labels: { boxWidth: 12, color: c.text } },
          tooltip: { ...tt, callbacks: { label: (ctx) => ` ${ctx.dataset.label}: $${ctx.parsed.y.toFixed(2)}` } }
        },
        onClick: (e, els) => {
          window.toggleBudgetDetails(true);
          if (els.length && rows[els[0].index]) {
            txCat = rows[els[0].index].cat;
            txKind = 'spend';
            txPage = 1;
            document.getElementById('tx-type-select').value = 'spend';
            renderTxTable();
          }
        }
      }
    });

    const trendEl = document.getElementById('trend');
    if (trendEl && Array.isArray(BOOT.trendLabels) && BOOT.trendLabels.length) {
      const labels = BOOT.trendLabels;
      const vals = BOOT.trendVals || [];
      const avg = vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : 0;
      const ctx = trendEl.getContext('2d');
      const grad = ctx.createLinearGradient(0, 0, 0, 260);
      grad.addColorStop(0, 'rgba(139, 126, 200, 0.38)');
      grad.addColorStop(1, 'rgba(139, 126, 200, 0.02)');
      chartInstances.time = new Chart(ctx, {
        type: 'line',
        data: {
          labels,
          datasets: [
            {
              label: 'Spent',
              data: vals,
              borderColor: '#9b8ecb',
              backgroundColor: grad,
              borderWidth: 2.5,
              tension: 0.35,
              fill: true,
              pointRadius: 4,
              pointHoverRadius: 6,
              pointBackgroundColor: '#9b8ecb',
              pointBorderColor: c.surface,
              pointBorderWidth: 1.5,
            },
            {
              label: `Average ($${avg.toFixed(0)})`,
              data: labels.map(() => Number(avg.toFixed(2))),
              borderColor: 'rgba(139, 147, 167, 0.55)',
              borderDash: [5, 5],
              borderWidth: 1.5,
              pointRadius: 0,
              fill: false,
            }
          ]
        },
        options: {
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          scales: {
            y: { beginAtZero: true, grid: { color: c.grid }, ticks: { color: c.text } },
            x: { grid: { display: false }, ticks: { color: c.text } }
          },
          plugins: {
            legend: { labels: { boxWidth: 12, color: c.text } },
            tooltip: { ...tt, callbacks: { label: (ctx) => ` ${ctx.dataset.label}: $${ctx.parsed.y.toFixed(2)}` } }
          }
        }
      });
    }

    if (window.Meridian) {
      window.Meridian.onThemeChange((_, nc) => {
        const ntt = getTooltipCfg();
        if (chartInstances.category) {
          chartInstances.category.data.datasets[0].borderColor = nc.surface;
          chartInstances.category.options.plugins.legend.labels.color = nc.text;
          Object.assign(chartInstances.category.options.plugins.tooltip, ntt);
          chartInstances.category.update();
        }
        ['budget', 'time'].forEach((k) => {
          const ch = chartInstances[k];
          if (!ch) return;
          ch.options.scales.y.grid.color = nc.grid;
          ch.options.scales.y.ticks.color = nc.text;
          ch.options.scales.x.ticks.color = nc.text;
          ch.options.plugins.legend.labels.color = nc.text;
          Object.assign(ch.options.plugins.tooltip, ntt);
          if (k === 'time') ch.data.datasets[0].pointBorderColor = nc.surface;
          ch.update();
        });
      });
    }
  }

  // Split Modal AJAX support
  const splitForm = document.getElementById('split-form');
  if (splitForm) {
    splitForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = document.getElementById('split-save-btn');
      const fd = new FormData(splitForm);
      fd.append('view_sid', BOOT.sid);
      fd.append('period', BOOT.period);
      fd.append('start', BOOT.start);
      fd.append('end', BOOT.end);
      window.Meridian.setLoading(btn, true, 'Splitting…');
      try {
        const data = await window.Meridian.postJSON(splitForm.action, fd);
        document.getElementById('split-modal').close();
        window.Meridian.toast(data.message || 'Transaction split saved.');
        applyReportSnapshot(data.snapshot);
        setTimeout(() => window.location.reload(), 450);
      } catch (err) {
        window.Meridian.toast(err.message || 'Could not split transaction', { type: 'bad' });
      } finally {
        window.Meridian.setLoading(btn, false);
      }
    });
  }

  initCharts();
  renderTxTable();
})();
