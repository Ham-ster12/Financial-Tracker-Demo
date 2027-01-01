/* Meridian 50/30/20 Budget Studio — Sub-tabs, Zero-Reload Drag/Drop, Live Charts & Goal Cards */
(function () {
  const bootEl = document.getElementById('budget-boot-data');
  if (!bootEl) return;
  const BOOT = JSON.parse(bootEl.textContent || '{}');

  let rulePie = null;
  let ruleBars = null;

  function fmt2(v) { return '$' + Number(v || 0).toFixed(2); }
  function fmt0(v) { return '$' + Math.round(Number(v || 0)); }

  // Segmented Sub-Tabs
  window.switchBudgetTab = function (tab) {
    const valid = ['overview', 'plan', 'sort'];
    const t = valid.includes(tab) ? tab : 'overview';
    valid.forEach((k) => {
      document.getElementById('seg-btn-' + k)?.classList.toggle('on', k === t);
      const panel = document.getElementById('seg-panel-' + k);
      if (panel) panel.style.display = k === t ? '' : 'none';
    });
    if (t === 'overview') {
      if (rulePie) rulePie.resize();
      if (ruleBars) ruleBars.resize();
    }
    try { history.replaceState(null, '', '#' + t); } catch (_) {}
  };

  const hashTab = (location.hash || '').replace('#', '');
  if (['overview', 'plan', 'sort'].includes(hashTab)) {
    window.switchBudgetTab(hashTab);
  }

  // Apply JSON Snapshot to KPIs, Split Track, Table & Charts
  function applyBudgetSnapshot(s) {
    if (!s) return;
    const effEl = document.getElementById('effective-income-display');
    if (effEl) effEl.textContent = fmt2(s.effective_income);

    const updateBucketCard = (key, actual, target, pct, capWord) => {
      const card = document.getElementById('card-' + key);
      if (!card) return;
      const bEl = card.querySelector('b');
      if (bEl) bEl.textContent = fmt2(actual);
      const tEl = document.getElementById('target-' + key);
      if (tEl) tEl.textContent = fmt2(target);
      const badge = card.querySelector('.badge');
      if (badge) badge.textContent = s.effective_income > 0 ? `${Number(pct).toFixed(1)}%` : `${key === 'needs' ? 50 : (key === 'wants' ? 30 : 20)}% target`;
      const prog = card.querySelector('.prog i');
      if (prog) {
        const ratio = target > 0 ? (actual / target) * 100 : 0;
        prog.style.width = Math.min(ratio, 100) + '%';
        if (key === 'savings') prog.className = ratio >= 100 ? 'savings' : 'warn';
        else prog.className = ratio > 100 ? 'over' : key;
      }
      const sub = card.querySelector('.stat-sub');
      if (sub && target > 0) {
        const diff = Math.abs(target - actual);
        if (key === 'savings') {
          const ok = actual >= target;
          sub.className = 'stat-sub tabular ' + (ok ? 'pos' : 'warn-txt');
          sub.textContent = `${fmt0(diff)} ${ok ? 'above 20% goal' : 'short of 20% goal'}`;
        } else {
          const ok = target >= actual;
          sub.className = 'stat-sub tabular ' + (ok ? 'pos' : 'neg');
          sub.textContent = `${fmt0(diff)} ${ok ? 'under' : 'over'} ${capWord} cap`;
        }
      }
    };

    updateBucketCard('needs', s.needs_actual, s.needs_target, s.needs_pct, '50%');
    updateBucketCard('wants', s.wants_actual, s.wants_target, s.wants_pct, '30%');
    updateBucketCard('savings', s.savings_actual, s.savings_target, s.savings_pct, '20%');

    // Update actual split track
    const actualTrack = document.getElementById('actual-split-track');
    if (actualTrack) {
      let html = '';
      if (s.bar_needs > 0) html += `<div class="split-seg seg-needs" style="width:${s.bar_needs}%" title="Needs: ${fmt2(s.needs_actual)}"></div>`;
      if (s.bar_wants > 0) html += `<div class="split-seg seg-wants" style="width:${s.bar_wants}%" title="Wants: ${fmt2(s.wants_actual)}"></div>`;
      if (s.bar_savings > 0) html += `<div class="split-seg seg-savings" style="width:${s.bar_savings}%" title="Savings: ${fmt2(s.savings_actual)}"></div>`;
      if (s.bar_unalloc > 0) html += `<div class="split-seg seg-unalloc" style="width:${s.bar_unalloc}%" title="Unallocated: ${fmt2(s.unallocated)}"></div>`;
      actualTrack.innerHTML = html;
    }
    const splitSummary = document.getElementById('actual-split-summary');
    if (splitSummary && s.effective_income > 0) {
      splitSummary.textContent = `${s.needs_pct.toFixed(1)}% Needs · ${s.wants_pct.toFixed(1)}% Wants · ${s.savings_pct.toFixed(1)}% Savings` +
        (s.unallocated > 0 ? ` · ${s.unalloc_pct.toFixed(1)}% Unallocated` : '');
    }

    // Update bucket table selects if present
    (s.cat_rows || []).forEach((r) => {
      const sel = document.querySelector(`select[name="bucket_${CSS.escape(r.cat)}"]`);
      if (sel) sel.value = r.bucket;
    });

    // Update Charts
    if (rulePie) {
      const pieData = [
        { label: 'Needs (50%)', val: s.needs_actual, color: '#52ad8c' },
        { label: 'Wants (30%)', val: s.wants_actual, color: '#7b6ea8' },
        { label: 'Savings (20%)', val: s.savings_actual, color: '#6d95bd' },
        { label: 'Unallocated', val: s.unallocated, color: '#363e4d' },
      ].filter((d) => d.val > 0);
      if (!pieData.length) {
        pieData.push(
          { label: 'Needs Target (50%)', val: 50, color: '#52ad8c' },
          { label: 'Wants Target (30%)', val: 30, color: '#7b6ea8' },
          { label: 'Savings Target (20%)', val: 20, color: '#6d95bd' },
        );
      }
      rulePie.data.labels = pieData.map((d) => d.label);
      rulePie.data.datasets[0].data = pieData.map((d) => d.val);
      rulePie.data.datasets[0].backgroundColor = pieData.map((d) => d.color);
      rulePie.update();
    }
    if (ruleBars) {
      ruleBars.data.datasets[0].data = [s.needs_target, s.wants_target, s.savings_target];
      ruleBars.data.datasets[1].data = [s.needs_actual, s.wants_actual, s.savings_actual];
      ruleBars.update();
    }
  }

  // Live Income Preview + Zero-Reload Submit
  const incInput = document.getElementById('monthly-income-input');
  const effDisplay = document.getElementById('effective-income-display');
  const tNeeds = document.getElementById('target-needs');
  const tWants = document.getElementById('target-wants');
  const tSavings = document.getElementById('target-savings');
  if (incInput && effDisplay && tNeeds && tWants && tSavings) {
    const mult = parseFloat(incInput.dataset.mult || '1') || 1;
    const detected = parseFloat(incInput.dataset.detected || '0') || 0;
    incInput.addEventListener('input', () => {
      const val = parseFloat(incInput.value);
      const eff = (!isNaN(val) && val > 0) ? (val * mult) : detected;
      effDisplay.textContent = fmt2(eff);
      tNeeds.textContent = fmt2(eff * 0.50);
      tWants.textContent = fmt2(eff * 0.30);
      tSavings.textContent = fmt2(eff * 0.20);
    });
  }

  document.getElementById('rule-income-form')?.addEventListener('submit', async (e) => {
    const submitter = e.submitter;
    if (submitter && submitter.name === 'use_detected') return; // let reset reload badge cleanly
    e.preventDefault();
    const form = e.currentTarget;
    const btn = document.getElementById('save-income-btn');
    window.Meridian.setLoading(btn, true, 'Saving…');
    try {
      const data = await window.Meridian.postJSON(form.action, new FormData(form));
      applyBudgetSnapshot(data.snapshot);
      window.Meridian.toast(data.message || 'Income settings saved.');
    } catch (err) {
      window.Meridian.toast(err.message || 'Could not save income', { type: 'bad' });
    } finally {
      window.Meridian.setLoading(btn, false);
    }
  });

  // Zero-Reload Bucket Drag & Drop + Chip Buttons
  function buildChipButtons(chip, currentBucket) {
    const btns = chip.querySelector('.bc-btns');
    if (!btns) return;
    const opts = [['needs', 'N'], ['wants', 'W'], ['savings', 'S'], ['ignore', '✕']];
    btns.innerHTML = '';
    opts.forEach(([k2, l2]) => {
      if (k2 === currentBucket) return;
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'bc-move';
      b.dataset.to = k2;
      b.title = 'Move to ' + k2;
      b.textContent = l2;
      b.addEventListener('click', () => moveBucket(chip.dataset.cat, k2));
      btns.appendChild(b);
    });
  }

  async function moveBucket(cat, to) {
    const chip = document.querySelector(`.bucket-chip[data-cat="${CSS.escape(cat)}"]`);
    const targetCol = document.querySelector(`.bucket-col[data-bucket="${CSS.escape(to)}"] .bucket-drop`);
    const prevCol = chip ? chip.closest('.bucket-col') : null;
    if (chip && targetCol) {
      targetCol.appendChild(chip);
      buildChipButtons(chip, to);
      window.Meridian.pulseRow(chip);
    }
    try {
      const data = await window.Meridian.postJSON('/budget/bucket', {
        cat,
        bucket: to,
        period: BOOT.period,
        source: BOOT.activeSource,
      });
      applyBudgetSnapshot(data.snapshot);
      window.Meridian.toast(data.message || `Moved ${cat} to ${to}.`);
    } catch (err) {
      if (chip && prevCol) {
        prevCol.querySelector('.bucket-drop')?.appendChild(chip);
        buildChipButtons(chip, prevCol.dataset.bucket);
      }
      window.Meridian.toast(err.message || 'Could not save bucket', { type: 'bad' });
    }
  }

  document.querySelectorAll('.bucket-chip').forEach((ch) => {
    ch.addEventListener('dragstart', (e) => {
      e.dataTransfer.setData('text/plain', ch.dataset.cat);
      ch.classList.add('drag');
    });
    ch.addEventListener('dragend', () => ch.classList.remove('drag'));
    ch.querySelectorAll('.bc-move').forEach((b) => b.addEventListener('click', () => moveBucket(ch.dataset.cat, b.dataset.to)));
  });

  document.querySelectorAll('.bucket-col').forEach((col) => {
    col.addEventListener('dragover', (e) => { e.preventDefault(); col.classList.add('over'); });
    col.addEventListener('dragleave', () => col.classList.remove('over'));
    col.addEventListener('drop', (e) => {
      e.preventDefault();
      col.classList.remove('over');
      const cat = e.dataTransfer.getData('text/plain');
      if (cat) moveBucket(cat, col.dataset.bucket);
    });
  });

  // Quick-contribute buttons on Savings Goal cards
  document.querySelectorAll('[data-goal-quick]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const gid = btn.dataset.goalId;
      const amt = btn.dataset.goalQuick;
      const fd = new FormData();
      fd.append('action', 'contribute');
      fd.append('id', gid);
      fd.append('amount', amt);
      fd.append('period', BOOT.period);
      fd.append('source', BOOT.activeSource);
      window.Meridian.setLoading(btn, true, '…');
      try {
        const data = await window.Meridian.postJSON('/budget/goal', fd);
        window.Meridian.toast(data.message || 'Goal updated.');
        setTimeout(() => window.location.reload(), 380);
      } catch (err) {
        window.Meridian.toast(err.message || 'Could not update goal', { type: 'bad' });
        window.Meridian.setLoading(btn, false);
      }
    });
  });

  // Goal delete confirmation modal
  document.querySelectorAll('form.goal-action-form button[value="delete"]').forEach((delBtn) => {
    delBtn.addEventListener('click', async (e) => {
      e.preventDefault();
      const form = delBtn.closest('form');
      const ok = await window.Meridian.confirmModal({
        title: 'Delete savings goal?',
        body: 'This will remove the savings goal from your Savings bucket.',
        confirmLabel: 'Delete goal',
        danger: true,
      });
      if (ok && form) {
        const hiddenAct = document.createElement('input');
        hiddenAct.type = 'hidden'; hiddenAct.name = 'action'; hiddenAct.value = 'delete';
        form.appendChild(hiddenAct);
        form.submit();
      }
    });
  });

  // Chart.js Visualizations
  function initCharts() {
    if (typeof Chart === 'undefined') return;
    const c = window.Meridian ? window.Meridian.getChartColors() : { surface: '#1d222b', grid: 'rgba(255,255,255,0.04)', text: '#9ba3b5', tooltipBg: '#252b36', tooltipBorder: '#394253', title: '#eaedf3', tooltipBody: '#c7cddb' };
    const tooltipCfg = {
      backgroundColor: c.tooltipBg,
      borderColor: c.tooltipBorder,
      borderWidth: 1,
      titleColor: c.title,
      bodyColor: c.tooltipBody,
      padding: 10,
      cornerRadius: 8,
    };

    const pieData = [
      { label: 'Needs (50%)', val: BOOT.needsActual, color: '#52ad8c' },
      { label: 'Wants (30%)', val: BOOT.wantsActual, color: '#7b6ea8' },
      { label: 'Savings (20%)', val: BOOT.savingsActual, color: '#6d95bd' },
      { label: 'Unallocated', val: BOOT.unallocated, color: '#363e4d' },
    ].filter((d) => d.val > 0);
    if (!pieData.length) {
      pieData.push(
        { label: 'Needs Target (50%)', val: 50, color: '#52ad8c' },
        { label: 'Wants Target (30%)', val: 30, color: '#7b6ea8' },
        { label: 'Savings Target (20%)', val: 20, color: '#6d95bd' },
      );
    }

    rulePie = new Chart('rule-pie', {
      type: 'doughnut',
      data: {
        labels: pieData.map((d) => d.label),
        datasets: [{ data: pieData.map((d) => d.val), backgroundColor: pieData.map((d) => d.color), borderColor: c.surface, borderWidth: 2 }]
      },
      options: {
        maintainAspectRatio: false,
        cutout: '64%',
        plugins: {
          legend: { position: 'right', labels: { boxWidth: 12, padding: 12, color: c.text } },
          tooltip: { ...tooltipCfg, callbacks: { label: (ctx) => ` ${ctx.label}: $${ctx.parsed.toFixed(2)}` } }
        }
      }
    });

    ruleBars = new Chart('rule-bars', {
      type: 'bar',
      data: {
        labels: ['Needs (50%)', 'Wants (30%)', 'Savings (20%)'],
        datasets: [
          { label: 'Target', data: [BOOT.needsTarget, BOOT.wantsTarget, BOOT.savingsTarget], backgroundColor: 'rgba(114, 123, 143, 0.45)', borderRadius: 6 },
          { label: 'Actual', data: [BOOT.needsActual, BOOT.wantsActual, BOOT.savingsActual], backgroundColor: ['#52ad8c', '#7b6ea8', '#6d95bd'], borderRadius: 6 },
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
          tooltip: { ...tooltipCfg, callbacks: { label: (ctx) => ` ${ctx.dataset.label}: $${ctx.parsed.y.toFixed(2)}` } }
        }
      }
    });

    if (window.Meridian) {
      window.Meridian.onThemeChange((_, nc) => {
        if (rulePie) {
          rulePie.data.datasets[0].borderColor = nc.surface;
          rulePie.options.plugins.legend.labels.color = nc.text;
          Object.assign(rulePie.options.plugins.tooltip, { backgroundColor: nc.tooltipBg, borderColor: nc.tooltipBorder, titleColor: nc.title, bodyColor: nc.tooltipBody });
          rulePie.update();
        }
        if (ruleBars) {
          ruleBars.options.scales.y.grid.color = nc.grid;
          ruleBars.options.scales.y.ticks.color = nc.text;
          ruleBars.options.scales.x.ticks.color = nc.text;
          ruleBars.options.plugins.legend.labels.color = nc.text;
          Object.assign(ruleBars.options.plugins.tooltip, { backgroundColor: nc.tooltipBg, borderColor: nc.tooltipBorder, titleColor: nc.title, bodyColor: nc.tooltipBody });
          ruleBars.update();
        }
      });
    }
  }

  initCharts();
})();
