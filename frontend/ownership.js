/* TankKoll — Navigation Shell, Ownership Costs, Service & Maintenance, Insurance & Reminders */
(function () {
  "use strict";

  const ownState = {
    tab: "overview", // overview | expenses | maintenance | insurance
    unit: localStorage.getItem("tankkoll-unit") || "mil",
    savTab: "calculator",
    trendChart: null,
    categories: [],
    vehicles: [],
    expenses: [],
    maintData: null,
    insData: null,
    remData: null,
    lastFocusedBeforeOverlay: null,
    lastFocusedBeforeModal: null,
  };

  const HASH_TO_VIEW = {
    overview: { view: "overview" },
    "market-history": { view: "history" },
    history: { view: "history" },
    savings: { view: "savings", savTab: "calculator" },
    "savings/discounts": { view: "savings", savTab: "discounts" },
    discounts: { view: "savings", savTab: "discounts" },
    "my-vehicle": { view: "vehicle" },
    vehicle: { view: "vehicle" },
    "fuel-log": { view: "log" },
    log: { view: "log" },
    ownership: { view: "ownership", ownTab: "overview" },
    "ownership/overview": { view: "ownership", ownTab: "overview" },
    "ownership/expenses": { view: "ownership", ownTab: "expenses" },
    "ownership/maintenance": { view: "ownership", ownTab: "maintenance" },
    "ownership/insurance": { view: "ownership", ownTab: "insurance" },
    alerts: { view: "alerts" },
    reminders: { view: "alerts" },
    settings: { view: "settings" },
  };

  const VIEW_TO_HASH = {
    overview: "overview",
    history: "market-history",
    savings: "savings",
    vehicle: "my-vehicle",
    log: "fuel-log",
    ownership: "ownership",
    alerts: "alerts",
    settings: "settings",
  };

  const fmtKr = (v) =>
    v == null || Number.isNaN(Number(v))
      ? "—"
      : `${Math.round(Number(v)).toLocaleString("sv-SE")} kr`;

  const fmtKr2 = (v) =>
    v == null || Number.isNaN(Number(v))
      ? "—"
      : `${Number(v).toLocaleString("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} kr`;

  const todayIso = () => new Date().toISOString().slice(0, 10);

  const REM_TYPE_LABELS = {
    insurance_renewal: "Insurance Renewal",
    vehicle_tax: "Vehicle Tax",
    inspection: "Inspection (Besiktning)",
    scheduled_maintenance: "Scheduled Maintenance",
    mileage_maintenance: "Mileage Service",
    tyre_change: "Seasonal Tyre Change",
    budget_threshold: "Budget Threshold",
    custom: "Custom Reminder",
  };

  const REC_TYPE_LABELS = {
    scheduled_service: "Scheduled Service",
    oil_filter: "Oil & Filter",
    workshop: "Workshop Repair",
    diy: "DIY Repair",
    parts: "Spare Parts",
    tyres: "Tyres",
    tyre_swap: "Seasonal Tyre Change",
    inspection: "Inspection",
    other: "Other",
  };

  const COV_LABELS = {
    traffic: "Traffic (Trafik)",
    partial: "Partial (Halv)",
    comprehensive: "Comprehensive (Hel)",
  };

  /* ==== MODAL HELPER ==== */
  function openOwnModal(title, html, onMount) {
    ownState.lastFocusedBeforeModal = document.activeElement;
    document.getElementById("ownModalTitle").textContent = title;
    const body = document.getElementById("ownModalBody");
    body.innerHTML = html;
    document.getElementById("ownModalBackdrop").classList.remove("hidden");
    document.getElementById("ownModal").classList.remove("hidden");
    if (typeof onMount === "function") onMount(body);
    setTimeout(() => {
      const firstInput = body.querySelector("input, select, textarea, button");
      firstInput?.focus();
    }, 30);
  }

  function closeOwnModal() {
    document.getElementById("ownModalBackdrop").classList.add("hidden");
    document.getElementById("ownModal").classList.add("hidden");
    if (ownState.lastFocusedBeforeModal?.focus) {
      ownState.lastFocusedBeforeModal.focus();
    }
  }

  /* ==== FULLSCREEN MOBILE OVERLAY + COLLAPSIBLE SIDEBAR ==== */
  function setMobileOverlayOpen(open) {
    const overlay = document.getElementById("mobileNavOverlay");
    const btn = document.getElementById("mobileMenuBtn");
    if (!overlay || !btn) return;
    if (open) {
      ownState.lastFocusedBeforeOverlay = document.activeElement;
      document.getElementById("locPopover")?.classList.add("hidden");
      overlay.classList.add("open");
      overlay.setAttribute("aria-hidden", "false");
      btn.setAttribute("aria-expanded", "true");
      document.body.style.overflow = "hidden";
      setTimeout(() => {
        const target = overlay.querySelector(".mobile-nav-item.active") || overlay.querySelector(".mobile-nav-item");
        target?.focus();
      }, 40);
    } else {
      overlay.classList.remove("open");
      overlay.setAttribute("aria-hidden", "true");
      btn.setAttribute("aria-expanded", "false");
      document.body.style.overflow = "";
      if (ownState.lastFocusedBeforeOverlay?.focus) {
        ownState.lastFocusedBeforeOverlay.focus();
      }
    }
  }

  function initSidebarAndOverlay() {
    const shell = document.getElementById("appShell");
    const collapseBtn = document.getElementById("sidebarCollapseBtn");
    const saved = localStorage.getItem("tankkoll-sidebar-collapsed");
    const isTablet = window.innerWidth >= 768 && window.innerWidth <= 1024;
    if (saved === "1" || (saved === null && isTablet)) {
      shell?.classList.add("sidebar-collapsed");
      collapseBtn?.setAttribute("aria-expanded", "false");
      collapseBtn?.setAttribute("aria-label", "Expand sidebar");
    }

    collapseBtn?.addEventListener("click", () => {
      const collapsed = shell.classList.toggle("sidebar-collapsed");
      localStorage.setItem("tankkoll-sidebar-collapsed", collapsed ? "1" : "0");
      collapseBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
      collapseBtn.setAttribute("aria-label", collapsed ? "Expand sidebar" : "Collapse sidebar");
      if (state.map) setTimeout(() => state.map.invalidateSize(), 220);
    });

    // Mobile overlay controls
    document.getElementById("mobileMenuBtn")?.addEventListener("click", () => setMobileOverlayOpen(true));
    document.getElementById("mobileMenuCloseBtn")?.addEventListener("click", () => setMobileOverlayOpen(false));
    document.querySelectorAll("#mobileOverlayNav .mobile-nav-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        setMobileOverlayOpen(false);
        switchView(btn.dataset.view);
      });
    });

    // Keyboard navigation & focus trap inside mobile overlay
    const overlay = document.getElementById("mobileNavOverlay");
    overlay?.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setMobileOverlayOpen(false);
        return;
      }
      const items = [...overlay.querySelectorAll("button")].filter((el) => el.offsetParent !== null);
      if (!items.length) return;
      const idx = items.indexOf(document.activeElement);
      if (e.key === "ArrowDown") {
        e.preventDefault();
        items[(idx + 1) % items.length].focus();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        items[(idx - 1 + items.length) % items.length].focus();
      } else if (e.key === "Tab") {
        const first = items[0];
        const last = items[items.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    });

    // Generic modal close
    document.getElementById("ownModalClose")?.addEventListener("click", closeOwnModal);
    document.getElementById("ownModalBackdrop")?.addEventListener("click", closeOwnModal);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !document.getElementById("ownModal").classList.contains("hidden")) {
        closeOwnModal();
      }
    });

    // Generic data-nav-view buttons
    document.querySelectorAll("[data-nav-view]").forEach((el) => {
      el.addEventListener("click", () => switchView(el.dataset.navView));
    });

    // Overview quick actions
    document.getElementById("ovQuickLogFuelBtn")?.addEventListener("click", () => {
      switchView("log");
      setTimeout(() => document.getElementById("flStation")?.focus(), 100);
    });
    document.getElementById("ovQuickLogExpBtn")?.addEventListener("click", async () => {
      await ensureCategoriesAndVehicles();
      openExpenseModal(null, () => {
        loadOverviewSummary();
        if (document.getElementById("view-ownership").classList.contains("active")) {
          loadOwnershipTab();
        }
      });
    });
    document.getElementById("vehOpenOwnershipBtn")?.addEventListener("click", () => {
      switchView("ownership");
    });

    // Handle hash routing on load & back/forward
    window.addEventListener("hashchange", applyHashRoute);
  }

  function syncContextualTopbar(view) {
    // Only show location selector on pages where geographic location is relevant
    const locWrap = document.getElementById("locPickerWrap");
    const refreshBtn = document.getElementById("refreshBtn");
    const showLoc = view === "overview" || view === "savings";
    const showRefresh = view === "overview" || view === "savings" || view === "history";
    locWrap?.classList.toggle("hidden", !showLoc);
    refreshBtn?.classList.toggle("hidden", !showRefresh);

    // Highlight mobile overlay items too
    document.querySelectorAll("#mobileOverlayNav .mobile-nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === view);
    });
  }

  function applyHashRoute() {
    const raw = (window.location.hash || "").replace(/^#\/?/, "").toLowerCase();
    const mapped = HASH_TO_VIEW[raw];
    if (!mapped) return;
    if (mapped.savTab) switchSavingsSubtab(mapped.savTab, false);
    if (mapped.ownTab) switchOwnershipTab(mapped.ownTab, false);
    window.switchView(mapped.view, { fromHash: true });
  }

  /* ==== MERGED SAVINGS & DISCOUNTS SUB-TABS ==== */
  function switchSavingsSubtab(tab, updateHash = true) {
    ownState.savTab = tab;
    document.querySelectorAll("[data-sav-tab]").forEach((b) => {
      const active = b.dataset.savTab === tab;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.getElementById("sav-pane-calculator")?.classList.toggle("active", tab === "calculator");
    document.getElementById("sav-pane-discounts")?.classList.toggle("active", tab === "discounts");
    if (tab === "discounts") {
      if (typeof loadDiscounts === "function") loadDiscounts();
      loadHistoricalSavingsSnapshot();
    } else if (tab === "calculator") {
      if (typeof loadSavings === "function") loadSavings();
    }
    if (updateHash) {
      history.replaceState(null, "", tab === "discounts" ? "#savings/discounts" : "#savings");
    }
  }

  async function loadHistoricalSavingsSnapshot() {
    const el = document.getElementById("savHistDiscounts");
    if (!el) return;
    try {
      const d = await api("/api/fuel-log?period=all");
      const disc = Number(d.discount_total_sek || 0);
      const vsLocal = d.savings_vs_local_avg_sek;
      const matches = d.local_benchmark_matches || 0;
      el.innerHTML = `
        <div class="three-col">
          <div class="spec-item"><div class="k">Recorded Pump Discounts</div><div class="v">${fmtKr2(disc)}</div></div>
          <div class="spec-item"><div class="k">Weighted Avg Paid</div><div class="v">${d.weighted_avg_price_sek != null ? d.weighted_avg_price_sek.toFixed(2) + " kr/l" : "—"}</div></div>
          <div class="spec-item"><div class="k">vs Local Avg (${matches} fills)</div><div class="v ${vsLocal > 0 ? "price-cheap" : vsLocal < 0 ? "price-high" : ""}">${vsLocal != null ? (vsLocal >= 0 ? "+" : "") + fmtKr2(vsLocal) : "—"}</div></div>
        </div>
      `;
    } catch {
      el.textContent = "Unable to load Fuel Log savings snapshot.";
    }
  }

  /* ==== OVERVIEW SUMMARY STRIP ==== */
  async function loadOverviewSummary() {
    try {
      const d = await api("/api/overview/summary");
      const fs = d.fuel_summary || {};
      const os = d.ownership_summary || {};
      const av = d.active_vehicle;
      document.getElementById("sidebarActiveVehicle").textContent = av ? av.name.slice(0, 16) : "—";
      document.getElementById("ovConsVal").textContent = fs.avg_consumption_l_per_10km != null ? `${fs.avg_consumption_l_per_10km.toFixed(2)} L/10km` : "—";
      document.getElementById("ovConsSub").textContent = fs.cost_per_mil_sek != null ? `${fs.cost_per_mil_sek.toFixed(2)} kr/mil · ${av ? av.name : "All"}` : "Log fill-ups with odometer";
      document.getElementById("ovOwnVal").textContent = fmtKr(os.month_cash_sek);
      document.getElementById("ovOwnSub").textContent = `YTD ${fmtKr(os.ytd_cash_sek)}${os.cost_per_mil_cash_sek != null ? ` · ${os.cost_per_mil_cash_sek.toFixed(1)} kr/mil` : ""}`;
      const up = Number(d.upcoming_count || 0);
      const ov = Number(d.overdue_count || 0);
      const badge = document.getElementById("sidebarAlertBadge");
      if (badge) {
        badge.textContent = String(up);
        badge.classList.toggle("hidden", up === 0);
      }
      document.getElementById("ovRemVal").textContent = ov > 0 ? `${ov} overdue` : up > 0 ? `${up} upcoming` : "All clear";
      document.getElementById("ovRemSub").textContent = d.next_item || "No pending vehicle items";
      if (ov > 0) {
        document.getElementById("ovRemVal").style.color = "var(--high)";
      } else if (up > 0) {
        document.getElementById("ovRemVal").style.color = "var(--mid)";
      } else {
        document.getElementById("ovRemVal").style.color = "var(--cheap)";
      }
    } catch (err) {
      // Quietly degrade if summary endpoint not ready
    }
  }

  /* ==== SHARED DATA HELPERS ==== */
  async function ensureCategoriesAndVehicles() {
    const [catsRes, vehRes] = await Promise.all([
      api("/api/ownership/categories"),
      api("/api/my-vehicles"),
    ]);
    ownState.categories = catsRes.categories || [];
    ownState.vehicles = (vehRes.vehicles || []).map((v) => ({
      id: v.id,
      name: v.nickname || `${v.make} ${v.model}`.trim(),
      year: v.year,
      ownership_type: v.ownership_type || "owned",
      is_active: v.is_active,
      latest_odometer_km: v.latest_odometer_km,
    }));
    populateVehicleAndCategorySelects();
  }

  function populateVehicleAndCategorySelects() {
    const vehOpts = `<option value="">All vehicles</option>` + ownState.vehicles.map((v) => `<option value="${v.id}">${esc(v.name)}${v.year ? ` (${v.year})` : ""}</option>`).join("");
    ["ownVehicleFilter", "expVehFilter", "logVehicleFilter"].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      const prev = el.value;
      el.innerHTML = vehOpts;
      if ([...el.options].some((o) => o.value === prev)) el.value = prev;
    });
    const catOpts = `<option value="all">All categories</option>` + ownState.categories.map((c) => `<option value="${esc(c.key)}">${esc(c.label)}</option>`).join("");
    ["ownCatFilter", "expCatFilter"].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      const prev = el.value;
      el.innerHTML = catOpts;
      if ([...el.options].some((o) => o.value === prev)) el.value = prev;
    });
  }

  function vehicleNameById(vid) {
    if (vid == null) return "All / Shared";
    const v = ownState.vehicles.find((x) => Number(x.id) === Number(vid));
    return v ? v.name : `Vehicle #${vid}`;
  }

  function categoryMeta(key) {
    return ownState.categories.find((c) => c.key === key) || { key, label: key, color: "#64748b", cost_type: "variable", subcategories: [] };
  }

  /* ==== OWNERSHIP COSTS TABS ==== */
  function switchOwnershipTab(tab, updateHash = true) {
    ownState.tab = tab;
    document.querySelectorAll("[data-own-tab]").forEach((b) => {
      const active = b.dataset.ownTab === tab;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    ["overview", "expenses", "maintenance", "insurance"].forEach((t) => {
      document.getElementById(`own-pane-${t}`)?.classList.toggle("active", t === tab);
    });
    if (updateHash) {
      history.replaceState(null, "", tab === "overview" ? "#ownership" : `#ownership/${tab}`);
    }
    loadOwnershipTab();
  }

  async function loadOwnershipTab() {
    await ensureCategoriesAndVehicles();
    if (ownState.tab === "overview") return loadOwnershipOverview();
    if (ownState.tab === "expenses") return loadExpenses();
    if (ownState.tab === "maintenance") return loadMaintenance();
    if (ownState.tab === "insurance") return loadInsurance();
  }

  /* ---- A. OWNERSHIP OVERVIEW ---- */
  async function loadOwnershipOverview() {
    const range = document.getElementById("ownRangeFilter")?.value || "rolling_12m";
    const isCustom = range === "custom";
    document.getElementById("ownStartDate")?.classList.toggle("hidden", !isCustom);
    document.getElementById("ownEndDate")?.classList.toggle("hidden", !isCustom);

    const params = new URLSearchParams({ range });
    const vid = document.getElementById("ownVehicleFilter")?.value;
    const cat = document.getElementById("ownCatFilter")?.value;
    const sd = document.getElementById("ownStartDate")?.value;
    const ed = document.getElementById("ownEndDate")?.value;
    if (vid) params.set("vehicle_id", vid);
    if (cat && cat !== "all") params.set("category", cat);
    if (isCustom && sd) params.set("start_date", sd);
    if (isCustom && ed) params.set("end_date", ed);

    let d;
    try {
      d = await api(`/api/ownership/overview?${params}`);
    } catch (err) {
      showToast(`Error: ${err.message}`);
      return;
    }

    const s = d.summary;
    const dist = d.distance;
    const perUnitCash = ownState.unit === "km" ? s.cost_per_km_cash_sek : s.cost_per_mil_cash_sek;
    const perUnitEcon = ownState.unit === "km" ? s.cost_per_km_economic_sek : s.cost_per_mil_economic_sek;
    const unitLbl = ownState.unit === "km" ? "kr/km" : "kr/mil";
    const basisBadge = dist.basis === "actual_odometer"
      ? `<span class="cost-pill cost-pill-actual">Actual odo</span>`
      : `<span class="cost-pill cost-pill-estimate">Est. mileage</span>`;

    document.getElementById("ownKpiGrid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-top"><span class="kpi-label">Operating Cash Expenses</span><span class="cost-pill cost-pill-actual">Actual</span></div>
        <div class="kpi-value">${fmtKr(s.actual_cash_expenses_sek)}</div>
        <div class="kpi-meta">${d.expense_count} entries · ${fmtKr(s.monthly_cash_sek)}/mo avg</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-top"><span class="kpi-label">Total Economic Cost</span><span class="cost-pill cost-pill-estimate">Incl. depr.</span></div>
        <div class="kpi-value">${fmtKr(s.total_economic_cost_sek)}</div>
        <div class="kpi-meta">Cash + ${fmtKr(s.depreciation_sek)} depreciation</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-top"><span class="kpi-label">Cost per ${ownState.unit}</span>${basisBadge}</div>
        <div class="kpi-value">${perUnitCash != null ? perUnitCash.toFixed(2) + " " + unitLbl : "—"}</div>
        <div class="kpi-meta">${perUnitEcon != null ? `Economic: ${perUnitEcon.toFixed(2)} ${unitLbl}` : "—"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-top"><span class="kpi-label">Est. Annual Total Cost</span><span class="cost-pill cost-pill-estimate">Forecast</span></div>
        <div class="kpi-value">${fmtKr(s.estimated_annual_economic_sek)}</div>
        <div class="kpi-meta">Cash run-rate ${fmtKr(s.estimated_annual_cash_sek)}/yr</div>
      </div>
    `;

    document.getElementById("ownDistanceNotice").innerHTML = `
      <strong>${esc(d.range.label)}</strong> (${d.range.start_date} → ${d.range.end_date}) · ${esc(dist.note)}
      ${s.loan_principal_excluded_sek > 0 ? ` · <em>${fmtKr(s.loan_principal_excluded_sek)} loan principal shown separately from operating and economic costs</em>` : ""}
    `;

    if (await ensureCharts()) {
      // Stacked monthly trend chart
      const canvas = document.getElementById("ownTrendChart");
      if (ownState.trendChart) ownState.trendChart.destroy();
      const trend = d.monthly_trend || [];
      ownState.trendChart = new Chart(canvas, {
        type: "bar",
        data: {
          labels: trend.map((m) => m.month),
          datasets: [
            { label: "Variable (incl. fuel)", data: trend.map((m) => m.variable_sek), backgroundColor: "#059669", stack: "s" },
            { label: "Fixed", data: trend.map((m) => m.fixed_sek), backgroundColor: "#2563eb", stack: "s" },
            { label: "Financing / Leasing", data: trend.map((m) => m.financing_sek), backgroundColor: "#d97706", stack: "s" },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          scales: {
            x: { stacked: true },
            y: { stacked: true, beginAtZero: true, title: { display: true, text: "SEK" } },
          },
          plugins: {
            tooltip: { mode: "index", intersect: false },
          },
        },
      });
    }

    // Category breakdown bars
    const cats = d.category_breakdown || [];
    document.getElementById("ownCatBreakdown").innerHTML = cats.length
      ? cats.map((c) => `
          <div class="metric-bar-row">
            <div class="metric-bar-head">
              <span class="metric-bar-label"><span class="metric-bar-dot" style="background:${esc(c.color)}"></span>${esc(c.label)} <span class="muted-sm">(${c.count})</span></span>
              <span style="font-variant-numeric:tabular-nums"><strong>${fmtKr(c.amount_sek)}</strong> <span class="muted-sm">${c.share_pct}%</span></span>
            </div>
            <div class="metric-bar-track"><div class="metric-bar-fill" style="width:${Math.min(100, c.share_pct)}%;background:${esc(c.color)}"></div></div>
          </div>
        `).join("")
      : `<div class="empty-state">No expenses recorded in this period. Log fuel or add an expense to populate your breakdown.</div>`;

    // Composition & depreciation
    const totCash = Math.max(1, s.actual_cash_expenses_sek);
    const depRows = (d.depreciation_details || []).map((dd) => {
      if (dd.available) {
        return `<div class="veh-ins-row"><span class="veh-ins-label">${esc(dd.name)} depreciation (${dd.owned_days}d owned)</span><span class="veh-ins-val">${fmtKr(dd.period_depreciation_sek)} <span class="muted-sm">(${fmtKr(dd.annual_depreciation_sek)}/yr)</span></span></div>`;
      }
      return `<div class="veh-ins-row"><span class="veh-ins-label">${esc(dd.name)} (${esc(dd.ownership_type)})</span><span class="muted-sm" style="max-width:60%;text-align:right">${esc(dd.reason)}</span></div>`;
    }).join("");
    document.getElementById("ownCompositionBody").innerHTML = `
      <div class="metric-bar-row">
        <div class="metric-bar-head"><span>Variable costs</span><strong>${fmtKr(s.variable_costs_sek)} (${Math.round((s.variable_costs_sek / totCash) * 100)}%)</strong></div>
        <div class="metric-bar-track"><div class="metric-bar-fill" style="width:${Math.min(100, (s.variable_costs_sek / totCash) * 100)}%;background:#059669"></div></div>
      </div>
      <div class="metric-bar-row">
        <div class="metric-bar-head"><span>Fixed costs</span><strong>${fmtKr(s.fixed_costs_sek)} (${Math.round((s.fixed_costs_sek / totCash) * 100)}%)</strong></div>
        <div class="metric-bar-track"><div class="metric-bar-fill" style="width:${Math.min(100, (s.fixed_costs_sek / totCash) * 100)}%;background:#2563eb"></div></div>
      </div>
      <div class="metric-bar-row">
        <div class="metric-bar-head"><span>Financing &amp; leasing</span><strong>${fmtKr(s.financing_costs_sek)} (${Math.round((s.financing_costs_sek / totCash) * 100)}%)</strong></div>
        <div class="metric-bar-track"><div class="metric-bar-fill" style="width:${Math.min(100, (s.financing_costs_sek / totCash) * 100)}%;background:#d97706"></div></div>
      </div>
      <div class="veh-ins-row"><span class="veh-ins-label">Committed recurring rules (annual)</span><span class="veh-ins-val">${fmtKr(s.recurring_annual_committed_sek)}/yr</span></div>
      ${depRows}
    `;

    // YoY comparison
    const yoy = d.yoy || {};
    const yoyPctTxt = yoy.ytd_change_pct != null ? `${yoy.ytd_change_pct > 0 ? "+" : ""}${yoy.ytd_change_pct}%` : "No prior year data";
    document.getElementById("ownYoyMeta").textContent = `${yoy.current_year} vs ${yoy.previous_year} YTD`;
    const maxY = Math.max(1, ...(yoy.by_year || []).map((y) => y.total_sek));
    document.getElementById("ownYoyBody").innerHTML = `
      <div class="veh-ins-row">
        <span class="veh-ins-label">YTD ${yoy.current_year}</span>
        <span class="veh-ins-val">${fmtKr(yoy.ytd_current_sek)}</span>
      </div>
      <div class="veh-ins-row">
        <span class="veh-ins-label">Same period ${yoy.previous_year}</span>
        <span class="veh-ins-val">${fmtKr(yoy.ytd_previous_sek)}</span>
      </div>
      <div class="veh-ins-row">
        <span class="veh-ins-label">YoY difference</span>
        <span class="veh-ins-val ${yoy.ytd_diff_sek > 0 ? "price-high" : yoy.ytd_diff_sek < 0 ? "price-cheap" : ""}">${yoy.ytd_diff_sek >= 0 ? "+" : ""}${fmtKr(yoy.ytd_diff_sek)} (${yoyPctTxt})</span>
      </div>
      ${(yoy.by_year || []).map((y) => `
        <div class="metric-bar-row">
          <div class="metric-bar-head"><span>${y.year} total</span><strong>${fmtKr(y.total_sek)}</strong></div>
          <div class="metric-bar-track"><div class="metric-bar-fill" style="width:${Math.min(100, (y.total_sek / maxY) * 100)}%"></div></div>
        </div>
      `).join("")}
    `;

    // Budgets
    const budgets = d.budgets || [];
    document.getElementById("ownBudgetsBody").innerHTML = budgets.length
      ? `<div class="metric-row-list">` + budgets.map((b) => {
          const barCls = b.status === "exceeded" ? "is-over" : b.status === "warning" ? "is-warn" : "";
          const badge = b.status === "exceeded" ? "cost-pill-overdue" : b.status === "warning" ? "cost-pill-upcoming" : "cost-pill-ok";
          return `
            <div class="metric-bar-row">
              <div class="metric-bar-head">
                <span class="metric-bar-label"><strong>${esc(b.category_label)}</strong> <span class="muted-sm">(${b.period})</span> <span class="cost-pill ${badge}">${b.used_pct}%</span></span>
                <span style="display:flex;align-items:center;gap:8px;font-variant-numeric:tabular-nums">
                  <span><strong>${fmtKr(b.actual_sek)}</strong> / ${fmtKr(b.budget_sek)}</span>
                  <button type="button" class="action-icon-btn danger" data-del-budget="${b.id}" title="Delete budget">✕</button>
                </span>
              </div>
              <div class="metric-bar-track"><div class="metric-bar-fill ${barCls}" style="width:${Math.min(100, b.used_pct)}%"></div></div>
            </div>
          `;
        }).join("") + `</div>`
      : `<div class="empty-state">No budgets set yet. Click <strong>+ Set budget</strong> to track monthly or annual spending targets.</div>`;

    document.querySelectorAll("[data-del-budget]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/ownership/budgets/${btn.dataset.delBudget}`, { method: "DELETE" });
        showToast("Budget removed");
        loadOwnershipOverview();
      });
    });

    document.getElementById("ownMethodologyBox").innerHTML = `
      <strong>Methodology &amp; Transparency Notes</strong>
      <ul>${(d.methodology_notes || []).map((n) => `<li>${esc(n)}</li>`).join("")}</ul>
    `;
  }

  /* ---- B. EXPENSES ---- */
  async function loadExpenses() {
    const params = new URLSearchParams({ sort: document.getElementById("expSort")?.value || "date_desc" });
    const vid = document.getElementById("expVehFilter")?.value;
    const cat = document.getElementById("expCatFilter")?.value;
    const q = document.getElementById("expSearch")?.value.trim();
    if (vid) params.set("vehicle_id", vid);
    if (cat && cat !== "all") params.set("category", cat);
    if (q) params.set("search", q);

    const d = await api(`/api/ownership/expenses?${params}`);
    ownState.expenses = d.expenses || [];
    document.getElementById("expCount").textContent = String(d.count || 0);
    document.getElementById("expTotalLabel").textContent = `Filtered total: ${fmtKr2(d.total_sek)}`;

    const tbody = document.getElementById("expRows");
    if (!ownState.expenses.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">No matching expenses. Click <strong>+ Add expense</strong> to record one.</td></tr>`;
      return;
    }

    tbody.innerHTML = ownState.expenses.map((e) => {
      const cm = categoryMeta(e.category);
      const srcBadge = e.source_type === "fuel_log"
        ? `<span class="badge-src-fuel_log">Fuel Log</span>`
        : e.source_type === "maintenance"
          ? `<span class="badge-src-maintenance">Service</span>`
          : e.is_recurring
            ? `<span class="badge-src-insurance">↻ ${esc(e.recurrence_freq || "rec")}</span>`
            : "";
      const receiptLink = e.has_receipt
        ? `<a class="action-icon-btn" href="./api/ownership/expenses/${e.id}/receipt" title="Download receipt" target="_blank" rel="noopener">📎</a>`
        : "";
      const actions = e.source_type === "fuel_log"
        ? `<button type="button" class="action-icon-btn" data-goto-log="1" title="Manage in Fuel Log">Log →</button>`
        : `
            ${receiptLink}
            <button type="button" class="action-icon-btn" data-edit-exp="${e.id}" title="Edit">✎</button>
            <button type="button" class="action-icon-btn danger" data-del-exp="${e.id}" title="Delete">✕</button>
          `;
      return `
        <tr>
          <td style="white-space:nowrap;font-variant-numeric:tabular-nums">${esc(e.expense_date)}</td>
          <td>
            <span class="cat-chip-inline"><span class="metric-bar-dot" style="background:${esc(cm.color)}"></span>${esc(cm.label)}</span>
            ${e.subcategory ? `<div class="src-meta">${esc(e.subcategory)}</div>` : ""}
          </td>
          <td>
            <strong>${esc(e.merchant || e.description || "—")}</strong>${srcBadge}
            ${e.merchant && e.description ? `<div class="src-meta">${esc(e.description)}</div>` : ""}
            ${e.is_loan_principal ? `<div class="src-meta" style="color:var(--mid)">Loan principal (excluded from TCO)</div>` : ""}
          </td>
          <td class="num">${e.odometer_km != null ? Number(e.odometer_km).toLocaleString("sv-SE") : "—"}</td>
          <td class="num"><strong>${fmtKr2(e.amount_sek)}</strong>${e.currency && e.currency !== "SEK" ? `<div class="src-meta">${e.amount} ${esc(e.currency)}</div>` : ""}</td>
          <td class="actions-col"><div class="row-actions">${actions}</div></td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll("[data-goto-log]").forEach((b) => b.addEventListener("click", () => switchView("log")));
    tbody.querySelectorAll("[data-edit-exp]").forEach((b) => {
      b.addEventListener("click", () => {
        const exp = ownState.expenses.find((x) => String(x.id) === b.dataset.editExp);
        if (exp) openExpenseModal(exp, () => { loadExpenses(); loadOverviewSummary(); });
      });
    });
    tbody.querySelectorAll("[data-del-exp]").forEach((b) => {
      b.addEventListener("click", async () => {
        if (!confirm("Delete this expense?")) return;
        try {
          await api(`/api/ownership/expenses/${b.dataset.delExp}`, { method: "DELETE" });
          showToast("Expense deleted");
          loadExpenses();
          loadOverviewSummary();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  function openExpenseModal(existing, onSaved) {
    const isEdit = !!existing;
    const vehOpts = ownState.vehicles.map((v) => `<option value="${v.id}" ${(existing?.vehicle_id === v.id || (!existing && v.is_active)) ? "selected" : ""}>${esc(v.name)}</option>`).join("");
    const catOpts = ownState.categories.filter((c) => c.key !== "fuel_charging" || isEdit).map((c) => `<option value="${esc(c.key)}" ${existing?.category === c.key ? "selected" : ""}>${esc(c.label)}</option>`).join("");
    const html = `
      <form id="expModalForm" class="form-stack">
        <details style="background:var(--surface-subtle);padding:8px 10px;border-radius:10px;border:1px solid var(--border)">
          <summary class="muted-sm" style="cursor:pointer;font-weight:600">Auto-fill from receipt text (local, free)</summary>
          <div style="display:flex;gap:6px;margin-top:8px;flex-wrap:wrap">
            <textarea id="emParseText" rows="2" placeholder="Paste receipt text (review extracted fields before saving)" style="flex:1;min-width:180px"></textarea>
            <button type="button" id="emParseBtn" class="btn btn-ghost btn-sm">Extract</button>
          </div>
          <div id="emParseStatus" class="muted-sm" style="margin-top:4px"></div>
        </details>
        <div class="two-col">
          <label class="field"><span>Date *</span><input type="date" id="emDate" required value="${esc(existing?.expense_date || todayIso())}" /></label>
          <label class="field"><span>Vehicle</span><select id="emVeh">${vehOpts || '<option value="">Default</option>'}</select></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Amount *</span><input type="number" id="emAmt" required step="0.01" min="0" value="${existing?.amount ?? ""}" placeholder="e.g. 499.00" /></label>
          <label class="field"><span>Currency</span>
            <select id="emCurr">
              ${["SEK", "EUR", "USD", "NOK", "DKK", "GBP"].map((c) => `<option ${existing?.currency === c ? "selected" : ""}>${c}</option>`).join("")}
            </select>
          </label>
        </div>
        <label class="field"><span>Settled amount (SEK, optional for foreign currency)</span>
          <input type="number" id="emSettled" min="0" max="500000000" step="0.01"
                 placeholder="Uses an approximate rate when blank"
                 value="${existing && existing.currency !== "SEK" ? existing.amount_sek : ""}" />
        </label>
        <div class="two-col">
          <label class="field"><span>Category *</span><select id="emCat">${catOpts}</select></label>
          <label class="field"><span>Subcategory</span><input type="text" id="emSubcat" list="emSubcatList" value="${esc(existing?.subcategory || "")}" placeholder="Optional" /><datalist id="emSubcatList"></datalist></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Merchant / Provider</span><input type="text" id="emMerchant" value="${esc(existing?.merchant || "")}" placeholder="e.g. Biltema, Mekonomen, If" /></label>
          <label class="field"><span>Odometer (km)</span><input type="number" id="emOdo" step="1" min="0" value="${existing?.odometer_km ?? ""}" placeholder="Optional" /></label>
        </div>
        <label class="field"><span>Description</span><input type="text" id="emDesc" value="${esc(existing?.description || "")}" placeholder="Short summary" /></label>
        <label class="field"><span>Notes</span><textarea id="emNotes" rows="2" placeholder="Optional notes">${esc(existing?.notes || "")}</textarea></label>
        <div class="two-col">
          <label class="checkbox-row"><input type="checkbox" id="emRecurring" ${existing?.is_recurring ? "checked" : ""} /><span>Recurring expense</span></label>
          <select id="emFreq" ${existing?.is_recurring ? "" : "disabled"}>
            <option value="monthly" ${existing?.recurrence_freq === "monthly" ? "selected" : ""}>Monthly</option>
            <option value="quarterly" ${existing?.recurrence_freq === "quarterly" ? "selected" : ""}>Quarterly</option>
            <option value="semi_annual" ${existing?.recurrence_freq === "semi_annual" ? "selected" : ""}>Semi-annual</option>
            <option value="annual" ${existing?.recurrence_freq === "annual" ? "selected" : ""}>Annual</option>
            <option value="weekly" ${existing?.recurrence_freq === "weekly" ? "selected" : ""}>Weekly</option>
          </select>
        </div>
        ${!isEdit ? `<label class="checkbox-row hidden" id="emCreateRuleRow"><input type="checkbox" id="emCreateRule" checked /><span>Auto-generate future occurrences (duplicate-safe)</span></label>` : ""}
        <label class="checkbox-row"><input type="checkbox" id="emPrincipal" ${existing?.is_loan_principal ? "checked" : ""} /><span>Loan principal repayment (excluded from economic TCO)</span></label>
        <label class="field"><span>Receipt attachment (JPEG/PNG/WebP/PDF, max 8 MB)</span>
          <input type="file" id="emReceipt" accept="image/jpeg,image/png,image/webp,application/pdf" />
        </label>
        <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:4px">
          <button type="button" class="btn btn-ghost btn-sm" id="emCancel">Cancel</button>
          <button type="submit" class="btn btn-primary btn-sm">${isEdit ? "Save changes" : "Save expense"}</button>
        </div>
      </form>
    `;

    openOwnModal(isEdit ? "Edit Expense" : "Log Vehicle Expense", html, (body) => {
      const catSel = body.querySelector("#emCat");
      const syncSubcats = () => {
        const cm = categoryMeta(catSel.value);
        body.querySelector("#emSubcatList").innerHTML = (cm.subcategories || []).map((s) => `<option value="${esc(s)}">`).join("");
      };
      catSel.addEventListener("change", syncSubcats);
      syncSubcats();

      const recChk = body.querySelector("#emRecurring");
      recChk.addEventListener("change", () => {
        body.querySelector("#emFreq").disabled = !recChk.checked;
        body.querySelector("#emCreateRuleRow")?.classList.toggle("hidden", !recChk.checked);
      });

      body.querySelector("#emParseBtn").addEventListener("click", async () => {
        const text = body.querySelector("#emParseText").value.trim();
        if (text.length < 3) return;
        const status = body.querySelector("#emParseStatus");
        try {
          const r = await api("/api/ownership/expenses/parse-receipt", { method: "POST", body: JSON.stringify({ text }) });
          if (r.expense_date) body.querySelector("#emDate").value = r.expense_date;
          if (r.amount != null) body.querySelector("#emAmt").value = r.amount;
          if (r.category) { catSel.value = r.category; syncSubcats(); }
          if (r.merchant) body.querySelector("#emMerchant").value = r.merchant;
          if (r.odometer_km != null) body.querySelector("#emOdo").value = r.odometer_km;
          status.textContent = "Extracted — please verify all fields before saving.";
          status.style.color = "var(--accent)";
        } catch (err) {
          status.textContent = err.message;
          status.style.color = "var(--high)";
        }
      });

      body.querySelector("#emCancel").addEventListener("click", closeOwnModal);
      body.querySelector("#expModalForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const odoRaw = body.querySelector("#emOdo").value.trim();
        const payload = {
          vehicle_id: body.querySelector("#emVeh").value ? Number(body.querySelector("#emVeh").value) : null,
          expense_date: body.querySelector("#emDate").value,
          amount: Number(body.querySelector("#emAmt").value),
          currency: body.querySelector("#emCurr").value,
          category: catSel.value,
          subcategory: body.querySelector("#emSubcat").value.trim(),
          merchant: body.querySelector("#emMerchant").value.trim(),
          description: body.querySelector("#emDesc").value.trim(),
          notes: body.querySelector("#emNotes").value.trim(),
          odometer_km: odoRaw === "" ? null : Number(odoRaw),
          is_recurring: recChk.checked,
          recurrence_freq: recChk.checked ? body.querySelector("#emFreq").value : null,
          is_loan_principal: body.querySelector("#emPrincipal").checked,
        };
        const settled = body.querySelector("#emSettled").value;
        if (settled !== "") payload.amount_sek = Number(settled);
        if (!isEdit && recChk.checked) {
          payload.create_recurring_rule = !!body.querySelector("#emCreateRule")?.checked;
        }
        try {
          let expId;
          if (isEdit) {
            const res = await api(`/api/ownership/expenses/${existing.id}`, { method: "PATCH", body: JSON.stringify(payload) });
            expId = res.id;
          } else {
            const res = await api("/api/ownership/expenses", { method: "POST", body: JSON.stringify(payload) });
            expId = res.expense.id;
          }
          const rFile = body.querySelector("#emReceipt").files?.[0];
          if (rFile && expId) {
            const fd = new FormData();
            fd.append("file", rFile);
            const up = await fetch(`./api/ownership/expenses/${expId}/receipt`, { method: "POST", body: fd });
            if (!up.ok) {
              const j = await up.json().catch(() => ({}));
              showToast(`Expense saved, receipt failed: ${j.detail || up.status}`);
            }
          }
          showToast(isEdit ? "Expense updated" : "Expense saved");
          closeOwnModal();
          if (typeof onSaved === "function") onSaved();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  async function openCategoriesModal() {
    await ensureCategoriesAndVehicles();
    const custom = ownState.categories.filter((c) => c.is_custom);
    const html = `
      <form id="catForm" class="form-stack">
        <div class="two-col">
          <label class="field"><span>Category label *</span><input type="text" id="cfLabel" required placeholder="e.g. Track Days" /></label>
          <label class="field"><span>Cost type</span>
            <select id="cfType"><option value="variable">Variable</option><option value="fixed">Fixed</option><option value="financing">Financing</option></select>
          </label>
        </div>
        <button type="submit" class="btn btn-primary btn-sm">Add custom category</button>
      </form>
      <div style="margin-top:10px;font-weight:600;font-size:12.5px">Custom Categories</div>
      <div class="item-card-list" id="customCatList">
        ${custom.length ? custom.map((c) => `<div class="alert-item"><span><strong>${esc(c.label)}</strong> <span class="muted-sm">(${c.cost_type})</span></span><button type="button" class="action-icon-btn danger" data-del-cat="${esc(c.key)}">Delete</button></div>`).join("") : `<div class="empty-state">No custom categories yet.</div>`}
      </div>
    `;
    openOwnModal("Manage Expense Categories", html, (body) => {
      body.querySelector("#catForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const label = body.querySelector("#cfLabel").value.trim();
        const key = label.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
        try {
          await api("/api/ownership/categories", {
            method: "POST",
            body: JSON.stringify({ key, label, cost_type: body.querySelector("#cfType").value, color: "#0d9488" }),
          });
          showToast("Category added");
          closeOwnModal();
          await ensureCategoriesAndVehicles();
          loadExpenses();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
      body.querySelectorAll("[data-del-cat]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await api(`/api/ownership/categories/${btn.dataset.delCat}`, { method: "DELETE" });
          showToast("Category deleted");
          openCategoriesModal();
        });
      });
    });
  }

  async function openRecurringModal() {
    const res = await api("/api/ownership/recurring");
    const rules = res.rules || [];
    const html = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px">
        <span class="muted-sm">Automatically generated with duplicate protection.</span>
        <button type="button" class="btn btn-primary btn-sm" id="recGenBtn">Generate due now</button>
      </div>
      <div class="item-card-list">
        ${rules.length ? rules.map((r) => `
          <div class="item-card">
            <div class="item-card-top">
              <div><strong>${esc(r.merchant || r.description || categoryMeta(r.category).label)}</strong> <span class="muted-sm">(${r.recurrence_freq})</span></div>
              <strong>${fmtKr2(r.amount_sek)}</strong>
            </div>
            <div class="item-card-meta"><span>Next due: ${esc(r.next_due_date)}</span><span>Category: ${esc(categoryMeta(r.category).label)}</span></div>
            <div class="item-card-actions">
              <button type="button" class="action-icon-btn danger" data-del-rec="${r.id}">Delete rule</button>
            </div>
          </div>
        `).join("") : `<div class="empty-state">No recurring rules yet. Check "Recurring expense" when adding an expense to create one automatically.</div>`}
      </div>
    `;
    openOwnModal("Recurring Expense Rules", html, (body) => {
      body.querySelector("#recGenBtn").addEventListener("click", async () => {
        const g = await api("/api/ownership/recurring/generate", { method: "POST" });
        showToast(`Generated ${g.generated} due expense(s)`);
        loadExpenses();
      });
      body.querySelectorAll("[data-del-rec]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await api(`/api/ownership/recurring/${btn.dataset.delRec}`, { method: "DELETE" });
          showToast("Rule deleted");
          openRecurringModal();
        });
      });
    });
  }

  function openBudgetModal() {
    const catOpts = `<option value="all">All Categories (total)</option>` + ownState.categories.map((c) => `<option value="${esc(c.key)}">${esc(c.label)}</option>`).join("");
    const html = `
      <form id="budgetForm" class="form-stack">
        <label class="field"><span>Category</span><select id="bfCat">${catOpts}</select></label>
        <div class="two-col">
          <label class="field"><span>Period</span><select id="bfPeriod"><option value="monthly">Monthly</option><option value="annual">Annual</option></select></label>
          <label class="field"><span>Budget Limit (SEK) *</span><input type="number" id="bfAmt" required min="1" step="50" placeholder="3000" /></label>
        </div>
        <button type="submit" class="btn btn-primary btn-sm">Save budget</button>
      </form>
    `;
    openOwnModal("Set Expense Budget", html, (body) => {
      body.querySelector("#budgetForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api("/api/ownership/budgets", {
            method: "POST",
            body: JSON.stringify({
              vehicle_id: document.getElementById("ownVehicleFilter")?.value ? Number(document.getElementById("ownVehicleFilter").value) : null,
              category: body.querySelector("#bfCat").value,
              period: body.querySelector("#bfPeriod").value,
              amount_sek: Number(body.querySelector("#bfAmt").value),
            }),
          });
          showToast("Budget saved");
          closeOwnModal();
          loadOwnershipOverview();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  /* ---- C. SERVICE & MAINTENANCE ---- */
  async function loadMaintenance() {
    const d = await api("/api/ownership/maintenance");
    ownState.maintData = d;
    const sum = d.summary || {};
    document.getElementById("maintKpiGrid").innerHTML = `
      <div class="kpi-card"><div class="kpi-label">Service Records</div><div class="kpi-value">${sum.record_count || 0}</div><div class="kpi-meta">Workshop, DIY, tyres &amp; inspection</div></div>
      <div class="kpi-card"><div class="kpi-label">Total Maintenance Spend</div><div class="kpi-value">${fmtKr(sum.total_cost_sek)}</div><div class="kpi-meta">Synced to Expenses (no duplicates)</div></div>
      <div class="kpi-card"><div class="kpi-label">Overdue Tasks</div><div class="kpi-value ${sum.overdue_tasks > 0 ? "price-high" : ""}">${sum.overdue_tasks || 0}</div><div class="kpi-meta">Action needed</div></div>
      <div class="kpi-card"><div class="kpi-label">Due Soon</div><div class="kpi-value ${sum.due_soon_tasks > 0 ? "" : "price-cheap"}">${sum.due_soon_tasks || 0}</div><div class="kpi-meta">≤ 30 days or ≤ 1,500 km</div></div>
    `;

    const tasks = d.tasks || [];
    document.getElementById("maintTasksList").innerHTML = tasks.length
      ? tasks.map((t) => {
          const stCls = t.status === "overdue" ? "is-overdue" : t.status === "due_soon" ? "is-upcoming" : "";
          const badge = t.status === "overdue" ? "cost-pill-overdue" : t.status === "due_soon" ? "cost-pill-upcoming" : "cost-pill-ok";
          const fillCls = t.status === "overdue" ? "is-over" : t.status === "due_soon" ? "is-warn" : "";
          return `
            <div class="item-card ${stCls}">
              <div class="item-card-top">
                <div class="item-card-title">${esc(t.title)}</div>
                <span class="cost-pill ${badge}">${esc(t.status.replace("_", " "))}</span>
              </div>
              <div class="item-card-meta">
                <span>${esc(vehicleNameById(t.vehicle_id))}</span>
                ${t.computed_next_date ? `<span>Due: ${esc(t.computed_next_date)} (${t.days_remaining}d)</span>` : ""}
                ${t.computed_next_odometer_km != null ? `<span>Odo: ${Number(t.computed_next_odometer_km).toLocaleString("sv-SE")} km${t.km_remaining != null ? ` (${t.km_remaining} km left)` : ""}</span>` : ""}
              </div>
              ${t.progress_pct != null ? `<div class="metric-bar-track"><div class="metric-bar-fill ${fillCls}" style="width:${Math.min(100, t.progress_pct)}%"></div></div>` : ""}
              <div class="item-card-actions">
                <button type="button" class="btn btn-primary btn-sm" data-complete-task="${t.id}">Mark done</button>
                <button type="button" class="action-icon-btn danger" data-del-task="${t.id}">Delete</button>
              </div>
            </div>
          `;
        }).join("")
      : `<div class="empty-state">No maintenance intervals defined yet. Add oil changes, seasonal tyre swaps, or inspections.</div>`;

    const records = d.records || [];
    document.getElementById("maintRecordsList").innerHTML = records.length
      ? records.map((r) => `
          <div class="item-card">
            <div class="item-card-top">
              <div>
                <div class="item-card-title">${esc(r.title)}</div>
                <div class="muted-sm">${esc(REC_TYPE_LABELS[r.record_type] || r.record_type)} · ${esc(r.provider || "—")}</div>
              </div>
              <strong>${r.cost_sek != null ? fmtKr2(r.cost_sek) : "—"}</strong>
            </div>
            <div class="item-card-meta">
              <span>${esc(r.service_date)}</span>
              ${r.odometer_km != null ? `<span>${Number(r.odometer_km).toLocaleString("sv-SE")} km</span>` : ""}
              ${r.expense_id ? `<span class="cost-pill cost-pill-linked">Linked to Expense #${r.expense_id}</span>` : ""}
            </div>
            ${r.notes ? `<div class="muted-sm">${esc(r.notes)}</div>` : ""}
            <div class="item-card-actions">
              <button type="button" class="action-icon-btn danger" data-del-rec="${r.id}">Delete</button>
            </div>
          </div>
        `).join("")
      : `<div class="empty-state">No service history logged yet. Click <strong>+ Log service</strong> to record workshop visits, DIY repairs, or tyre changes.</div>`;

    document.querySelectorAll("[data-complete-task]").forEach((b) => {
      b.addEventListener("click", () => {
        const task = tasks.find((x) => String(x.id) === b.dataset.completeTask);
        if (task) openCompleteTaskModal(task);
      });
    });
    document.querySelectorAll("[data-del-task]").forEach((b) => {
      b.addEventListener("click", async () => {
        if (!confirm("Delete maintenance interval?")) return;
        await api(`/api/ownership/maintenance/tasks/${b.dataset.delTask}`, { method: "DELETE" });
        loadMaintenance();
      });
    });
    document.querySelectorAll("[data-del-rec]").forEach((b) => {
      b.addEventListener("click", async () => {
        if (!confirm("Delete service record and its linked expense?")) return;
        await api(`/api/ownership/maintenance/${b.dataset.delRec}`, { method: "DELETE" });
        loadMaintenance();
        loadOverviewSummary();
      });
    });
  }

  function openMaintenanceRecordModal() {
    const vehOpts = ownState.vehicles.map((v) => `<option value="${v.id}" ${v.is_active ? "selected" : ""}>${esc(v.name)}</option>`).join("");
    const html = `
      <form id="maintRecForm" class="form-stack">
        <div class="two-col">
          <label class="field"><span>Date *</span><input type="date" id="mrDate" required value="${todayIso()}" /></label>
          <label class="field"><span>Vehicle</span><select id="mrVeh">${vehOpts}</select></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Type</span>
            <select id="mrType">
              ${Object.entries(REC_TYPE_LABELS).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}
            </select>
          </label>
          <label class="field"><span>Status</span><select id="mrStatus"><option value="completed">Completed</option><option value="scheduled">Scheduled</option></select></label>
        </div>
        <label class="field"><span>Title *</span><input type="text" id="mrTitle" required placeholder="e.g. Annual service + oil & filter" /></label>
        <div class="two-col">
          <label class="field"><span>Workshop / Provider</span><input type="text" id="mrProvider" placeholder="e.g. Mekonomen, DIY" /></label>
          <label class="field"><span>Odometer (km)</span><input type="number" id="mrOdo" step="1" min="0" /></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Total Cost (SEK)</span><input type="number" id="mrCost" step="0.01" min="0" placeholder="Auto-synced to Expenses" /></label>
          <label class="field"><span>Next Due Date</span><input type="date" id="mrNextDate" /></label>
        </div>
        <label class="field"><span>Notes</span><textarea id="mrNotes" rows="2"></textarea></label>
        <label class="checkbox-row"><input type="checkbox" id="mrSyncExp" checked /><span>Link cost to Expenses automatically (single source of truth)</span></label>
        <div style="display:flex;gap:8px;justify-content:flex-end">
          <button type="button" class="btn btn-ghost btn-sm" id="mrCancel">Cancel</button>
          <button type="submit" class="btn btn-primary btn-sm">Save record</button>
        </div>
      </form>
    `;
    openOwnModal("Log Service & Maintenance", html, (body) => {
      body.querySelector("#mrCancel").addEventListener("click", closeOwnModal);
      body.querySelector("#maintRecForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const odo = body.querySelector("#mrOdo").value.trim();
        const cost = body.querySelector("#mrCost").value.trim();
        try {
          await api("/api/ownership/maintenance", {
            method: "POST",
            body: JSON.stringify({
              vehicle_id: body.querySelector("#mrVeh").value ? Number(body.querySelector("#mrVeh").value) : null,
              service_date: body.querySelector("#mrDate").value,
              record_type: body.querySelector("#mrType").value,
              status: body.querySelector("#mrStatus").value,
              title: body.querySelector("#mrTitle").value.trim(),
              provider: body.querySelector("#mrProvider").value.trim(),
              odometer_km: odo === "" ? null : Number(odo),
              cost_sek: cost === "" ? null : Number(cost),
              next_service_date: body.querySelector("#mrNextDate").value || null,
              notes: body.querySelector("#mrNotes").value.trim(),
              sync_expense: body.querySelector("#mrSyncExp").checked,
            }),
          });
          showToast("Service record saved");
          closeOwnModal();
          loadMaintenance();
          loadOverviewSummary();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  function openMaintenanceTaskModal() {
    const vehOpts = ownState.vehicles.map((v) => `<option value="${v.id}" ${v.is_active ? "selected" : ""}>${esc(v.name)}</option>`).join("");
    const html = `
      <form id="mtForm" class="form-stack">
        <div class="two-col">
          <label class="field"><span>Task Title *</span><input type="text" id="mtTitle" required placeholder="e.g. Oil & filter change" /></label>
          <label class="field"><span>Vehicle</span><select id="mtVeh">${vehOpts}</select></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Interval (months)</span><input type="number" id="mtMonths" min="1" max="120" placeholder="12" /></label>
          <label class="field"><span>Interval (km)</span><input type="number" id="mtKm" min="500" step="500" placeholder="15000" /></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Last completed date</span><input type="date" id="mtLastDate" /></label>
          <label class="field"><span>Last completed odo (km)</span><input type="number" id="mtLastOdo" min="0" /></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Next due date (override)</span><input type="date" id="mtNextDate" /></label>
          <label class="field"><span>Est. cost (SEK)</span><input type="number" id="mtEst" min="0" step="100" /></label>
        </div>
        <div style="display:flex;gap:8px;justify-content:flex-end">
          <button type="button" class="btn btn-ghost btn-sm" id="mtCancel">Cancel</button>
          <button type="submit" class="btn btn-primary btn-sm">Save interval</button>
        </div>
      </form>
    `;
    openOwnModal("Add Maintenance Interval", html, (body) => {
      body.querySelector("#mtCancel").addEventListener("click", closeOwnModal);
      body.querySelector("#mtForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const num = (id) => { const v = body.querySelector(id).value.trim(); return v === "" ? null : Number(v); };
        try {
          await api("/api/ownership/maintenance/tasks", {
            method: "POST",
            body: JSON.stringify({
              vehicle_id: body.querySelector("#mtVeh").value ? Number(body.querySelector("#mtVeh").value) : null,
              title: body.querySelector("#mtTitle").value.trim(),
              interval_months: num("#mtMonths"),
              interval_km: num("#mtKm"),
              last_completed_date: body.querySelector("#mtLastDate").value || null,
              last_completed_odometer_km: num("#mtLastOdo"),
              next_due_date: body.querySelector("#mtNextDate").value || null,
              estimated_cost_sek: num("#mtEst"),
            }),
          });
          showToast("Interval added");
          closeOwnModal();
          loadMaintenance();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  function openCompleteTaskModal(task) {
    const html = `
      <form id="ctForm" class="form-stack">
        <div class="muted-sm">Completing <strong>${esc(task.title)}</strong> advances its next due date/mileage and optionally records a single linked expense.</div>
        <div class="two-col">
          <label class="field"><span>Completed date *</span><input type="date" id="ctDate" required value="${todayIso()}" /></label>
          <label class="field"><span>Odometer (km)</span><input type="number" id="ctOdo" min="0" value="${task.current_odometer_km ?? ""}" /></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Cost (SEK)</span><input type="number" id="ctCost" step="0.01" min="0" value="${task.estimated_cost_sek ?? ""}" /></label>
          <label class="field"><span>Provider / Workshop</span><input type="text" id="ctProv" placeholder="Workshop or DIY" /></label>
        </div>
        <label class="field"><span>Notes</span><input type="text" id="ctNotes" /></label>
        <div style="display:flex;gap:8px;justify-content:flex-end">
          <button type="button" class="btn btn-ghost btn-sm" id="ctCancel">Cancel</button>
          <button type="submit" class="btn btn-primary btn-sm">Complete &amp; advance</button>
        </div>
      </form>
    `;
    openOwnModal("Complete Maintenance Task", html, (body) => {
      body.querySelector("#ctCancel").addEventListener("click", closeOwnModal);
      body.querySelector("#ctForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const odo = body.querySelector("#ctOdo").value.trim();
        const cost = body.querySelector("#ctCost").value.trim();
        try {
          await api(`/api/ownership/maintenance/tasks/${task.id}/complete`, {
            method: "POST",
            body: JSON.stringify({
              service_date: body.querySelector("#ctDate").value,
              odometer_km: odo === "" ? null : Number(odo),
              cost_sek: cost === "" ? null : Number(cost),
              provider: body.querySelector("#ctProv").value.trim(),
              notes: body.querySelector("#ctNotes").value.trim(),
            }),
          });
          showToast("Task marked completed");
          closeOwnModal();
          loadMaintenance();
          loadOverviewSummary();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  /* ---- D. INSURANCE & BENCHMARKS ---- */
  async function loadInsurance() {
    const d = await api("/api/ownership/insurance");
    ownState.insData = d;
    const ap = d.active_policy;

    document.getElementById("insActiveBody").innerHTML = ap
      ? `
        <div style="display:flex;flex-direction:column;gap:8px">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <div><strong style="font-size:16px">${esc(ap.provider)}</strong> <span class="cost-pill cost-pill-actual">${esc(COV_LABELS[ap.coverage_type] || ap.coverage_type)}</span></div>
            <button type="button" class="btn btn-ghost btn-sm" id="insLogPayBtn">Log payment</button>
          </div>
          <div class="veh-specs-grid" style="grid-template-columns:repeat(2,minmax(0,1fr));margin-top:4px">
            <div class="spec-item"><div class="k">Monthly / Annual</div><div class="v">${fmtKr(ap.monthly_premium_sek)} / ${fmtKr(ap.annual_premium_sek)}</div></div>
            <div class="spec-item"><div class="k">Cost per mil / km</div><div class="v">${ap.cost_per_mil_sek != null ? `${ap.cost_per_mil_sek.toFixed(2)} kr/mil` : "—"} ${ap.cost_per_km_sek != null ? `(${ap.cost_per_km_sek.toFixed(2)}/km)` : ""}</div></div>
            <div class="spec-item"><div class="k">Deductible</div><div class="v">${ap.deductible_sek != null ? fmtKr(ap.deductible_sek) : "—"}</div></div>
            <div class="spec-item"><div class="k">Renewal date</div><div class="v">${ap.renewal_date ? `${esc(ap.renewal_date)} (${ap.days_to_renewal}d)` : "—"}</div></div>
          </div>
        </div>
      `
      : `<div class="empty-state">No active insurance policy recorded yet. Click <strong>+ Add policy</strong> to track premiums, renewal reminders &amp; cost/mil.</div>`;

    document.getElementById("insLogPayBtn")?.addEventListener("click", () => {
      if (ap) openLogInsPaymentModal(ap);
    });

    document.getElementById("insCompareLinks").innerHTML = (d.comparison_services || []).map((c) => `
      <a class="comp-link-card" href="${safeUrl(c.url)}" target="_blank" rel="noopener noreferrer">
        <div class="comp-link-title"><span>${esc(c.name)}</span><span>↗</span></div>
        <div class="comp-link-desc">${esc(c.description)}</div>
      </a>
    `).join("");

    const policies = d.policies || [];
    document.getElementById("insHistoryRows").innerHTML = policies.length
      ? policies.map((p) => `
          <tr>
            <td><strong>${esc(p.provider)}</strong><div class="src-meta">${esc(p.vehicle_name)}</div></td>
            <td>${esc(COV_LABELS[p.coverage_type] || p.coverage_type)}</td>
            <td style="white-space:nowrap">${esc(p.start_date)}${p.renewal_date ? ` → ${esc(p.renewal_date)}` : ""}</td>
            <td class="num">${fmtKr(p.annual_premium_sek)}</td>
            <td class="num">${p.deductible_sek != null ? fmtKr(p.deductible_sek) : "—"}</td>
            <td>${p.is_active ? `<span class="cost-pill cost-pill-ok">Active</span>` : `<span class="cost-pill cost-pill-variable">History</span>`}</td>
            <td class="actions-col"><button type="button" class="action-icon-btn danger" data-del-pol="${p.id}">✕</button></td>
          </tr>
        `).join("")
      : `<tr><td colspan="7" class="empty-cell">No policies saved yet.</td></tr>`;

    document.querySelectorAll("[data-del-pol]").forEach((b) => {
      b.addEventListener("click", async () => {
        if (!confirm("Delete insurance policy?")) return;
        await api(`/api/ownership/insurance/${b.dataset.delPol}`, { method: "DELETE" });
        loadInsurance();
      });
    });

    document.getElementById("insBenchDisclaimer").textContent = d.benchmarks_meta?.disclaimer || "";
    document.getElementById("insBenchMeta").textContent = `Last reviewed ${d.benchmarks_meta?.last_reviewed || "—"} · Verified published averages only (no invented pricing coefficients)`;
    renderInsuranceBenchmarks();
  }

  function renderInsuranceBenchmarks() {
    const cov = document.getElementById("insBenchFilter")?.value || "all";
    const items = (ownState.insData?.benchmarks || []).filter((b) => cov === "all" || b.coverage === cov);
    document.getElementById("insBenchRows").innerHTML = items.map((b) => `
      <tr>
        <td><a href="${safeUrl(b.source_url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);font-weight:600;text-decoration:none">${esc(b.source)} ↗</a></td>
        <td><strong>${esc(b.region)}</strong><div class="src-meta">${esc(b.vehicle_segment)}</div></td>
        <td>${esc(b.coverage_label)}</td>
        <td class="num">${fmtKr(b.avg_monthly_sek)}</td>
        <td class="num"><strong>${fmtKr(b.avg_annual_sek)}</strong></td>
        <td><span class="src-meta"><strong>${esc(b.published_period)}</strong> · ${esc(b.sample_note || "")}</span></td>
      </tr>
    `).join("");
  }

  function openInsurancePolicyModal() {
    const vehOpts = ownState.vehicles.map((v) => `<option value="${v.id}" ${v.is_active ? "selected" : ""}>${esc(v.name)}</option>`).join("");
    const html = `
      <form id="insForm" class="form-stack">
        <div class="two-col">
          <label class="field"><span>Provider *</span><input type="text" id="ipProv" required placeholder="e.g. If, Folksam, Hedvig" /></label>
          <label class="field"><span>Vehicle</span><select id="ipVeh">${vehOpts}</select></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Coverage</span>
            <select id="ipCov">
              <option value="comprehensive">Comprehensive (Helförsäkring)</option>
              <option value="partial">Partial (Halvförsäkring)</option>
              <option value="traffic">Traffic (Trafikförsäkring)</option>
            </select>
          </label>
          <label class="field"><span>Annual insured (km)</span><input type="number" id="ipKm" step="1000" min="1000" value="15000" /></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Monthly premium (SEK)</span><input type="number" id="ipMo" step="1" min="0" placeholder="Auto-calculates annual" /></label>
          <label class="field"><span>Annual premium (SEK)</span><input type="number" id="ipYr" step="1" min="0" placeholder="Auto-calculates monthly" /></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Deductible (SEK)</span><input type="number" id="ipDed" step="500" min="0" placeholder="e.g. 3000" /></label>
          <label class="field"><span>Policy number</span><input type="text" id="ipNum" placeholder="Optional" /></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Start date *</span><input type="date" id="ipStart" required value="${todayIso()}" /></label>
          <label class="field"><span>Renewal date</span><input type="date" id="ipRenew" /></label>
        </div>
        <label class="field"><span>Notes</span><input type="text" id="ipNotes" /></label>
        <div style="display:flex;gap:8px;justify-content:flex-end">
          <button type="button" class="btn btn-ghost btn-sm" id="ipCancel">Cancel</button>
          <button type="submit" class="btn btn-primary btn-sm">Save policy</button>
        </div>
      </form>
    `;
    openOwnModal("Add Insurance Policy", html, (body) => {
      body.querySelector("#ipCancel").addEventListener("click", closeOwnModal);
      body.querySelector("#insForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const num = (id) => { const v = body.querySelector(id).value.trim(); return v === "" ? null : Number(v); };
        try {
          await api("/api/ownership/insurance", {
            method: "POST",
            body: JSON.stringify({
              vehicle_id: body.querySelector("#ipVeh").value ? Number(body.querySelector("#ipVeh").value) : null,
              provider: body.querySelector("#ipProv").value.trim(),
              policy_number: body.querySelector("#ipNum").value.trim(),
              coverage_type: body.querySelector("#ipCov").value,
              monthly_premium_sek: num("#ipMo"),
              annual_premium_sek: num("#ipYr"),
              annual_insured_km: num("#ipKm"),
              deductible_sek: num("#ipDed"),
              start_date: body.querySelector("#ipStart").value,
              renewal_date: body.querySelector("#ipRenew").value || null,
              notes: body.querySelector("#ipNotes").value.trim(),
              is_active: true,
            }),
          });
          showToast("Insurance policy saved & renewal reminder created");
          closeOwnModal();
          loadInsurance();
          loadOverviewSummary();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  function openLogInsPaymentModal(policy) {
    const html = `
      <form id="ipPayForm" class="form-stack">
        <div class="two-col">
          <label class="field"><span>Payment date *</span><input type="date" id="payDate" required value="${todayIso()}" /></label>
          <label class="field"><span>Amount (SEK) *</span><input type="number" id="payAmt" required step="0.01" min="1" value="${policy.monthly_premium_sek ?? ""}" /></label>
        </div>
        <label class="field"><span>Label</span><input type="text" id="payLbl" value="Monthly premium" /></label>
        <div style="display:flex;gap:8px;justify-content:flex-end">
          <button type="button" class="btn btn-ghost btn-sm" id="payCancel">Cancel</button>
          <button type="submit" class="btn btn-primary btn-sm">Log to Expenses</button>
        </div>
      </form>
    `;
    openOwnModal(`Log Payment — ${policy.provider}`, html, (body) => {
      body.querySelector("#payCancel").addEventListener("click", closeOwnModal);
      body.querySelector("#ipPayForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api(`/api/ownership/insurance/${policy.id}/log-payment`, {
            method: "POST",
            body: JSON.stringify({
              expense_date: body.querySelector("#payDate").value,
              amount_sek: Number(body.querySelector("#payAmt").value),
              period_label: body.querySelector("#payLbl").value.trim(),
            }),
          });
          showToast("Insurance payment logged to Expenses");
          closeOwnModal();
          loadOverviewSummary();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  /* ==== UNIFIED REMINDERS ==== */
  async function loadRemindersSection() {
    await ensureCategoriesAndVehicles();
    const d = await api("/api/reminders");
    ownState.remData = d;
    const c = d.counts || {};
    document.getElementById("remCountsLabel").textContent =
      `${c.overdue || 0} overdue · ${c.upcoming || 0} upcoming · ${c.active || 0} active · ${c.completed || 0} completed`;

    const blocks = [];
    // Budget warnings
    (d.budget_alerts || []).forEach((b) => {
      blocks.push(`
        <div class="item-card ${b.status === "exceeded" ? "is-overdue" : "is-upcoming"}">
          <div class="item-card-top">
            <div class="item-card-title">Budget ${esc(b.status)}: ${esc(b.category_label)} (${b.period})</div>
            <span class="cost-pill ${b.status === "exceeded" ? "cost-pill-overdue" : "cost-pill-upcoming"}">${b.used_pct}% used</span>
          </div>
          <div class="item-card-meta"><span>${fmtKr(b.actual_sek)} of ${fmtKr(b.budget_sek)}</span></div>
        </div>
      `);
    });
    // Due maintenance tasks
    (d.maintenance_alerts || []).forEach((t) => {
      blocks.push(`
        <div class="item-card ${t.status === "overdue" ? "is-overdue" : "is-upcoming"}">
          <div class="item-card-top">
            <div class="item-card-title">Maintenance: ${esc(t.title)}</div>
            <span class="cost-pill ${t.status === "overdue" ? "cost-pill-overdue" : "cost-pill-upcoming"}">${esc(t.status.replace("_", " "))}</span>
          </div>
          <div class="item-card-meta">
            ${t.computed_next_date ? `<span>Due ${esc(t.computed_next_date)} (${t.days_remaining}d)</span>` : ""}
            ${t.km_remaining != null ? `<span>${t.km_remaining} km remaining</span>` : ""}
          </div>
        </div>
      `);
    });
    // Explicit reminders
    (d.reminders || []).forEach((r) => {
      const cls = r.computed_state === "overdue" ? "is-overdue" : r.computed_state === "upcoming" ? "is-upcoming" : "";
      const pill = r.computed_state === "overdue" ? "cost-pill-overdue" : r.computed_state === "upcoming" ? "cost-pill-upcoming" : r.computed_state === "completed" ? "cost-pill-ok" : "cost-pill-variable";
      blocks.push(`
        <div class="item-card ${cls}">
          <div class="item-card-top">
            <div>
              <div class="item-card-title">${esc(r.title)}</div>
              <div class="muted-sm">${esc(REM_TYPE_LABELS[r.reminder_type] || r.reminder_type)}${r.vehicle_id ? ` · ${esc(vehicleNameById(r.vehicle_id))}` : ""}</div>
            </div>
            <span class="cost-pill ${pill}">${esc(r.computed_state)}</span>
          </div>
          <div class="item-card-meta">
            ${r.due_date ? `<span>Due: ${esc(r.due_date)}${r.days_remaining != null ? ` (${r.days_remaining}d)` : ""}</span>` : ""}
            ${r.due_odometer_km != null ? `<span>Odo: ${Number(r.due_odometer_km).toLocaleString("sv-SE")} km${r.km_remaining != null ? ` (${r.km_remaining} km left)` : ""}</span>` : ""}
            ${r.recurrence_freq ? `<span>↻ ${esc(r.recurrence_freq)}</span>` : ""}
          </div>
          ${r.description ? `<div class="muted-sm">${esc(r.description)}</div>` : ""}
          <div class="item-card-actions">
            ${r.computed_state !== "completed" ? `<button type="button" class="btn btn-ghost btn-sm" data-complete-rem="${r.id}">Mark done</button>` : ""}
            <button type="button" class="action-icon-btn danger" data-del-rem="${r.id}">Delete</button>
          </div>
        </div>
      `);
    });

    const el = document.getElementById("remListBody");
    el.innerHTML = blocks.length ? blocks.join("") : `<div class="empty-state">No reminders yet. Add tax, inspection, tyre change, or custom reminders to stay ahead.</div>`;
    el.querySelectorAll("[data-complete-rem]").forEach((b) => {
      b.addEventListener("click", async () => {
        await api(`/api/reminders/${b.dataset.completeRem}/complete`, { method: "POST" });
        showToast("Reminder updated");
        loadRemindersSection();
        loadOverviewSummary();
      });
    });
    el.querySelectorAll("[data-del-rem]").forEach((b) => {
      b.addEventListener("click", async () => {
        await api(`/api/reminders/${b.dataset.delRem}`, { method: "DELETE" });
        showToast("Reminder deleted");
        loadRemindersSection();
        loadOverviewSummary();
      });
    });
  }

  function openReminderModal() {
    const vehOpts = ownState.vehicles.map((v) => `<option value="${v.id}" ${v.is_active ? "selected" : ""}>${esc(v.name)}</option>`).join("");
    const html = `
      <form id="remForm" class="form-stack">
        <div class="two-col">
          <label class="field"><span>Type</span>
            <select id="rmType">${Object.entries(REM_TYPE_LABELS).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select>
          </label>
          <label class="field"><span>Vehicle</span><select id="rmVeh"><option value="">All / General</option>${vehOpts}</select></label>
        </div>
        <label class="field"><span>Title *</span><input type="text" id="rmTitle" required placeholder="e.g. Swap to winter tyres" /></label>
        <div class="two-col">
          <label class="field"><span>Due date</span><input type="date" id="rmDate" /></label>
          <label class="field"><span>Due odometer (km)</span><input type="number" id="rmOdo" min="0" /></label>
        </div>
        <div class="two-col">
          <label class="field"><span>Remind lead days</span><input type="number" id="rmLead" value="14" min="0" max="365" /></label>
          <label class="field"><span>Recurrence</span>
            <select id="rmFreq">
              <option value="">One-time</option><option value="monthly">Monthly</option>
              <option value="quarterly">Quarterly</option><option value="semi_annual">Semi-annual</option>
              <option value="annual">Annual</option>
            </select>
          </label>
        </div>
        <label class="field"><span>Notes</span><input type="text" id="rmDesc" /></label>
        <div style="display:flex;gap:8px;justify-content:flex-end">
          <button type="button" class="btn btn-ghost btn-sm" id="rmCancel">Cancel</button>
          <button type="submit" class="btn btn-primary btn-sm">Save reminder</button>
        </div>
      </form>
    `;
    openOwnModal("Add Vehicle Reminder", html, (body) => {
      body.querySelector("#rmCancel").addEventListener("click", closeOwnModal);
      body.querySelector("#remForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const odo = body.querySelector("#rmOdo").value.trim();
        try {
          await api("/api/reminders", {
            method: "POST",
            body: JSON.stringify({
              vehicle_id: body.querySelector("#rmVeh").value ? Number(body.querySelector("#rmVeh").value) : null,
              reminder_type: body.querySelector("#rmType").value,
              title: body.querySelector("#rmTitle").value.trim(),
              description: body.querySelector("#rmDesc").value.trim(),
              due_date: body.querySelector("#rmDate").value || null,
              due_odometer_km: odo === "" ? null : Number(odo),
              lead_days: Number(body.querySelector("#rmLead").value || 14),
              recurrence_freq: body.querySelector("#rmFreq").value || null,
            }),
          });
          showToast("Reminder added");
          closeOwnModal();
          loadRemindersSection();
          loadOverviewSummary();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
  }

  /* ==== VEHICLE OWNERSHIP VALUATION STRIP ==== */
  function renderVehicleOwnershipStrip(active) {
    const el = document.getElementById("vehOwnershipMeta");
    if (!el || !active) return;
    const odo = active.latest_odometer_km != null ? `${Number(active.latest_odometer_km).toLocaleString("sv-SE")} km` : "—";
    const otype = (active.ownership_type || "owned");
    const valStr = active.estimated_value_sek != null ? fmtKr(active.estimated_value_sek) : "—";
    const pStr = active.purchase_price_sek != null ? fmtKr(active.purchase_price_sek) : "—";
    const pDate = active.purchase_date || "—";
    const depTxt = (otype === "leased")
      ? `Leased (${active.monthly_lease_sek != null ? fmtKr(active.monthly_lease_sek) + "/mo" : "fee in Expenses"})`
      : (active.purchase_price_sek != null && active.estimated_value_sek != null)
        ? fmtKr(Math.max(0, active.purchase_price_sek - active.estimated_value_sek))
        : "Add purchase & value";
    el.innerHTML = `
      <div class="spec-item"><div class="k">Latest Odometer</div><div class="v">${odo}</div></div>
      <div class="spec-item"><div class="k">Ownership Type</div><div class="v" style="text-transform:capitalize">${esc(otype)}</div></div>
      <div class="spec-item"><div class="k">Purchase Date / Price</div><div class="v">${esc(pDate)} · ${pStr}</div></div>
      <div class="spec-item"><div class="k">Est. Value / Total Depr.</div><div class="v">${valStr} / ${esc(depTxt)}</div></div>
    `;
  }

  /* ==== BIND OWNERSHIP & SUB-TAB EVENTS ==== */
  function bindOwnershipEvents() {
    document.querySelectorAll("[data-sav-tab]").forEach((b) => b.addEventListener("click", () => switchSavingsSubtab(b.dataset.savTab)));
    document.querySelectorAll("[data-own-tab]").forEach((b) => b.addEventListener("click", () => switchOwnershipTab(b.dataset.ownTab)));

    document.querySelectorAll(".unit-toggle button").forEach((b) => {
      b.classList.toggle("active", b.dataset.unit === ownState.unit);
      b.addEventListener("click", () => {
        ownState.unit = b.dataset.unit;
        localStorage.setItem("tankkoll-unit", ownState.unit);
        document.querySelectorAll(".unit-toggle button").forEach((x) => x.classList.toggle("active", x.dataset.unit === ownState.unit));
        loadOwnershipOverview();
      });
    });

    ["ownVehicleFilter", "ownRangeFilter", "ownStartDate", "ownEndDate", "ownCatFilter"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", loadOwnershipOverview);
    });
    document.getElementById("ownAddBudgetBtn")?.addEventListener("click", openBudgetModal);

    // Expenses controls
    ["expVehFilter", "expCatFilter", "expSort"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", loadExpenses);
    });
    let expSearchTimer;
    document.getElementById("expSearch")?.addEventListener("input", () => {
      clearTimeout(expSearchTimer);
      expSearchTimer = setTimeout(loadExpenses, 200);
    });
    document.getElementById("expAddBtn")?.addEventListener("click", async () => {
      await ensureCategoriesAndVehicles();
      openExpenseModal(null, () => { loadExpenses(); loadOverviewSummary(); });
    });
    document.getElementById("expManageCatBtn")?.addEventListener("click", openCategoriesModal);
    document.getElementById("expRecurringBtn")?.addEventListener("click", openRecurringModal);
    document.getElementById("expImportCsvInput")?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      const fd = new FormData();
      fd.append("file", f);
      try {
        const r = await fetch("./api/ownership/expenses/import.csv", { method: "POST", body: fd });
        const j = await r.json();
        if (!r.ok) throw new Error(j.detail || r.status);
        showToast(`Imported ${j.imported}, skipped ${j.skipped}`);
        loadExpenses();
        loadOverviewSummary();
      } catch (err) {
        showToast(`Import failed: ${err.message}`);
      } finally {
        e.target.value = "";
      }
    });

    // Maintenance controls
    document.getElementById("maintAddRecBtn")?.addEventListener("click", async () => {
      await ensureCategoriesAndVehicles();
      openMaintenanceRecordModal();
    });
    document.getElementById("maintAddTaskBtn")?.addEventListener("click", async () => {
      await ensureCategoriesAndVehicles();
      openMaintenanceTaskModal();
    });

    // Insurance controls
    document.getElementById("insAddBtn")?.addEventListener("click", async () => {
      await ensureCategoriesAndVehicles();
      openInsurancePolicyModal();
    });
    document.getElementById("insBenchFilter")?.addEventListener("change", renderInsuranceBenchmarks);

    // Reminders
    document.getElementById("remAddBtn")?.addEventListener("click", async () => {
      await ensureCategoriesAndVehicles();
      openReminderModal();
    });

    // Fuel log vehicle filter
    document.getElementById("logVehicleFilter")?.addEventListener("change", () => {
      if (typeof loadFuelLog === "function") loadFuelLog();
    });
  }

  // Expose hooks used by app.js
  window.TankKollOwnership = {
    VIEW_TO_HASH,
    syncContextualTopbar,
    loadOverviewSummary,
    loadOwnershipTab,
    loadRemindersSection,
    loadHistoricalSavingsSnapshot,
    renderVehicleOwnershipStrip,
    ensureCategoriesAndVehicles,
    switchOwnershipTab,
    switchSavingsSubtab,
  };

  document.addEventListener("DOMContentLoaded", () => {
    initSidebarAndOverlay();
    bindOwnershipEvents();
    syncContextualTopbar("overview");
    loadOverviewSummary();
    if (window.location.hash) {
      applyHashRoute();
    }
  });
})();
