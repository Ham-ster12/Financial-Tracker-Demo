/* Meridian Debts & Cards — Card Grid, Edit Modal, Theme-Aware Doughnut & Payoff Simulator */
(function () {
  const bootEl = document.getElementById('debt-boot-data');
  if (!bootEl) return;
  let accts = JSON.parse(bootEl.textContent || '[]');
  let debtPie = null;
  let payoffChart = null;
  let strategy = 'avalanche';

  function parseApr(raw) {
    const n = parseFloat(String(raw || '').replace(/[^0-9.]/g, ''));
    return !isNaN(n) && n >= 0 ? n : 20.0;
  }

  window.switchDebtView = function (view) {
    const isCards = view !== 'table';
    document.getElementById('debt-view-cards-btn')?.classList.toggle('on', isCards);
    document.getElementById('debt-view-table-btn')?.classList.toggle('on', !isCards);
    const cv = document.getElementById('debt-cards-view');
    const tv = document.getElementById('debt-table-view');
    if (cv) cv.style.display = isCards ? '' : 'none';
    if (tv) tv.style.display = isCards ? 'none' : '';
  };

  window.setPayoffStrategy = function (next) {
    strategy = next === 'snowball' ? 'snowball' : 'avalanche';
    document.getElementById('sim-strat-avalanche')?.classList.toggle('on', strategy === 'avalanche');
    document.getElementById('sim-strat-snowball')?.classList.toggle('on', strategy === 'snowball');
    updatePayoffSimulator();
  };

  function simulatePayoff(extraMonthly, strat) {
    const active = accts
      .filter((a) => Number(a.est || 0) > 0)
      .map((a) => ({
        bal: Number(a.est || 0),
        apr: parseApr(a.apr) / 100 / 12,
        min: Math.max(15, Number(a.min_payment || 0) || Number(a.est || 0) * 0.025),
      }));
    if (!active.length) return { series: [0], months: 0, interest: 0 };

    const series = [Math.round(active.reduce((s, x) => s + x.bal, 0))];
    let totalInterest = 0;
    let months = 0;
    while (months < 240 && active.some((x) => x.bal > 0.01)) {
      months += 1;
      // Accrue interest
      active.forEach((x) => {
        if (x.bal <= 0) return;
        const intr = x.bal * x.apr;
        totalInterest += intr;
        x.bal += intr;
      });
      // Pay minimums first, accumulate freed minimums + extra into snowball/avalanche pool
      let pool = extraMonthly;
      active.forEach((x) => {
        if (x.bal <= 0) {
          pool += x.min;
          return;
        }
        const pay = Math.min(x.bal, x.min);
        x.bal -= pay;
        if (x.bal <= 0.01) {
          pool += x.min - pay;
          x.bal = 0;
        }
      });
      // Apply extra pool to target account
      const targets = active.filter((x) => x.bal > 0.01);
      targets.sort((a, b) => (strat === 'snowball' ? a.bal - b.bal : b.apr - a.apr));
      for (const t of targets) {
        if (pool <= 0) break;
        const pay = Math.min(t.bal, pool);
        t.bal -= pay;
        pool -= pay;
      }
      series.push(Math.round(active.reduce((s, x) => s + x.bal, 0)));
    }
    return { series, months, interest: totalInterest };
  }

  function updatePayoffSimulator() {
    const slider = document.getElementById('sim-extra-slider');
    const lbl = document.getElementById('sim-extra-val');
    if (!slider || !lbl) return;
    const extra = parseFloat(slider.value || '0') || 0;
    lbl.textContent = `$${extra.toFixed(0)}/mo`;

    const base = simulatePayoff(0, strategy);
    const boost = simulatePayoff(extra, strategy);

    const monthsEl = document.getElementById('sim-months');
    const savedEl = document.getElementById('sim-interest-saved');
    const fasterEl = document.getElementById('sim-months-saved');
    if (monthsEl) monthsEl.textContent = boost.months ? `${boost.months} mo` : 'Debt-free';
    if (savedEl) savedEl.textContent = `$${Math.max(0, Math.round(base.interest - boost.interest)).toLocaleString('en-US')}`;
    if (fasterEl) fasterEl.textContent = `${Math.max(0, base.months - boost.months)} mo faster`;

    if (payoffChart) {
      const maxLen = Math.max(base.series.length, boost.series.length);
      const labels = Array.from({ length: maxLen }, (_, i) => (i === 0 ? 'Now' : `Mo ${i}`));
      payoffChart.data.labels = labels;
      payoffChart.data.datasets[0].data = base.series;
      payoffChart.data.datasets[1].data = boost.series;
      payoffChart.update();
    }
  }
  window.updatePayoffSimulator = updatePayoffSimulator;

  // Debt Edit / Add Modal
  window.openDebtModal = function (id) {
    const dlg = document.getElementById('debt-modal');
    if (!dlg) return;
    const card = id ? accts.find((a) => a.id === id) : null;
    document.getElementById('debt-modal-title').textContent = card ? `Edit ${card.provider}` : 'Add Card or Loan';
    document.getElementById('dm-id').value = card ? card.id : '';
    document.getElementById('dm-provider').value = card ? (card.provider || '') : '';
    document.getElementById('dm-last4').value = card ? (card.last4 || '') : '';
    document.getElementById('dm-balance').value = card && card.balance != null ? card.balance : '';
    document.getElementById('dm-limit').value = card && card.limit != null ? card.limit : '';
    document.getElementById('dm-min').value = card && card.min_payment != null ? card.min_payment : '';
    document.getElementById('dm-apr').value = card ? (card.apr || '') : '';
    document.getElementById('dm-due').value = card ? (card.due || '') : '';
    document.getElementById('dm-asof').value = card ? (card.as_of || '') : '';
    const delBtn = document.getElementById('dm-delete-btn');
    if (delBtn) delBtn.style.display = card ? '' : 'none';
    dlg.showModal();
  };

  document.getElementById('debt-modal-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = document.getElementById('dm-save-btn');
    const id = document.getElementById('dm-id').value;
    const card = {
      provider: document.getElementById('dm-provider').value.trim(),
      last4: document.getElementById('dm-last4').value.trim(),
      balance: document.getElementById('dm-balance').value,
      limit: document.getElementById('dm-limit').value,
      min_payment: document.getElementById('dm-min').value,
      apr: document.getElementById('dm-apr').value.trim(),
      due: document.getElementById('dm-due').value.trim(),
      as_of: document.getElementById('dm-asof').value.trim(),
    };
    window.Meridian.setLoading(btn, true, 'Saving…');
    try {
      const data = await window.Meridian.postJSON('/debt/save', { action: 'upsert', id, card });
      document.getElementById('debt-modal').close();
      window.Meridian.toast(data.message || 'Saved.');
      setTimeout(() => window.location.reload(), 350);
    } catch (err) {
      window.Meridian.toast(err.message || 'Could not save', { type: 'bad' });
      window.Meridian.setLoading(btn, false);
    }
  });

  document.getElementById('dm-delete-btn')?.addEventListener('click', async () => {
    const id = document.getElementById('dm-id').value;
    if (!id) return;
    const ok = await window.Meridian.confirmModal({
      title: 'Delete this card or loan?',
      body: 'This removes the balance entry from your debt dashboard.',
      confirmLabel: 'Delete',
      danger: true,
    });
    if (!ok) return;
    try {
      const data = await window.Meridian.postJSON('/debt/save', { action: 'delete', id });
      document.getElementById('debt-modal').close();
      window.Meridian.toast(data.message || 'Deleted.');
      setTimeout(() => window.location.reload(), 350);
    } catch (err) {
      window.Meridian.toast(err.message || 'Could not delete', { type: 'bad' });
    }
  });

  // Charts
  function initCharts() {
    if (typeof Chart === 'undefined') return;
    const c = window.Meridian ? window.Meridian.getChartColors() : { surface: '#1d222b', grid: 'rgba(255,255,255,0.04)', text: '#9ba3b5', tooltipBg: '#252b36', tooltipBorder: '#394253', title: '#eaedf3', tooltipBody: '#c7cddb' };
    const tt = {
      backgroundColor: c.tooltipBg,
      borderColor: c.tooltipBorder,
      borderWidth: 1,
      titleColor: c.title,
      bodyColor: c.tooltipBody,
      padding: 10,
      cornerRadius: 8,
    };

    const positiveAccts = accts.filter((a) => Number(a.est || 0) > 0);
    if (positiveAccts.length && document.getElementById('pie')) {
      debtPie = new Chart('pie', {
        type: 'doughnut',
        data: {
          labels: positiveAccts.map((a) => a.provider + (a.last4 ? ' ••' + a.last4 : '')),
          datasets: [{ data: positiveAccts.map((a) => a.est), backgroundColor: ['#8b7ec8', '#d66e78', '#52ad8c', '#cfa054', '#6d95bd', '#a389c4', '#729e96', '#b89f5d', '#737e96'], borderColor: c.surface, borderWidth: 2 }]
        },
        options: {
          maintainAspectRatio: false,
          cutout: '64%',
          plugins: {
            legend: { position: 'right', labels: { boxWidth: 12, padding: 12, color: c.text } },
            tooltip: { ...tt, callbacks: { label: (ctx) => ` ${ctx.label}: $${ctx.parsed.toFixed(2)}` } }
          }
        }
      });
    }

    const simEl = document.getElementById('payoff-chart');
    if (simEl && positiveAccts.length) {
      payoffChart = new Chart(simEl, {
        type: 'line',
        data: {
          labels: [],
          datasets: [
            { label: 'Minimums only', data: [], borderColor: 'rgba(139, 147, 167, 0.7)', borderDash: [5, 5], borderWidth: 2, pointRadius: 0, tension: 0.25 },
            { label: 'With extra payment', data: [], borderColor: '#52ad8c', backgroundColor: 'rgba(82, 173, 140, 0.14)', borderWidth: 2.5, fill: true, pointRadius: 0, tension: 0.25 },
          ]
        },
        options: {
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          scales: {
            y: { beginAtZero: true, grid: { color: c.grid }, ticks: { color: c.text, callback: (v) => '$' + v.toLocaleString() } },
            x: { grid: { display: false }, ticks: { color: c.text, maxTicksLimit: 8 } }
          },
          plugins: {
            legend: { labels: { boxWidth: 12, color: c.text } },
            tooltip: { ...tt, callbacks: { label: (ctx) => ` ${ctx.dataset.label}: $${Number(ctx.parsed.y || 0).toLocaleString()}` } }
          }
        }
      });
      updatePayoffSimulator();
    }

    if (window.Meridian) {
      window.Meridian.onThemeChange((_, nc) => {
        const ntt = { backgroundColor: nc.tooltipBg, borderColor: nc.tooltipBorder, titleColor: nc.title, bodyColor: nc.tooltipBody };
        if (debtPie) {
          debtPie.data.datasets[0].borderColor = nc.surface;
          debtPie.options.plugins.legend.labels.color = nc.text;
          Object.assign(debtPie.options.plugins.tooltip, ntt);
          debtPie.update();
        }
        if (payoffChart) {
          payoffChart.options.scales.y.grid.color = nc.grid;
          payoffChart.options.scales.y.ticks.color = nc.text;
          payoffChart.options.scales.x.ticks.color = nc.text;
          payoffChart.options.plugins.legend.labels.color = nc.text;
          Object.assign(payoffChart.options.plugins.tooltip, ntt);
          payoffChart.update();
        }
      });
    }
  }

  initCharts();
})();
