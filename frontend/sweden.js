/* TankKoll — Nationwide Swedish Fuel Price Coverage & Data Source Budget Controls */
(function () {
  "use strict";

  const seState = {
    ovTab: "local", // local | sweden
    fuel: "bensin_95",
    scope: "regions", // regions | municipalities
    selectedRegion: null,
    selectedMuni: null,
    overview: null,
    hereEnabled: false,
    regions: [],
    municipalities: [],
    map: null,
    geoLayer: null,
  };

  const QUALITY_LABELS = {
    reported: "Reported",
    last_known: "Last known",
    estimated: "Estimated",
    chain_reference: "Chain ref.",
    national_reference: "National ref.",
    unavailable: "Unavailable",
  };

  function qualityPill(q) {
    const key = QUALITY_LABELS[q] ? q : "unavailable";
    return `<span class="q-pill q-${key}">${esc(QUALITY_LABELS[key])}</span>`;
  }

  function fmtDiff(v) {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    if (Math.abs(n) < 0.005) return "0.00";
    return `${n > 0 ? "+" : ""}${n.toFixed(2)}`;
  }

  function switchOverviewSubtab(tab) {
    seState.ovTab = tab;
    document.querySelectorAll("[data-ov-tab]").forEach((b) => {
      const act = b.dataset.ovTab === tab;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", act ? "true" : "false");
    });
    document.getElementById("ov-pane-local")?.classList.toggle("active", tab === "local");
    document.getElementById("ov-pane-sweden")?.classList.toggle("active", tab === "sweden");
    if (tab === "local" && state.map) {
      setTimeout(() => state.map.invalidateSize(), 80);
    } else if (tab === "sweden") {
      loadSwedenDashboard();
    }
  }

  async function loadSwedenDashboard() {
    const fuel = seState.fuel;
    const [overview, regions, municipalities] = await Promise.allSettled([
      api("/api/sweden/overview"),
      api(`/api/sweden/regions?fuel=${fuel}`),
      api(`/api/sweden/municipalities?fuel=${fuel}`),
    ]);
    if (fuel !== seState.fuel) return;
    if (overview.status === "fulfilled") {
      seState.overview = overview.value;
      seState.hereEnabled = !!overview.value.here_enabled;
      renderNationalKpis(overview.value);
      updateRefreshButton();
    }
    seState.regions = regions.value?.regions || [];
    seState.municipalities = municipalities.value?.municipalities || [];
    populateCountyFilter();
    renderRegionalTable();
    if ([overview, regions, municipalities].some((response) => response.status === "rejected")) {
      const status = document.getElementById("seCoverageMeta");
      status.textContent = "Some Sweden data is unavailable. Switch tabs to retry.";
    }
    if (typeof L !== "undefined" && regions.status === "fulfilled") {
      await renderSwedenMap().catch(() => showToast("Sweden map is temporarily unavailable."));
    }
    if (seState.selectedMuni || seState.selectedRegion) {
      await loadSwedenStations();
    }
  }

  function renderNationalKpis(ov) {
    const cov = ov.coverage || {};
    const hb = ov.here_budget || {};
    const hereEnabled = !!ov.here_enabled;
    const baseMeta = `${cov.total_stations || 0} OSM stations · ${cov.priced_stations || 0} priced`;
    document.getElementById("seCoverageMeta").textContent = hereEnabled
      ? `${baseMeta} · HERE budget: ${hb.monthly_remaining ?? 0}/${hb.monthly_limit ?? 0} mo left`
      : baseMeta;

    const attrEl = document.getElementById("seAttribution");
    if (attrEl) {
      attrEl.textContent = hereEnabled
        ? "Stations: © OpenStreetMap contributors (ODbL) · Boundaries: SCB / Lantmäteriet via okfse/sweden-geojson · National avg: EU Weekly Oil Bulletin (CC BY 4.0) · Live prices: HERE Fuel Prices v3. National averages are never labeled as municipal averages."
        : "Stations: © OpenStreetMap contributors (ODbL) · Boundaries: SCB / Lantmäteriet via okfse/sweden-geojson · National avg: EU Weekly Oil Bulletin (CC BY 4.0) · Local pump prices: Google Places API (New); historical HERE data attributed where stored. National averages are never labeled as municipal averages.";
    }

    const refs = ov.national_references || {};
    const order = ["bensin_95", "diesel", "bensin_98", "e85", "hvo100"];
    document.getElementById("seNatKpis").innerHTML = order.map((fk) => {
      const r = refs[fk] || { label: fk, price_sek: null, quality: "unavailable", source_label: "Unavailable" };
      const chg = r.change_sek != null
        ? `<span class="delta ${r.change_sek <= 0 ? "delta-down" : "delta-up"}">${r.change_sek > 0 ? "+" : ""}${r.change_sek.toFixed(2)}</span>`
        : qualityPill(r.quality);
      return `
        <div class="kpi-card">
          <div class="kpi-top"><span class="kpi-label">${esc(r.label)}</span>${chg}</div>
          <div class="kpi-value">${r.price_sek != null ? `${r.price_sek.toFixed(2)} kr/l` : "—"}</div>
          <div class="kpi-meta">${qualityPill(r.quality)} ${r.updated_at ? esc(r.updated_at) : ""}</div>
        </div>
      `;
    }).join("");
  }

  function populateCountyFilter() {
    const sel = document.getElementById("seRegCountyFilter");
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = `<option value="">All 21 counties</option>` +
      seState.regions.map((r) => `<option value="${esc(r.code)}">${esc(r.name)} (${r.station_count})</option>`).join("");
    if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
  }

  async function renderSwedenMap() {
    const container = document.getElementById("seMap");
    if (!container || typeof L === "undefined") return;
    if (!seState.map) {
      seState.map = L.map("seMap", { zoomControl: true }).setView([62.8, 16.5], 5);
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 12,
        attribution: "&copy; OpenStreetMap",
        referrerPolicy: "strict-origin-when-cross-origin",
      }).addTo(seState.map);
    }
    setTimeout(() => seState.map.invalidateSize(), 100);
    const geo = await api(`/api/sweden/geojson/regions?fuel=${seState.fuel}`);
    if (seState.geoLayer) seState.geoLayer.remove();
    seState.geoLayer = L.geoJSON(geo, {
      style: (feat) => {
        const p = feat.properties || {};
        const selected = seState.selectedRegion && p.region_code === seState.selectedRegion;
        let fill = "#64748b";
        if (p.quality === "reported" || p.quality === "estimated") fill = "#059669";
        else if (p.quality === "last_known") fill = "#d97706";
        return {
          color: selected ? "#047857" : "#ffffff",
          weight: selected ? 2.5 : 1,
          fillColor: fill,
          fillOpacity: selected ? 0.62 : 0.36,
        };
      },
      onEachFeature: (feat, layer) => {
        const p = feat.properties || {};
        const tip = `<strong>${esc(p.name)}</strong><br/>${p.price_sek != null ? `${Number(p.price_sek).toFixed(2)} kr/l` : "—"} (${esc(QUALITY_LABELS[p.quality] || p.quality)})<br/>${p.priced_stations || 0}/${p.station_count || 0} stations priced`;
        layer.bindTooltip(tip, { sticky: true });
        layer.on("click", () => {
          seState.selectedRegion = p.region_code;
          seState.selectedMuni = null;
          renderRegionalTable();
          renderSwedenMap();
          updateRefreshButton();
          loadSwedenStations();
        });
      },
    }).addTo(seState.map);
  }

  function renderRegionalTable() {
    const isMuni = seState.scope === "municipalities";
    const q = (document.getElementById("seRegSearch")?.value || "").trim().toLowerCase();
    const countyFilter = document.getElementById("seRegCountyFilter")?.value || "";
    const sortBy = document.getElementById("seRegSort")?.value || "name";
    document.getElementById("seRegCountyFilter")?.classList.toggle("hidden", !isMuni);

    let items = isMuni ? [...seState.municipalities] : [...seState.regions];
    if (isMuni && countyFilter) items = items.filter((x) => x.region_code === countyFilter);
    if (q) items = items.filter((x) => (x.name || "").toLowerCase().includes(q) || (x.region_name || "").toLowerCase().includes(q));

    if (sortBy === "price") items.sort((a, b) => (a.price_sek ?? 999) - (b.price_sek ?? 999));
    else if (sortBy === "coverage") items.sort((a, b) => (b.priced_stations || 0) - (a.priced_stations || 0));
    else if (sortBy === "stations") items.sort((a, b) => (b.station_count || 0) - (a.station_count || 0));
    else items.sort((a, b) => (a.name || "").localeCompare(b.name || "", "sv"));

    document.getElementById("seRegTableMeta").textContent = `${items.length} shown · ${seState.regions.length} counties / ${seState.municipalities.length} municipalities`;

    const tbody = document.getElementById("seRegRows");
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No matching regions.</td></tr>`;
      return;
    }
    tbody.innerHTML = items.map((x) => {
      const sel = (!isMuni && seState.selectedRegion === x.code) || (isMuni && seState.selectedMuni === x.code);
      const diffCls = x.diff_vs_national_sek < -0.02 ? "price-cheap" : x.diff_vs_national_sek > 0.02 ? "price-high" : "";
      return `
        <tr class="${sel ? "se-row-selected" : ""}" data-se-code="${esc(x.code)}" data-se-kind="${isMuni ? "muni" : "region"}">
          <td>
            <strong>${esc(x.name)}</strong>
            ${isMuni && x.region_name ? `<div class="src-meta">${esc(x.region_name)}</div>` : ""}
          </td>
          <td class="num"><strong>${x.price_sek != null ? `${x.price_sek.toFixed(2)}` : "—"}</strong>${x.min_price_sek != null && x.max_price_sek != null && x.max_price_sek > x.min_price_sek ? `<div class="src-meta">${x.min_price_sek.toFixed(2)}–${x.max_price_sek.toFixed(2)}</div>` : ""}</td>
          <td class="num ${diffCls}">${x.sample_stations > 0 ? fmtDiff(x.diff_vs_national_sek) : "—"}</td>
          <td class="num">${x.priced_stations}/${x.station_count}<div class="src-meta">${x.coverage_pct}%</div></td>
          <td>${qualityPill(x.quality)}</td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll("tr[data-se-code]").forEach((tr) => {
      tr.addEventListener("click", () => {
        if (tr.dataset.seKind === "muni") {
          seState.selectedMuni = tr.dataset.seCode;
          seState.selectedRegion = null;
        } else {
          seState.selectedRegion = tr.dataset.seCode;
          seState.selectedMuni = null;
        }
        renderRegionalTable();
        if (seState.scope === "regions") renderSwedenMap();
        updateRefreshButton();
        loadSwedenStations();
      });
    });
  }

  function updateRefreshButton() {
    const btn = document.getElementById("seRefreshLiveBtn");
    if (!btn) return;
    const hereEnabled = !!seState.overview?.here_enabled;
    btn.classList.toggle("hidden", !hereEnabled);
    if (!hereEnabled) {
      btn.disabled = true;
      return;
    }
    const hb = seState.overview?.here_budget || {};
    const hasSel = !!(seState.selectedRegion || seState.selectedMuni);
    btn.disabled = !hasSel || !hb.allowed;
    btn.title = "Fetch live pump prices for selected county or municipality (1 HERE API call)";
    if (!hasSel) {
      btn.textContent = "Select county/muni to refresh";
    } else if (!hb.allowed) {
      btn.textContent = "HERE quota reached";
    } else {
      btn.textContent = `Refresh live (${hb.daily_remaining}d / ${hb.monthly_remaining}m left)`;
    }
  }

  async function loadSwedenStations() {
    const params = new URLSearchParams({ fuel: seState.fuel, limit: "250" });
    const q = (document.getElementById("seStationSearch")?.value || "").trim();
    if (seState.selectedMuni) params.set("municipality_code", seState.selectedMuni);
    else if (seState.selectedRegion) params.set("region_code", seState.selectedRegion);
    if (q) params.set("q", q);

    const d = await api(`/api/sweden/stations?${params}`);
    const titleObj = seState.selectedMuni
      ? seState.municipalities.find((m) => m.code === seState.selectedMuni)
      : seState.regions.find((r) => r.code === seState.selectedRegion);
    document.getElementById("seStationsTitle").textContent = titleObj ? `Stations in ${titleObj.name}` : "Stations in Sweden";
    document.getElementById("seStationsMeta").textContent = `${d.count} shown`;

    const banner = document.getElementById("seRefreshBanner");
    if (d.refresh_cache) {
      banner.textContent = `Last live HERE refresh: ${fmtDateTime(d.refresh_cache.fetched_at)} (${d.refresh_cache.priced_count}/${d.refresh_cache.station_count} priced)${d.refresh_cache.is_fresh ? " · cached inside TTL" : ""}`;
    } else if (seState.overview?.here_enabled) {
      banner.textContent = titleObj ? "No live HERE bbox refresh cached for this area yet. Showing local/chain/national references honestly." : "";
    } else {
      banner.textContent = titleObj ? "Showing local, chain, and national reference prices." : "";
    }

    const tbody = document.getElementById("seStationRows");
    if (!d.stations?.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No stations found. Try syncing OSM stations in Settings if the catalog is empty.</td></tr>`;
      return;
    }
    tbody.innerHTML = d.stations.map((s) => {
      const r = s.resolved || {};
      const fuelsTxt = (s.fuel_types || []).length ? s.fuel_types.join(", ") : "—";
      const tsTxt = r.timestamp ? (r.age_hours != null ? `${fmtAge(r.age_hours)}` : r.timestamp) : "";
      return `
        <tr>
          <td>
            <div class="station-cell">${brandBadge(s.brand || s.name)}<div><div class="st-name">${esc(s.name)}</div><div class="st-addr">${esc(s.address || s.city || "")}</div></div></div>
          </td>
          <td>${esc(s.municipality_name || "—")}<div class="src-meta">${esc(s.region_name || "")}</div></td>
          <td class="muted-sm">${esc(fuelsTxt)}</td>
          <td class="num"><strong>${r.price_sek != null ? `${r.price_sek.toFixed(2)} kr/l` : "—"}</strong></td>
          <td>${qualityPill(r.quality)}${tsTxt ? `<div class="src-meta">${esc(r.source || "")} · ${esc(tsTxt)}</div>` : ""}</td>
        </tr>
      `;
    }).join("");
  }

  /* ==== SETTINGS -> DATA SOURCES & API BUDGETS ==== */
  async function loadDataSourceBudgets() {
    const card = document.getElementById("dsBudgetsCard");
    if (!card) return;
    try {
      const d = await api("/api/data-sources/settings");
      const tbody = document.getElementById("dsUsageRows");
      tbody.innerHTML = (d.sources || []).map((s) => {
        const stCls = s.status === "ok" ? "q-reported" : s.status === "quota_capped" ? "q-last_known" : "q-unavailable";
        const costTxt = s.estimated_cost_usd != null ? `$${Number(s.estimated_cost_usd).toFixed(2)}` : "Check plan";
        return `
          <tr>
            <td><strong>${esc(s.name)}</strong><div class="src-meta">${esc(s.kind)}</div></td>
            <td class="num">${s.today_calls ?? "—"}${s.daily_limit != null ? ` / ${s.daily_limit}` : ""}</td>
            <td class="num">${s.month_calls ?? "—"}${s.monthly_limit != null ? ` / ${s.monthly_limit}` : ""}</td>
            <td class="num">${s.remaining_month != null ? s.remaining_month : "∞"}</td>
            <td class="num"><strong>${costTxt}</strong></td>
            <td><span class="q-pill ${stCls}">${esc(s.status)}</span><div class="src-meta">${esc(s.cost_note || "")}</div></td>
          </tr>
        `;
      }).join("");

      const cfg = d.settings || {};
      const hereEnabled = !!d.here_enabled;
      seState.hereEnabled = hereEnabled;
      document.getElementById("dsHereDailyWrap")?.classList.toggle("hidden", !hereEnabled);
      document.getElementById("dsHereMonthlyWrap")?.classList.toggle("hidden", !hereEnabled);
      if (hereEnabled) {
        document.getElementById("dsHereDaily").value = cfg.here_daily_limit ?? 25;
        document.getElementById("dsHereMonthly").value = cfg.here_monthly_limit ?? 450;
      }
      document.getElementById("dsGoogleMonthly").value = cfg.google_monthly_limit ?? 800;
      document.getElementById("dsTtlHours").value = cfg.region_refresh_ttl_hours ?? 6;
    } catch (err) {
      showToast(`Failed to load API budgets: ${err.message}`);
    }
  }

  function bindSwedenEvents() {
    document.querySelectorAll("[data-ov-tab]").forEach((b) => {
      b.addEventListener("click", () => switchOverviewSubtab(b.dataset.ovTab));
    });
    document.querySelectorAll("[data-se-fuel]").forEach((b) => {
      b.addEventListener("click", () => {
        seState.fuel = b.dataset.seFuel;
        document.querySelectorAll("[data-se-fuel]").forEach((x) => x.classList.toggle("active", x.dataset.seFuel === seState.fuel));
        loadSwedenDashboard();
      });
    });
    document.querySelectorAll("[data-se-scope]").forEach((b) => {
      b.addEventListener("click", () => {
        seState.scope = b.dataset.seScope;
        document.querySelectorAll("[data-se-scope]").forEach((x) => x.classList.toggle("active", x.dataset.seScope === seState.scope));
        renderRegionalTable();
      });
    });
    document.getElementById("seRegSearch")?.addEventListener("input", renderRegionalTable);
    document.getElementById("seRegCountyFilter")?.addEventListener("change", renderRegionalTable);
    document.getElementById("seRegSort")?.addEventListener("change", renderRegionalTable);

    let stTimer;
    document.getElementById("seStationSearch")?.addEventListener("input", () => {
      clearTimeout(stTimer);
      stTimer = setTimeout(loadSwedenStations, 220);
    });

    document.getElementById("seOpenHistoryBtn")?.addEventListener("click", () => switchView("history"));

    document.getElementById("seRefreshLiveBtn")?.addEventListener("click", async () => {
      const btn = document.getElementById("seRefreshLiveBtn");
      btn.disabled = true;
      btn.textContent = "Refreshing…";
      try {
        const res = await api("/api/sweden/refresh-region", {
          method: "POST",
          body: JSON.stringify({
            region_code: seState.selectedRegion,
            municipality_code: seState.selectedMuni,
          }),
        });
        showToast(res.message || (res.ok ? "Refreshed" : "Refresh skipped"));
        await loadSwedenDashboard();
      } catch (err) {
        showToast(`Refresh failed: ${err.message}`);
        updateRefreshButton();
      }
    });

    // Settings budget controls
    document.getElementById("dsSyncOsmBtn")?.addEventListener("click", async () => {
      const btn = document.getElementById("dsSyncOsmBtn");
      btn.disabled = true;
      btn.textContent = "Syncing OSM…";
      try {
        const res = await api("/api/sweden/sync-osm", { method: "POST" });
        showToast(`Imported ${res.imported} Swedish stations (${res.linked_local} linked locally)`);
        loadDataSourceBudgets();
      } catch (err) {
        showToast(`OSM sync failed: ${err.message}`);
      } finally {
        btn.disabled = false;
        btn.textContent = "Sync OSM Stations (1 req)";
      }
    });

    document.getElementById("dsSettingsForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const body = {
          google_monthly_limit: Number(document.getElementById("dsGoogleMonthly").value),
          region_refresh_ttl_hours: Number(document.getElementById("dsTtlHours").value),
        };
        if (seState.hereEnabled) {
          body.here_daily_limit = Number(document.getElementById("dsHereDaily").value);
          body.here_monthly_limit = Number(document.getElementById("dsHereMonthly").value);
        }
        await api("/api/data-sources/settings", {
          method: "PATCH",
          body: JSON.stringify(body),
        });
        showToast("API budgets saved");
        loadDataSourceBudgets();
      } catch (err) {
        showToast(`Error: ${err.message}`);
      }
    });
  }

  window.TankKollSweden = {
    loadSwedenDashboard,
    loadDataSourceBudgets,
    switchOverviewSubtab,
  };

  // Hook Settings view activation automatically
  const origSwitchView = window.switchView;
  if (typeof origSwitchView === "function") {
    window.switchView = function (view, opts) {
      origSwitchView(view, opts);
      if (view === "settings") loadDataSourceBudgets();
    };
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindSwedenEvents();
  });
})();
