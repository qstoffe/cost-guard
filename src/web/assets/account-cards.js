'use strict';
// Shared Watch/Accounts presentation over the one application-owned Live observation.
const AccountCards = (() => {
  const el = (...args) => ReportView.element(...args);
  const display = (row, key) => ReportView.display(row, key);
  // This flag comes from the existing normalized native-period calculation.
  // Missing period evidence is unknown, not proof of a native monthly window.
  const monthlyApplicable = quota => quota.ccost_reference?.monthly_applicable !== false;
  const quotaCost = row => display(row.quota, 'ccost_' + ReportView.quotaView(row.quota, row).mode);
  const gridRow = (node, row) => node.style.setProperty('grid-row', String(row));
  function physicalWidth(root, resized) {
    let resolution;
    const update = () => {
      const ratio = window.devicePixelRatio || 1;
      const scale = ratio * (window.visualViewport?.scale || 1);
      root.style.setProperty('--watch-account-width', Math.floor(448 / scale) + 'px');
      resized(); // Row membership can change even if the grid's outer size does not.
      resolution?.removeEventListener('change', update);
      resolution = window.matchMedia(`(resolution: ${ratio}dppx)`);
      resolution.addEventListener('change', update);
    };
    window.addEventListener('resize', update);
    window.visualViewport?.addEventListener('resize', update);
    update();
  }
  function quotaTrack(value, current) {
    const quota = () => value().quota, view = () => ReportView.quotaView(quota(), value());
    const amount = monthly => !monthly && quota().unlimited ? 'Unlimited' :
      (current() || quota().last_known) && ReportView.capacityKnown(quota(), monthly)
        ? display(quota(), monthly ? 'monthly_capacity' : 'ccost_capacity') : '?';
    const help = monthly => {
      if (quota().last_known && ReportView.capacityKnown(quota(), monthly))
        return ReportView.quotaCapacityHelp(quota(), monthly);
      if (!current()) return '';
      if (quota().unlimited && !monthly) return '';
      if (ReportView.capacityKnown(quota(), monthly)) {
        // Basis is source-qualified by the projection, not inferred from provider or text.
        if (!monthly && quota().ccost_reference.basis === 'native') return '';
        if (!quota().ccost_reference.retained_capacity && (monthly || quota().ccost_reference.basis === 'ratio'))
          return ReportView.quotaCapacityHelp(quota(), monthly).split('\n')[0];
      }
      return ReportView.quotaCapacityHelp(quota(), monthly);
    };
    function capacityLine(monthly) {
      const line = el('div', undefined, monthly ? 'watch-monthly-capacity metric-value' : 'watch-quota-capacity metric-value');
      const text = () => {
        const label = monthly ? 'Monthly Capacity' : display(quota(), 'capacity_label');
        return (label === 'N/A' ? 'Capacity' : label) + ': ' + amount(monthly);
      };
      let available;
      ReportView.bind(line, () => {
        const needed = Boolean(help(monthly));
        if (available === needed) return;
        // Replace only the help owner when eligibility changes. Detached owners
        // cannot leave a popup, ARIA reference or inert keyboard stop behind.
        if (line.firstChild) ContextHelp.dismiss(line.firstChild);
        const value = el('span', text);
        if (needed) ContextHelp.value(value, () => help(monthly));
        line.replaceChildren(value);
        available = needed;
      });
      return line;
    }
    const summary = () => quota().unlimited ? 'Unlimited' : view().percent === '—' ? '—' : view().percent + ' ' + view().mode;
    const label = el('div'); label.append(el('span', () => `${ReportView.quotaLabel(quota())} · ${summary()}`));
    ReportView.bind(label, () => label.className = 'watch-quota-summary metric-value' + (view().exhausted ? ' watch-quota-exhausted' : ''));
    label.append(el('span', () => ` (${quotaCost(value())})`, 'watch-period-cost'));
    const capacity = capacityLine(false), monthly = capacityLine(true);
    const spacer = el('div', undefined, 'watch-capacity-spacer'); spacer.setAttribute('aria-hidden', 'true');
    if (quota().quota_display?.used.note || quota().quota_display?.remaining.note)
      label.append(el('span', () => view().note ? ' · ' + view().note : '', 'warning'));
    const track = el('div', undefined, 'watch-quota-track');
    if (!quota().unlimited && value().used_fraction != null) {
      const bar = el('progress'); bar.max = 1;
      ReportView.bind(bar, () => {
        bar.value = view().fraction;
        bar.setAttribute('aria-label', ReportView.quotaLabel(quota()) + ' ' + view().mode);
        bar.setAttribute('aria-valuetext', summary() + (view().exhausted ? ' · exhausted' : ''));
        bar.className = view().exhausted ? 'watch-quota-exhausted' : '';
      });
      track.append(bar);
    } else track.append(el('span', () => quota().unlimited ? 'No usage limit' : 'N/A', 'detail'));
    return {
      nodes: [label, capacity, ...(monthlyApplicable(quota()) ? [monthly] : []), track],
      align(row, extra) {
        gridRow(label, row++); gridRow(capacity, row++);
        const slot = monthlyApplicable(quota()) ? monthly : extra ? spacer : null;
        for (const node of [monthly, spacer]) {
          if (node === slot) {
            if (node.parentNode !== track.parentNode) track.parentNode.insertBefore(node, track);
            gridRow(node, row); ReportView.syncUnits(node);
          } else if (node.parentNode) node.remove();
        }
        if (extra) row++;
        gridRow(track, row++);
        return row;
      }
    };
  }
  function quotaDetails(parent, value) {
    const reset = el('p', undefined, 'detail'), clock = el('span', () => display(value(), 'watch_reset')); reset.append(clock);
    if (value().quota.reset_at_ms != null) ContextHelp.value(clock, () => display(value().quota, 'reset_at_ms'));
    parent.append(reset);
    const pace = () => value().quota.ccost_pace;
    const day = el('p', undefined, 'detail'), workday = el('p', undefined, 'detail');
    day.append(ReportView.estimateValue(el('span', () => `Remaining: ${display(pace(), 'ccost_per_day')}/day`),
      pace, () => 'ccost_per_day'));
    workday.append(ReportView.estimateValue(el('span', () => pace()?.workdays === 0 ? 'Remaining: no workdays left' :
      `Remaining: ${display(pace(), 'ccost_per_workday')}/workday`), pace, () => 'ccost_per_workday'));
    ReportView.bind(parent, () => {
      if (pace() && day.parentNode !== parent) {
        parent.insertBefore(day, parent.children[1] || null); parent.insertBefore(workday, parent.children[2] || null);
      } else if (!pace()) { day.remove(); workday.remove(); }
    });
    if (value().restricted) parent.append(el('p', () => ReportView.quotaLabel(value().quota) + ' · Provider restriction reported', 'warning'));
  }
  class Subscription {
    constructor(showDetails) {
      this.root = el('section', undefined, 'account-card account-subscription watch-subscription');
      if (showDetails) this.detailsLink = el('a', 'Details', 'account-details-link');
    }
    align(extras, rows) {
      let row = 3; // Account heading and Today precede the ordered quota slots.
      this.levels.forEach((level, index) => {
        if (level.divider) gridRow(level.divider, row++);
        row = level.track.align(row, extras[index]);
        gridRow(level.details, row++);
      });
      gridRow(this.warningLines, rows);
      this.root.style.setProperty('--watch-card-rows', String(rows));
    }
    draw() {
      const item = () => this.value;
      ReportView.bind(this.root, () => {
        this.root.dataset.availability = item().observation.availability;
        this.root.dataset.exhausted = String([item().primary, ...item().secondary].some(q => ReportView.quotaView(q.quota, q).exhausted));
      });
      const cost = el('p', undefined, 'metric-value');
      const todayHelp = "This account's reference cost for the local calendar day.";
      cost.append(ContextHelp.value(el('span', 'CCost Today:'), ReportView.ccostHelp(todayHelp)), ' ');
      cost.append(ContextHelp.value(el('span', () => {
        const today = item().ccost_scopes.find(scope => scope.name === 'today');
        return display(today?.cost, 'account_ccost');
      }), todayHelp));
      const primary = el('div', undefined, 'watch-primary-details');
      quotaDetails(primary, () => item().primary);
      const track = quotaTrack(() => item().primary, () => this.capacityCurrent);
      this.levels = [{track, details: primary}];
      this.lower = el('div', undefined, 'watch-account-footer');
      this.warningLines = el('div', undefined, 'watch-account-warnings');
      const secondary = el('div', undefined, 'watch-account-details');
      item().secondary.forEach((_, index) => {
        const value = () => item().secondary[index], group = el('div', undefined, 'watch-secondary-quota');
        const track = quotaTrack(value, () => this.capacityCurrent), divider = el('div', undefined, 'watch-quota-divider');
        divider.setAttribute('aria-hidden', 'true');
        const details = el('div', undefined, 'watch-secondary-details'); quotaDetails(details, value);
        group.append(divider, ...track.nodes, details); secondary.append(group);
        this.levels.push({track, divider, details});
      });
      if (item().secondary.length) this.lower.append(secondary);
      if (!this.heading) {
        this.heading = ReportView.accountHeading(() => item().observation, 'h4', {quotaVerification: true});
        this.root.append(this.heading);
      }
      // Track-shape redraws must not detach the focused heading link.
      for (const child of [...this.root.children]) if (child !== this.heading) child.remove();
      this.root.append(cost, ...track.nodes, primary);
      this.warningSignature = null;
    }
    update(value, stale) {
      const obs = value.observation;
      // Copilot quota retention and expiry are already resolved by the published account.
      const projectedQuota = obs.provider_id === 'github-copilot';
      if (projectedQuota) stale = obs.availability === 'stale';
      if (obs.observed_at_ms != null && obs.observed_at_ms !== this.lastObserved)
        this.partialObservation = obs.availability === 'partial' && !stale;
      const usable = !stale && (obs.availability === 'available' || this.partialObservation);
      this.capacityCurrent = usable;
      const chatgptSignIn = value.quota_hint === 'chatgpt_sign_in';
      const lines = [];
      if (chatgptSignIn)
        lines.push('Cost Guard can’t read your Codex quota with “Sign in with ChatGPT”. To see your quota, try “Codex browser” under Settings → Providers → OpenAI in OpenCode.');
      if (obs.status === 'blocked' && ![value.primary, ...value.secondary].some(q => q.exhausted || q.restricted))
        lines.push('Provider restriction reported');
      if (!chatgptSignIn && !projectedQuota && !usable && this.value && !this.value.blocking_quota && !value.blocking_quota &&
          ![value.primary, ...value.secondary].some(q => q.restricted || q.exhausted)) {
        // Retain native figures only: independently published accounting (including
        // midnight/unknown Today) must not freeze with a failed quota observation.
        const observed = q => ({...q, quota:{...q.quota, ccost_pace:null}});
        value = {...value, primary:observed(this.value.primary), secondary:this.value.secondary.map(observed)};
      }
      if (usable) this.lastObserved = obs.observed_at_ms;
      const signature = JSON.stringify([value, lines, usable]);
      if (signature === this.signature) return;
      this.value = value;
      // Only actual track/slot changes rebuild card contents. Ordinary values,
      // reset clocks, warnings and settings update bound nodes and active help.
      const shape = JSON.stringify([value.primary, ...value.secondary].map(q => [q.quota.unlimited, q.used_fraction != null,
        q.quota.reset_at_ms != null, q.restricted,
        Boolean(q.quota.quota_display?.used.note || q.quota.quota_display?.remaining.note)]));
      if (shape !== this.shape) { this.draw(); this.shape = shape; }
      const warningSignature = JSON.stringify(lines);
      if (warningSignature !== this.warningSignature) {
        this.warningLines.replaceChildren(...lines.map(text => el('p', text, 'warning')));
        if (lines.length) this.lower.append(this.warningLines);
        else this.warningLines.remove();
        if (this.lower.children.length) this.root.append(this.lower);
        else this.lower.remove();
        this.warningSignature = warningSignature;
      }
      ReportView.syncUnits(this.root);
      if (this.detailsLink) {
        if (value.model_quota) {
          this.detailsLink.href = '#/accounts/' + value.model_quota.id;
          this.detailsLink.setAttribute('aria-label', `Details for ${obs.label}`);
          if (this.detailsLink.parentNode !== this.heading) this.heading.append(this.detailsLink);
        } else this.detailsLink.remove();
      }
      this.signature = signature;
    }
  }
  class View {
    constructor(showLoading = false, showDetails = false) {
      this.showLoading = showLoading;
      this.showDetails = showDetails;
      this.root = el('div', undefined, 'live-account-cards');
      this.cards = new Map();
      this.message = el('p'); this.message.setAttribute('role', 'status');
      this.grid = el('div', undefined, 'account-grid watch-account-grid');
      if (typeof ResizeObserver !== 'undefined') new ResizeObserver(() => this.align()).observe(this.grid);
      physicalWidth(this.root, () => this.align());
      this.update({});
    }
    attach(parent) {
      if (this.root.parentNode !== parent) {
        ReportView.syncUnits(this.root);
        parent.replaceChildren(this.root);
        this.align();
      }
    }
    align() {
      // Share semantic slots at every ordinal, within this physical comparison row.
      const template = typeof getComputedStyle === 'function' ? getComputedStyle(this.grid).gridTemplateColumns : '';
      const columns = template && template !== 'none' ? template.trim().split(/\s+/).length : this.cards.size || 1;
      const cards = [...this.cards.values()];
      for (let index = 0; index < cards.length; index += columns) {
        const peers = cards.slice(index, index + columns);
        const quotas = peers.map(card => [card.value.primary, ...card.value.secondary]);
        const count = Math.max(...quotas.map(levels => levels.length));
        const extras = Array.from({length: count}, (_, level) => quotas.some(levels =>
          levels[level] && monthlyApplicable(levels[level].quota)));
        // Each real level: summary, Capacity, optional monthly, track, details;
        // each subsequent level also has a divider. Missing tails stay empty grid
        // cells, with no phantom DOM, semantics or maximum quota-count assumption.
        const rows = 2 + extras.reduce((sum, extra, level) => sum + 4 + Number(extra) + Number(level > 0), 0) + 1;
        for (const card of peers) card.align(extras, rows);
      }
    }
    update(view) {
      this.costs ||= new ReportView.CostDisplay();
      const failed = view.quota_stale || view.quota_recovering_count > 0;
      // Missing publication is pending, not an observed empty population. A
      // failed empty read must not erase the last usable common observation.
      if (view.accounts && (view.accounts.accounts.length || !failed)) {
        const wanted = [], keep = new Set();
        const day = ReportView.formatDateTime(view.now_ms ?? view.accounts.now_ms,
          ReportView.DateTimeMode.DATE, view.timezone_id ?? ReportView.configuredTimezone());
        for (let item of view.accounts.accounts) {
          const key = JSON.stringify([item.observation.provider_id, item.observation.id]); keep.add(key);
          item = {...item, ccost_scopes: item.ccost_scopes.map(scope => ({...scope,
            cost: this.costs.select(scope.cost, /^\d{4}-\d{2}-\d{2}$/.test(day) ? [view.source_label, key, scope.name,
              scope.name === 'today' ? day : scope.name === 'this month' ? day.slice(0, 7) :
                [item.primary, ...item.secondary].map(value => value.quota.reset_at_ms)] : null, 'known_ccost')}))};
          if (!this.cards.has(key)) this.cards.set(key, new Subscription(this.showDetails));
          const card = this.cards.get(key); card.update(item, view.quota_stale); wanted.push(card.root);
        }
        for (const key of this.cards.keys()) if (!keep.has(key)) this.cards.delete(key);
        // Keep responsive row membership in publication order, including reorders.
        this.cards = new Map(view.accounts.accounts.map(item => {
          const key = JSON.stringify([item.observation.provider_id, item.observation.id]); return [key, this.cards.get(key)];
        }));
        for (const node of [...this.grid.children]) if (!wanted.includes(node)) node.remove();
        wanted.forEach((node, index) => {
          if (this.grid.children[index] !== node) this.grid.insertBefore(node, this.grid.children[index] || null);
        });
        this.observed = true;
      }
      const missing = failed && !view.accounts?.accounts.length;
      const message = this.observed && !this.cards.size ? 'No configured accounts detected.' :
        !this.observed && this.showLoading ? 'Loading…' : '';
      ReportView.text(this.message, message);
      // Keep the healthy view grid-only and preserve its DOM through health updates.
      if (this.cards.size && this.grid.parentNode !== this.root) this.root.append(this.grid);
      if (!this.cards.size) this.grid.remove();
      if (message && this.message.parentNode !== this.root) this.root.append(this.message);
      if (!message) this.message.remove();
      this.align();
    }
  }
  const allowanceFormat = new Intl.NumberFormat(undefined, {maximumSignificantDigits: 2});

  class Detail {
    constructor(id) {
      this.id = id;
      this.root = el('div', undefined, 'session-detail');
      const back = el('a', '↩ Back to Accounts');
      const close = el('a', '×', 'session-close');
      back.href = close.href = '#/accounts';
      close.setAttribute('aria-label', 'Close account detail and return to Accounts');
      const nav = el('div', undefined, 'session-detail-navigation');
      nav.append(back, close);
      this.title = el('h1', 'Account details', 'session-indicator-heading');
      this.content = el('section', undefined, 'session-detail-card');
      this.root.append(nav, this.title, this.content);
    }
    attach(parent, view) {
      const item = view?.accounts?.accounts.find(account => account.model_quota?.id === this.id);
      const data = item?.model_quota;
      const signature = JSON.stringify([item?.observation.label, data, !!view?.accounts]);
      if (this.signature !== signature) {
        this.signature = signature;
        ReportView.text(this.title, item?.observation.label || 'Account details');
        this.content.replaceChildren(el('h2', 'Experimental subscription model comparison'));
        if (!data) {
          const message = view?.accounts ? 'This account comparison is unavailable.' : 'Loading account details…';
          this.content.append(el('p', message));
        } else this.drawComparison(data, view.timezone_id);
      }
      if (this.root.parentNode !== parent) parent.replaceChildren(this.root);
    }
    drawComparison(data, zone) {
      const reference = data.rows.find(row => row.model === data.reference);
      const basis = 'Same token mix: 3% uncached input, 95% cache read, 1% cache write, and 1% output (including reasoning). ' +
        'Reference prices help normalize the mix; where unavailable, approximate category weights are used. ' +
        'The quota rates come from observed shared quota changes. Ratios compare token allowance, not task success.';
      const intro = el('p', reference ? `Approximate token allowance relative to ${reference.label} (1×).` :
        'Learning from shared quota observations. There is not enough evidence for a comparison yet.');
      this.content.append(intro, ContextHelp.value(el('span', 'Comparison basis', 'detail'), basis));
      if (!data.rows.length) return;
      const table = el('table');
      table.setAttribute('aria-label', 'Experimental relative token allowance');
      const header = table.createTHead().insertRow();
      for (const label of ['Model', 'Relative Token Allowance', 'Evidence']) {
        const cell = el('th', label);
        cell.scope = 'col';
        header.append(cell);
      }
      const body = table.createTBody();
      for (const row of data.rows) {
        const line = body.insertRow(), model = el('th', row.label);
        model.scope = 'row';
        line.append(model);
        if (row.allowance == null) {
          line.append(el('td', '—'), el('td', 'Insufficient evidence'));
          continue;
        }
        const ratio = row.model === data.reference ? '1× (reference)' : `~${allowanceFormat.format(Number(row.allowance))}×`;
        const age = ReportView.formatDateTime(row.observed_at_ms, ReportView.DateTimeMode.DATE, zone);
        const evidence = row.older ? 'Older estimate' : 'Approximate';
        const help = [`Evidence: ${row.strength}.`, `Last observation: ${age}.`, `Shared windows: ${row.windows.join(', ')}.`,
          row.inferred && 'Some requests were associated by compatible route; billing identity was not verified.',
          row.limited && 'Token categories, normalization, or request coverage were incomplete or assumed.',
          row.disagreement && 'Window estimates differ materially.', 'External activity and reporting lag may affect these values.'];
        const qualification = el('td');
        qualification.append(ContextHelp.value(el('span', evidence), help.filter(Boolean).join('\n')));
        line.append(el('td', ratio), qualification);
      }
      const scroll = el('div', undefined, 'table-scroll');
      scroll.append(table);
      this.content.append(scroll);
    }
  }
  function compactQuotaHelp(primary) {
    const capacity = display(primary.quota, 'capacity_amount');
    const summary = `Capacity: ${capacity === '?' ? 'N/A' : capacity}\nNext reset: ${display(primary, 'mini_reset')}`;
    const pace = primary.quota.ccost_pace;
    if (!pace) return summary;
    const lines = [];
    const day = display(pace, 'ccost_per_day');
    if (day && day !== 'N/A') lines.push(`CCost Remaining/day: ${day}`);
    if (pace.workdays === 0) lines.push('No workdays left');
    else {
      const workday = display(pace, 'ccost_per_workday');
      if (workday && workday !== 'N/A') lines.push(`CCost Remaining/workday: ${workday}`);
    }
    return lines.length ? `${summary}\n\n${lines.join('\n')}` : summary;
  }
  function compactQuotas(item) {
    // Keep colours and legend order independent of blocking promotion and fill length.
    const rows = [item.primary, ...item.secondary].sort((a, b) =>
      a.quota.label.localeCompare(b.quota.label, 'en', {numeric: true}));
    return rows.map((row, index) => {
      const q = row.quota, view = ReportView.quotaView(q, row);
      const label = ReportView.quotaLabel(q).replace(/^(\d+)(?:-hours?|h)$/i, '$1H');
      const usage = q.unlimited ? 'Unlimited' : view.percent === '—' ? 'Usage unavailable' : `${view.percent} ${view.mode}`;
      const warning = row.restricted ? ' · provider restriction' : '';
      const ink = row === item.primary && view.exhausted ? 'var(--error)' :
        rows.length === 1 ? 'var(--watch-quota-fill)' : `var(--quota-${index % 6})`;
      const text = `${label} · ${usage}${warning}\n${compactQuotaHelp(row)}` +
        (q.last_known ? '\nShowing the last known quota.' : '');
      return {row, view, label, usage, warning, ink, text};
    });
  }
  // Shared compact subscription presenter; owns neither acquisition nor PiP.
  class CompactView {
    constructor(doc = document) {
      this.doc = doc;
      this.el = (tag, value, name) => {
        const node = doc.createElement(tag);
        if (value !== undefined) node.textContent = value;
        if (name) node.className = name;
        return node;
      };
      this.root = this.el('ul', undefined, 'mini-accounts');
      this.root.tabIndex = 0;
      this.root.setAttribute('aria-label', 'Subscription usage and same-period observed CCost');
      this.lines = new Map();
    }
    layers(track, name, rows) {
      const layers = rows.filter(({row, view}) => !row.quota.unlimited && view.fraction != null)
        .sort((a, b) => b.view.fraction - a.view.fraction);
      track.hidden = !layers.length;
      while (track.children.length > layers.length) track.children[track.children.length - 1].remove();
      layers.forEach(({view, label, ink, usage, warning}, index) => {
        const bar = track.children[index] || this.el('progress');
        if (!track.children[index]) track.append(bar);
        bar.max = 1; bar.value = view.fraction;
        bar.style.color = ink;
        bar.style.setProperty('--inset', `min(${index}px, ${45 * index / layers.length}%)`);
        bar.setAttribute('aria-label', `${name} · ${label} ${view.mode}`);
        bar.setAttribute('aria-valuetext', usage + warning + (view.exhausted ? ' · exhausted' : ''));
      });
    }
    update(view) {
      const text = ReportView.text, display = ReportView.display;
      const accounts = view?.accounts?.accounts, wanted = [];
      for (const item of accounts || []) {
        const obs = item.observation, primary = item.primary;
        const key = JSON.stringify([obs.provider_id, obs.id]);
        let line = this.lines.get(key);
        if (!line) {
          line = this.el('li');
          const label = this.el('div'); label.append(this.el('span'));
          line.append(label, this.el('div', undefined, 'mini-track'));
          ContextHelp.value(label.children[0], () => line.helpText, line);
          this.lines.set(key, line);
        }
        ReportView.bind(line, () => {
          const rows = compactQuotas(item);
          const {view: quota, label, usage, warning} = rows.find(entry => entry.row === primary);
          const windowLabel = rows.length > 1 || item.blocking_quota ? ' · ' + label : '';
          line.helpText = ContextHelp.legend(rows.map(({ink, text}) => ({ink, text})));
          text(line.children[0].children[0], `${obs.label}${windowLabel} · ${usage} (${display(primary.quota, 'ccost_' + quota.mode)})${warning}`);
          this.layers(line.children[1], obs.label, rows);
          ContextHelp.refresh(line);
          line.className = quota.exhausted && quota.mode === 'remaining' ? 'mini-exhausted' : primary.restricted ? 'mini-warning' : '';
        });
        wanted.push(line);
      }
      if (!wanted.length) {
        this.empty ||= this.el('li');
        text(this.empty, accounts ? 'No configured subscriptions' : 'Acquiring subscriptions…'); wanted.push(this.empty);
      }
      const keep = new Set(wanted);
      for (const node of [...this.root.children]) if (!keep.has(node)) node.remove();
      wanted.forEach((node, index) => {
        if (this.root.children[index] !== node) this.root.insertBefore(node, this.root.children[index] || null);
      });
      for (const [key, line] of this.lines) if (!keep.has(line)) this.lines.delete(key);
    }
  }
  const quotaTitle = label => label.replace(/(^|\s)(\p{Ll})/gu, (_, space, letter) => space + letter.toUpperCase());

  // Whole-session share of each contributing subscription's primary quota.
  class SessionUsage {
    constructor() {
      this.root = el('section', undefined, 'session-quota-usage');
      this.list = el('ul');
      this.list.setAttribute('role', 'list');
      const heading = el('h3', 'Quota Usage', 'session-indicator-heading');
      this.feedback = el('span'); heading.append(this.feedback);
      this.empty = el('p', '', 'detail'); this.empty.setAttribute('role', 'status');
      this.root.append(heading, this.empty, this.list);
      this.lines = new Map(); this.root.hidden = true;
    }
    update(value, state = 'unavailable') {
      this.root.hidden = false;
      const accounts = (value?.accounts || []).map(({observation, quotas}) => ({
        observation, quota: quotas.find(quota => quota.primary)
      })).filter(({quota}) => quota && quota.contribution !== 'zero');
      const pending = state === 'pending' || !this.settled && accounts.some(({quota}) => quota.state === 'pending');
      if (!pending) this.settled = true;
      ReportView.valueSlot(this.feedback, '', {pending, field: 'session quota usage'});
      if (pending && !value && this.lines.size) return;
      if (!value || this.scope !== value.scope) {
        ContextHelp.dismiss(this.list);
        this.lines.clear(); this.list.replaceChildren();
      }
      this.scope = value?.scope;
      ReportView.text(this.empty, accounts.length || pending ? '' : state === 'ready' ?
        'No applicable quota usage was recorded.' : 'Session quota usage unavailable.');
      const wanted = new Set();
      accounts.forEach(({observation, quota}, index) => {
        const key = JSON.stringify([observation.provider_id, observation.id]);
        wanted.add(key);
        let line = this.lines.get(key);
        if (!line) {
          line = el('li');
          line.append(el('span'), el('span'));
          this.lines.set(key, line);
        }
        const [label, share] = line.children;
        const description = `${observation.label} · ${quotaTitle(quota.label)}`;
        ReportView.text(label, `${description} — `);
        ReportView.valueSlot(share, quota.percent, {
          pending: quota.state === 'pending', field: `${description} session quota share`
        });
        ContextHelp.value(share, ['Whole-session consumption of this quota.', quota.reason].filter(Boolean).join('\n'));
        if (this.list.children[index] !== line) this.list.insertBefore(line, this.list.children[index] || null);
      });
      for (const [key, line] of this.lines) if (!wanted.has(key)) {
        ContextHelp.dismiss(line);
        line.remove(); this.lines.delete(key);
      }
      ContextHelp.refresh(this.list);
    }
  }
  return {View, Detail, CompactView, SessionUsage};
})();
