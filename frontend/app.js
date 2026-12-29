/* TankKoll Halmstad — Frontend SPA (English UI, SEK/km/L) */
const state = {
  fuel: "bensin_95",
  historyFuel: "bensin_95",
  historyRange: "1y",
  historyShowEvents: true,
  historyShowFillups: true,
  historyShowTax: false,
  historyCats: new Set(["swedish_policy", "geopolitics", "oil_opec", "macro_fx", "detected_move"]),
  historySelectedEventId: null,
  historyData: null,
  stations: [],
  dashboard: null,
  map: null,
  markersById: new Map(),
  originMarker: null,
  lastFocusedBeforeDrawer: null,
  historyChart: null,
  histTaxChart: null,
  weekdayChart: null,
  seasonalityChart: null,
  drawerChart: null,
  logPeriod: "all",
  logSpendChart: null,
  logConsChart: null,
  logPriceCmpChart: null,
  editingLogId: null,
  editingLogOriginal: null,
  ocrStatus: null,
  scanImages: [],
  scanBusy: false,
  remoteLocation: null, // { label, lat, lon, stations } when browsing another Swedish city
  vehicleData: null,
  vehMakesLoaded: false,
  vehSearchTimer: null,
};

const FUEL_LABELS = {
  bensin_95: "Petrol 95 / E10",
  bensin_98: "Petrol 98",
  diesel: "Diesel",
  e85: "E85",
  hvo100: "HVO100",
  diesel_plus: "Diesel Plus",
  biogas: "Biogas / CNG",
  adblue: "AdBlue",
};

const BRAND_COLORS = {
  "Circle K": "#dc2626",
  "OKQ8": "#0284c7",
  "Preem": "#15803d",
  "St1": "#0891b2",
  "INGO": "#ea580c",
  "Tanka": "#2563eb",
  "Qstar": "#7c3aed",
  "Din-X": "#b45309",
  "PS Energi": "#0f766e",
  "Gulf": "#f97316",
};

const BRAND_MONO = {
  "Circle K": "CK",
  "OKQ8": "OK",
  "Preem": "PR",
  "St1": "S1",
  "INGO": "IN",
  "Tanka": "TK",
  "Qstar": "Q*",
  "Din-X": "DX",
  "PS Energi": "PS",
};

const PROVIDER_SHORT = {
  here_fuel: "HERE",
  google_places: "Google",
  bensinstation_nu: "bensinstation.nu",
  manual: "Manual",
  tomtom_places: "TomTom",
};

const fmtSEK = (v, unit = "kr/l") =>
  v == null ? "—" : `${Number(v).toFixed(2)} ${unit}`;

const fmtKm = (v) =>
  v == null ? "—" : `${Number(v).toFixed(1)} km`;

function fmtAge(hours) {
  if (hours == null) return "unknown";
  if (hours < 1) return `${Math.max(1, Math.round(hours * 60))}m ago`;
  if (hours < 24) return `${Math.round(hours)}h ago`;
  const days = Math.round(hours / 24);
  return `${days}d ago`;
}

function fmtDateTime(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("en-GB", {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

function showToast(msg, ms = 3200) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), ms);
}

let chartLibraries;
function ensureCharts() {
  chartLibraries ??= (async () => {
    for (const resource of document.querySelectorAll(".chart-library")) {
      await new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = resource.dataset.src;
        script.integrity = resource.dataset.integrity;
        script.crossOrigin = "anonymous";
        script.onload = resolve;
        script.onerror = reject;
        document.head.append(script);
      });
    }
  })().catch(() => {});
  return chartLibraries.then(() => typeof Chart !== "undefined");
}

async function api(path, opts = {}) {
  const res = await fetch(`.${path}`, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let err = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      err = j.detail || j.message || err;
    } catch {}
    throw new Error(err);
  }
  return res.json();
}

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function safeUrl(raw) {
  if (!raw) return "#";
  try {
    const u = new URL(String(raw), window.location.href);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : "#";
  } catch {
    return "#";
  }
}

function brandBadge(brand) {
  const bg = BRAND_COLORS[brand] || "#475569";
  const txt = BRAND_MONO[brand] || (brand || "?").slice(0, 2).toUpperCase();
  return `<div class="brand-badge" style="background:${bg}">${esc(txt)}</div>`;
}

function kindPill(sp) {
  if (!sp) return "";
  if (sp.is_suspect) return `<span class="kind-pill kind-suspect">Suspect</span>`;
  if (sp.price_kind === "manual") return `<span class="kind-pill kind-manual">Manual</span>`;
  if (sp.price_kind === "recommended") return `<span class="kind-pill kind-recommended">List price</span>`;
  return `<span class="kind-pill kind-pump">Pump</span>`;
}

function priceTier(price, minP, maxP) {
  if (price == null) return "none";
  if (maxP - minP < 0.05) return "cheap";
  const ratio = (price - minP) / (maxP - minP);
  if (ratio <= 0.33) return "cheap";
  if (ratio <= 0.67) return "mid";
  return "high";
}

/* Theme */
function initTheme() {
  const saved = localStorage.getItem("tankkoll-theme");
  if (saved) document.documentElement.setAttribute("data-theme", saved);
  document.getElementById("themeToggle").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    const isDark = cur ? cur === "dark" : prefersDark;
    const next = isDark ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("tankkoll-theme", next);
  });
}

/* Navigation */
const VIEW_LABELS = {
  overview: "Overview",
  vehicle: "My Vehicle",
  log: "Fuel Log",
  ownership: "Ownership Costs",
  savings: "Savings & Discounts",
  history: "Market History",
  alerts: "Alerts & Reminders",
  settings: "Settings",
};

function setMobileMenuOpen(_open) {
  // Delegated to fullscreen overlay in ownership.js
}

function setOriginLabels(label) {
  const el = document.getElementById("originLabel");
  const mob = document.getElementById("mobileOriginLabel");
  const resetBtn = document.getElementById("locResetBtn");
  if (el) el.textContent = label;
  if (mob) mob.textContent = label;
  if (resetBtn && !state.remoteLocation) resetBtn.textContent = `↺ Back to ${label}`;
}

function switchView(view, opts = {}) {
  const mappedView = view === "discounts" ? "savings" : view;
  document.querySelectorAll(".nav-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === mappedView);
  });
  const heading = document.getElementById("pageHeading");
  if (heading) heading.textContent = VIEW_LABELS[mappedView] || mappedView;
  document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
  document.getElementById(`view-${mappedView}`)?.classList.add("active");

  const ownApi = window.TankKollOwnership;
  if (ownApi) {
    ownApi.syncContextualTopbar(mappedView);
    if (!opts.fromHash && ownApi.VIEW_TO_HASH[mappedView]) {
      const targetHash = `#${ownApi.VIEW_TO_HASH[mappedView]}`;
      if (window.location.hash !== targetHash && !(mappedView === "ownership" && window.location.hash.startsWith("#ownership")) && !(mappedView === "savings" && window.location.hash.startsWith("#savings"))) {
        history.replaceState(null, "", targetHash);
      }
    }
  }

  if (mappedView === "overview") {
    if (state.map) setTimeout(() => state.map.invalidateSize(), 100);
    ownApi?.loadOverviewSummary?.();
  }
  if (mappedView === "vehicle") loadVehicles();
  if (mappedView === "log") {
    ownApi?.ensureCategoriesAndVehicles?.();
    loadFuelLog();
  }
  if (mappedView === "savings") {
    if (view === "discounts") {
      ownApi?.switchSavingsSubtab?.("discounts", false);
    } else {
      loadSavings();
      loadDiscounts();
      ownApi?.loadHistoricalSavingsSnapshot?.();
    }
  }
  if (mappedView === "ownership") ownApi?.loadOwnershipTab?.();
  if (mappedView === "history") loadHistory();
  if (mappedView === "alerts") {
    loadAlerts();
    ownApi?.loadRemindersSection?.();
  }
  if (mappedView === "settings") loadSettingsAndProviders();
}
window.switchView = switchView;

function initTabs() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
}

/* Map */
function initMap(originLat = 56.6525, originLon = 12.7422) {
  if (state.map) return;
  state.map = L.map("map", { zoomControl: true }).setView([56.672, 12.835], 12);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 18,
    attribution: "&copy; OpenStreetMap",
    referrerPolicy: "strict-origin-when-cross-origin",
  }).addTo(state.map);
  state.originMarker = L.circleMarker([originLat, originLon], {
    radius: 7,
    fillColor: "#0f766e",
    color: "#ffffff",
    weight: 2,
    fillOpacity: 1,
  }).addTo(state.map).bindTooltip("Starting location");
}

function renderMapMarkers(stations) {
  if (!state.map) return;

  if (state.remoteLocation) {
    state.originMarker.setLatLng([state.remoteLocation.lat, state.remoteLocation.lon]);
  } else if (state.dashboard?.origin) {
    state.originMarker.setLatLng([state.dashboard.origin.lat, state.dashboard.origin.lon]);
  }

  const valid = stations
    .map((s) => s.discount?.effective_price_sek ?? s.selected_price?.price_sek)
    .filter((v) => v != null);
  const minP = valid.length ? Math.min(...valid) : 0;
  const maxP = valid.length ? Math.max(...valid) : 0;

  const activeIds = new Set(stations.map((s) => s.id));
  for (const [id, marker] of state.markersById.entries()) {
    if (!activeIds.has(id)) {
      marker.remove();
      state.markersById.delete(id);
    }
  }

  stations.forEach((s) => {
    const sp = s.selected_price;
    const hasPrice = sp && !sp.is_suspect;
    const effP = hasPrice ? (s.discount?.effective_price_sek ?? sp.price_sek) : null;
    const tier = hasPrice ? priceTier(effP, minP, maxP) : "none";
    const label = hasPrice ? effP.toFixed(2) : "—";
    const icon = L.divIcon({
      className: "price-marker-wrap",
      html: `<div class="price-marker pm-${tier}">${esc(label)}</div>`,
      iconSize: [0, 0],
      iconAnchor: [0, 0],
    });
    const discTxt = hasPrice && s.discount?.discount_per_litre_sek > 0 ? ` (-${s.discount.discount_per_litre_sek.toFixed(2)} disc.)` : "";
    const tipNode = document.createElement("span");
    tipNode.textContent = `${s.name}${hasPrice ? " · " + fmtSEK(effP) + discTxt : ""}`;

    const existing = state.markersById.get(s.id);
    if (existing) {
      existing.setLatLng([s.lat, s.lon]);
      existing.setIcon(icon);
      existing.setTooltipContent(tipNode);
      existing.off("click").on("click", () => openDrawer(s.id));
    } else {
      const m = L.marker([s.lat, s.lon], { icon })
        .addTo(state.map)
        .on("click", () => openDrawer(s.id));
      m.bindTooltip(tipNode, { direction: "top", offset: [0, -14] });
      state.markersById.set(s.id, m);
    }
  });
}

/* Dashboard KPIs */
async function loadDashboard() {
  const d = await api("/api/dashboard");
  state.dashboard = d;
  const hereEnabled = !!d.settings?.here_enabled;
  document.getElementById("corridorCard")?.classList.toggle("hidden", !hereEnabled);

  setOriginLabels(d.origin.label);
  document.getElementById("originHint").textContent = `Distance from ${d.origin.label}`;
  if (typeof L !== "undefined") initMap(d.origin.lat, d.origin.lon);

  const b95 = d.fuels.bensin_95;
  const dsl = d.fuels.diesel;

  document.getElementById("kpiB95Price").textContent = b95.cheapest ? fmtSEK(b95.cheapest.effective_price_sek ?? b95.cheapest.price_sek) : "—";
  document.getElementById("kpiB95Meta").innerHTML = b95.cheapest
    ? `${esc(b95.cheapest.name)} · ${fmtKm(b95.cheapest.distance_km)} · ${fmtAge(b95.cheapest.age_hours)}${b95.cheapest.discount_per_litre_sek > 0 ? ` · <span class="cb-note">-${b95.cheapest.discount_per_litre_sek.toFixed(2)} off</span>` : ""}`
    : "No prices yet";

  document.getElementById("kpiDieselPrice").textContent = dsl.cheapest ? fmtSEK(dsl.cheapest.effective_price_sek ?? dsl.cheapest.price_sek) : "—";
  document.getElementById("kpiDieselMeta").innerHTML = dsl.cheapest
    ? `${esc(dsl.cheapest.name)} · ${fmtKm(dsl.cheapest.distance_km)} · ${fmtAge(dsl.cheapest.age_hours)}${dsl.cheapest.discount_per_litre_sek > 0 ? ` · <span class="cb-note">-${dsl.cheapest.discount_per_litre_sek.toFixed(2)} off</span>` : ""}`
    : "No prices yet";

  document.getElementById("kpiUpdated").textContent = d.last_updated ? fmtDateTime(d.last_updated) : "—";
  document.getElementById("kpiUpdatedMeta").textContent = `${d.total_stations} stations · ${d.brands.length} brands`;

  const bf = document.getElementById("brandFilter");
  const curBrand = bf.value || "all";
  bf.innerHTML = `<option value="all">All brands</option>` + d.brands.map((b) => `<option value="${esc(b)}">${esc(b)}</option>`).join("");
  bf.value = curBrand;

  const strip = document.getElementById("chainStrip");
  const cg = document.getElementById("chainGrid");
  if (d.chain_prices?.length) {
    strip.classList.remove("hidden");
    const byChain = {};
    d.chain_prices.forEach((r) => {
      byChain[r.chain] = byChain[r.chain] || {};
      byChain[r.chain][r.fuel_type] = r;
    });
    cg.innerHTML = Object.entries(byChain)
      .map(([chain, fuels]) => `
        <div class="chain-card">
          <div class="chain-name"><span class="chain-dot" style="background:${BRAND_COLORS[chain] || "#64748b"}"></span>${esc(chain)}</div>
          ${["bensin_95", "diesel", "e85"]
            .filter((k) => fuels[k])
            .map((k) => `<div class="chain-row"><span>${FUEL_LABELS[k]}</span><strong>${fmtSEK(fuels[k].price_sek)}</strong></div>`)
            .join("")}
        </div>
      `)
      .join("");
  } else {
    strip.classList.add("hidden");
  }

  const s = d.settings;
  document.getElementById("setOriginLabel").value = s.origin_label;
  document.getElementById("setOriginLat").value = s.origin_lat;
  document.getElementById("setOriginLon").value = s.origin_lon;
  document.getElementById("setTank").value = s.tank_size_l;
  document.getElementById("setCons").value = (s.consumption_l_per_100km / 10).toFixed(2);
  const whInput = document.getElementById("setWebhook");
  const whStatus = document.getElementById("webhookStatus");
  const whClear = document.getElementById("clearWebhookBtn");
  const tgStatus = document.getElementById("telegramStatus");
  if (whInput) whInput.value = "";
  if (whStatus) {
    whStatus.textContent = s.webhook_configured
      ? `Configured${s.webhook_host ? " (" + s.webhook_host + ")" : ""}`
      : "Not configured";
  }
  if (whClear) whClear.classList.toggle("hidden", !s.webhook_configured);
  if (tgStatus) {
    tgStatus.textContent = s.telegram_configured
      ? "Configured (bot token + chat ID loaded)"
      : "Not configured — set TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID";
  }
  document.getElementById("savTank").value = s.tank_size_l;
  document.getElementById("savCons").value = (s.consumption_l_per_100km / 10).toFixed(2);
}

function updateAvgKpi(stations) {
  const valid = stations
    .map((s) => s.selected_price)
    .filter((sp) => sp && !sp.is_suspect)
    .map((sp) => sp.price_sek);
  document.getElementById("kpiAvgLabel").textContent = `Average (${FUEL_LABELS[state.fuel] || state.fuel})`;
  if (!valid.length) {
    document.getElementById("kpiAvgPrice").textContent = "—";
    document.getElementById("kpiAvgMeta").textContent = "No valid prices in range";
    return;
  }
  const avg = valid.reduce((a, b) => a + b, 0) / valid.length;
  document.getElementById("kpiAvgPrice").textContent = fmtSEK(avg);
  const fSummary = state.dashboard?.fuels?.[state.fuel];
  let deltas = `${valid.length} priced stations`;
  if (fSummary?.delta_24h != null) {
    const cls = fSummary.delta_24h <= 0 ? "delta-down" : "delta-up";
    const sign = fSummary.delta_24h > 0 ? "+" : "";
    deltas += ` <span class="delta ${cls}">${sign}${fSummary.delta_24h.toFixed(2)} / 24h</span>`;
  }
  if (fSummary?.delta_7d != null) {
    const cls = fSummary.delta_7d <= 0 ? "delta-down" : "delta-up";
    const sign = fSummary.delta_7d > 0 ? "+" : "";
    deltas += ` <span class="delta ${cls}">${sign}${fSummary.delta_7d.toFixed(2)} / 7d</span>`;
  }
  document.getElementById("kpiAvgMeta").innerHTML = deltas;
}

/* Stations table */
async function loadStations() {
  let items = [];
  if (state.remoteLocation) {
    const brand = document.getElementById("brandFilter").value;
    const maxDist = parseFloat(document.getElementById("distanceFilter").value);
    const freshness = document.getElementById("freshnessFilter").value;
    const maxP = parseFloat(document.getElementById("maxPriceFilter").value || "");
    const sort = document.getElementById("sortSelect").value;
    const allowFresh = {
      fresh: ["fresh"],
      today: ["fresh", "today"],
      recent: ["fresh", "today", "recent"],
    }[freshness];
    items = (state.remoteLocation.stations || [])
      .map((s) => ({
        ...s,
        selected_fuel: state.fuel,
        selected_price: s.prices?.[state.fuel] || null,
        // Use fuel-specific discount only — never reuse petrol discounts for diesel/other fuels (M10)
        discount: s.discounts_by_fuel?.[state.fuel] || null,
      }))
      .filter((s) => (document.getElementById("includeNoPrice").checked ? true : !!s.selected_price))
      .filter((s) => (brand === "all" ? true : s.brand.toLowerCase() === brand.toLowerCase()))
      .filter((s) => s.distance_km <= maxDist)
      .filter((s) => (Number.isFinite(maxP) && maxP > 0 ? s.selected_price && s.selected_price.price_sek <= maxP : true))
      .filter((s) => (allowFresh ? s.selected_price && allowFresh.includes(s.selected_price.freshness) : true));
    if (sort === "distance") items.sort((a, b) => a.distance_km - b.distance_km);
    else if (sort === "updated") {
      items.sort((a, b) => {
        const ta = new Date(a.selected_price?.updated_at || a.selected_price?.fetched_at || 0).getTime();
        const tb = new Date(b.selected_price?.updated_at || b.selected_price?.fetched_at || 0).getTime();
        return tb - ta;
      });
    } else {
      items.sort((a, b) => {
        const pa = a.discount?.effective_price_sek ?? a.selected_price?.price_sek ?? 999;
        const pb = b.discount?.effective_price_sek ?? b.selected_price?.price_sek ?? 999;
        return pa - pb || a.distance_km - b.distance_km;
      });
    }
    document.getElementById("originHint").textContent = `Remote lookup: ${state.remoteLocation.label} (straight-line)`;
    if (state.map) state.map.setView([state.remoteLocation.lat, state.remoteLocation.lon], 11);
  } else {
    const params = new URLSearchParams({
      fuel: state.fuel,
      brand: document.getElementById("brandFilter").value,
      max_distance_km: document.getElementById("distanceFilter").value,
      freshness: document.getElementById("freshnessFilter").value,
      favourite_only: document.getElementById("favFilter").checked ? "true" : "false",
      only_with_price: document.getElementById("includeNoPrice").checked ? "false" : "true",
      sort: document.getElementById("sortSelect").value,
    });
    const maxP = document.getElementById("maxPriceFilter").value;
    if (maxP) params.set("max_price", maxP);
    const data = await api(`/api/stations?${params}`);
    items = data.stations || [];
    if (state.dashboard?.origin) {
      document.getElementById("originHint").textContent = `Distance from ${state.dashboard.origin.label}`;
    }
  }
  state.stations = items;
  document.getElementById("stationCount").textContent = state.stations.length;
  updateAvgKpi(state.stations);
  renderMapMarkers(state.stations);

  const valid = state.stations
    .map((s) => s.selected_price)
    .filter((sp) => sp && !sp.is_suspect)
    .map((sp) => sp.price_sek);
  const minP = valid.length ? Math.min(...valid) : 0;
  const maxPr = valid.length ? Math.max(...valid) : 0;

  const tbody = document.getElementById("stationRows");
  if (!state.stations.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">No stations match your filters.</td></tr>`;
    return;
  }

  tbody.innerHTML = state.stations
    .map((s) => {
      const sp = s.selected_price;
      const disc = s.discount;
      const effP = sp ? (disc?.effective_price_sek ?? sp.price_sek) : null;
      const hasDisc = disc && disc.discount_per_litre_sek > 0;
      const tier = sp && !sp.is_suspect ? priceTier(effP, minP, maxPr) : "none";
      const priceHtml = sp
        ? `${hasDisc ? `<span class="strike">${sp.price_sek.toFixed(2)}</span>` : ""}<span class="price-pill ${sp.is_suspect ? "pp-none" : "pp-" + tier}">${fmtSEK(effP)}</span>`
        : `<span class="price-pill pp-none">—</span>`;
      const isBest = sp && !sp.is_suspect && Math.abs(effP - minP) < 0.005;
      const distLine = s.drive_min ? `${fmtKm(s.distance_km)} · ${Math.round(s.drive_min)} min` : fmtKm(s.distance_km);
      const subParts = [s.address ? s.address.split(",")[0] : s.brand, sp ? fmtAge(sp.age_hours) : "No price"].filter(Boolean).join(" · ");
      const cbTxt = disc?.cashback_per_litre_sek > 0 ? `<div class="cb-note">+${disc.cashback_per_litre_sek.toFixed(2)} cashback</div>` : "";
      const campTxt = disc?.campaign_label ? `<div class="cb-note">-${disc.discount_per_litre_sek.toFixed(2)} · ends ${disc.campaign_expires || "soon"}</div>` : "";
      return `
        <tr data-id="${esc(s.id)}">
          <td>
            <div class="station-cell">
              ${brandBadge(s.brand)}
              <div>
                <div class="st-name"><button type="button" class="station-name-btn">${esc(s.name)}</button>${isBest ? ' <span class="kind-pill kind-manual" style="margin-left:4px">Best</span>' : ""}</div>
                <div class="st-addr">${esc(subParts)}</div>
              </div>
            </div>
          </td>
          <td class="num"><div>${fmtKm(s.distance_km)}</div>${s.drive_min ? `<div class="src-meta">${Math.round(s.drive_min)} min</div>` : ""}</td>
          <td class="num">${priceHtml}${campTxt}${cbTxt}</td>
          <td class="actions-col">
            <span class="row-actions">
              <button class="fav-btn ${s.is_favourite ? "active" : ""}" data-fav="${esc(s.id)}" title="Favourite">${s.is_favourite ? "★" : "☆"}</button>
              <a class="route-link" target="_blank" rel="noopener noreferrer" href="${esc(safeUrl(s.nav_links.google))}" title="Route in Google Maps">↗</a>
            </span>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("tr[data-id]").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      if (e.target.closest("[data-fav], .route-link")) return;
      openDrawer(tr.dataset.id);
    });
  });

  tbody.querySelectorAll("[data-fav]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const res = await api(`/api/stations/${btn.dataset.fav}/favourite`, { method: "POST" });
      btn.classList.toggle("active", res.is_favourite);
      btn.textContent = res.is_favourite ? "★" : "☆";
      showToast(res.is_favourite ? "Added to favourites" : "Removed from favourites");
    });
  });
}

/* Station Detail Drawer */
async function openDrawer(stationId) {
  state.lastFocusedBeforeDrawer = document.activeElement;
  const isRemote = String(stationId).startsWith("remote-") || !!state.remoteLocation;
  const s = isRemote
    ? (state.stations.find((x) => x.id === stationId) || (state.remoteLocation?.stations || []).find((x) => x.id === stationId))
    : await api(`/api/stations/${encodeURIComponent(stationId)}`);
  if (!s) {
    showToast("Station details unavailable.");
    return;
  }
  document.getElementById("drawerTitleWrap").innerHTML = `
    <div class="station-cell">
      ${brandBadge(s.brand)}
      <div>
        <div class="st-name" id="drawerTitle" style="font-size:15px">${esc(s.name)}</div>
        <div class="st-addr">${esc(s.address)} · ${fmtKm(s.distance_km)}${s.distance_source === "straight" ? " (straight-line)" : ""}</div>
      </div>
    </div>
  `;

  const priceRows = Object.entries(s.all_observations || {})
    .map(([k, obsList]) => {
      const listHtml = (obsList || [])
        .map((v) => `
          <div class="drawer-price-row">
            <div>
              <strong>${FUEL_LABELS[k] || esc(k)}</strong>
              <div class="src-meta">${esc(PROVIDER_SHORT[v.provider] || v.provider)} · ${fmtAge(v.age_hours)} ${kindPill(v)}</div>
            </div>
            <div class="price-cell ${v.is_suspect ? "price-suspect" : ""}">${fmtSEK(v.price_sek, `SEK/${v.unit || "L"}`)}</div>
          </div>
        `)
        .join("");
      return listHtml;
    })
    .join("") || `<div class="muted-sm">No current prices for this station.</div>`;

  const body = document.getElementById("drawerBody");
  body.innerHTML = `
    <div class="nav-links">
      <a class="btn btn-primary btn-sm" target="_blank" rel="noopener noreferrer" href="${esc(safeUrl(s.nav_links?.google))}">Google Maps</a>
      <a class="btn btn-ghost btn-sm" target="_blank" rel="noopener noreferrer" href="${esc(safeUrl(s.nav_links?.apple))}">Apple Maps</a>
      <a class="btn btn-ghost btn-sm" target="_blank" rel="noopener noreferrer" href="${esc(safeUrl(s.nav_links?.waze))}">Waze</a>
      <button class="btn btn-ghost btn-sm" id="drawerLogBtn">+ Log fill</button>
    </div>
    <div>
      <h3 class="card-title" style="margin-bottom:8px">Current Prices</h3>
      <div class="drawer-prices">${priceRows}</div>
    </div>
    ${_buildDrawerDetourHtml(s, isRemote)}
    ${isRemote ? `<div class="muted-sm">Remote lookup station (not saved locally).</div>` : `
    <div>
      <h3 class="card-title" style="margin-bottom:8px">Report Pump Price Manually</h3>
      <form id="manualReportForm" class="inline-form">
        <select id="repFuel">
          <option value="bensin_95">95 / E10</option>
          <option value="bensin_98">98</option>
          <option value="diesel">Diesel</option>
          <option value="e85">E85</option>
          <option value="hvo100">HVO100</option>
        </select>
        <input type="number" id="repPrice" placeholder="kr/l" step="0.01" min="8" max="45" required />
        <button type="submit" class="btn btn-primary btn-sm">Save</button>
      </form>
    </div>
    <div id="drawerHistoryWrap" class="hidden">
      <h3 class="card-title" style="margin-bottom:8px">Station Price History</h3>
      <div style="height:170px"><canvas id="drawerHistoryChart"></canvas></div>
    </div>`}
  `;

  document.getElementById("drawerLogBtn").addEventListener("click", () => {
    closeDrawer();
    document.querySelector('.nav-tab[data-view="log"]').click();
    const selPrice = s.prices?.[state.fuel];
    const now = new Date();
    document.getElementById("flDate").value = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    document.getElementById("flStation").value = s.name;
    document.getElementById("flStation").dataset.stationId = isRemote ? "" : s.id;
    document.getElementById("flStation").dataset.brand = s.brand;
    document.getElementById("flFuel").value = state.fuel;
    document.getElementById("flPrice").value = selPrice ? selPrice.price_sek.toFixed(2) : "";
    document.getElementById("flLitres").focus();
  });

  if (!isRemote) {
    document.getElementById("manualReportForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fuel_type = document.getElementById("repFuel").value;
      const price_sek = parseFloat(document.getElementById("repPrice").value);
      try {
        await api("/api/reports", {
          method: "POST",
          body: JSON.stringify({ station_id: s.id, fuel_type, price_sek }),
        });
        showToast("Manual price saved!");
        await loadStations();
        await openDrawer(s.id);
      } catch (err) {
        showToast(`Error: ${err.message}`);
      }
    });

    const histKey = Object.keys(s.history || {})[0];
    if (histKey && s.history[histKey].length > 0 && await ensureCharts()) {
      document.getElementById("drawerHistoryWrap").classList.remove("hidden");
      const pts = s.history[histKey];
      if (state.drawerChart) state.drawerChart.destroy();
      state.drawerChart = new Chart(document.getElementById("drawerHistoryChart"), {
        type: "line",
        data: {
          labels: pts.map((p) => fmtDateTime(p.recorded_at)),
          datasets: [{
            label: FUEL_LABELS[histKey] || histKey,
            data: pts.map((p) => p.price_sek),
            borderColor: "#0f766e",
            backgroundColor: "rgba(15, 118, 110, 0.12)",
            fill: true,
            tension: 0.25,
          }],
        },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } } },
      });
    }
  }

  document.getElementById("drawerBackdrop").classList.remove("hidden");
  document.getElementById("stationDrawer").classList.remove("hidden");
  document.getElementById("drawerClose").focus();
}

function closeDrawer() {
  document.getElementById("drawerBackdrop").classList.add("hidden");
  document.getElementById("stationDrawer").classList.add("hidden");
  if (state.lastFocusedBeforeDrawer && typeof state.lastFocusedBeforeDrawer.focus === "function") {
    state.lastFocusedBeforeDrawer.focus();
  }
  state.lastFocusedBeforeDrawer = null;
}

/* History View v2 — Benchmarks, Tax Wedge, Events, Anomalies & Seasonality */
const HIST_CAT_COLORS = {
  swedish_policy: "#0f766e",
  geopolitics: "#e11d48",
  oil_opec: "#d97706",
  macro_fx: "#2563eb",
  detected_move: "#64748b",
};
const HIST_CAT_LABELS = {
  swedish_policy: "SE Policy",
  geopolitics: "Geopolitics",
  oil_opec: "Oil / OPEC",
  macro_fx: "Macro / FX",
  detected_move: "Detected",
};
const HIST_CONF_LABELS = {
  documented_cause: "Documented cause",
  contributing_factor: "Contributing factor",
  correlated_unverified: "Unverified move",
};

function _nearestLabel(labels, targetDate) {
  if (!labels.length || !targetDate) return null;
  let lo = 0, hi = labels.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (labels[mid] < targetDate) lo = mid + 1;
    else hi = mid;
  }
  return labels[lo];
}

function _safeHref(url) {
  if (!url || typeof url !== "string") return "#";
  return /^https?:\/\//i.test(url.trim()) ? url.trim() : "#";
}

function _cssVar(name, fallback) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

function _renderHistoryKpis(d) {
  const el = document.getElementById("historyKpis");
  const loc = d.local_summary;
  const nat = d.national_ref;
  const okq8 = d.latest_okq8;
  const pcKey = d.range === "all" ? "5y" : d.range;
  const pc = (d.period_changes || []).find((x) => x.key === pcKey) || (d.period_changes || []).slice(-1)[0];

  const localVal = loc ? fmtSEK(loc.median) : "—";
  const localMeta = loc ? `${fmtSEK(loc.min)} – ${fmtSEK(loc.max)} · ${loc.count} stations` : "No live local prices";

  let natDeltaHtml = "—";
  let natMeta = "Awaiting sync";
  if (nat) {
    if (nat.delta_vs_local_median !== null && nat.delta_vs_local_median !== undefined) {
      const sign = nat.delta_vs_local_median > 0 ? "+" : "";
      const cls = nat.delta_vs_local_median < 0 ? "price-cheap" : nat.delta_vs_local_median > 0 ? "price-high" : "";
      natDeltaHtml = `<span class="${cls}">${sign}${nat.delta_vs_local_median.toFixed(2)} kr/l</span>`;
    } else {
      natDeltaHtml = fmtSEK(nat.price_sek);
    }
    natMeta = `${esc(nat.label)}: ${fmtSEK(nat.price_sek)} (${esc(nat.obs_date)})`;
  }

  let chgVal = "—";
  let chgMeta = "Need more history";
  if (pc) {
    const sign = pc.delta_sek > 0 ? "+" : "";
    const cls = pc.delta_sek < 0 ? "price-cheap" : pc.delta_sek > 0 ? "price-high" : "";
    chgVal = `<span class="${cls}">${sign}${pc.delta_sek.toFixed(2)} kr/l</span>`;
    chgMeta = `${esc(pc.label)}: ${sign}${pc.delta_pct.toFixed(1)}% (${fmtSEK(pc.from_price)} → ${fmtSEK(pc.to_price)})`;
  }

  let fourthVal = "—";
  let fourthMeta = "Syncing benchmarks…";
  if (nat && nat.tax_share_pct != null) {
    fourthVal = `${Number(nat.tax_share_pct).toFixed(1)}% tax`;
    const ex = nat.price_excl_vat_sek != null ? `${nat.price_excl_vat_sek.toFixed(2)} kr/l ex-tax` : "";
    fourthMeta = `${ex}${okq8 ? ` · OKQ8: ${esc(okq8.obs_date)}` : ""}`;
  } else if (okq8) {
    fourthVal = okq8.price_excl_vat_sek != null ? `${okq8.price_excl_vat_sek.toFixed(2)} kr/l` : fmtSEK(okq8.price_sek);
    fourthMeta = okq8.price_excl_vat_sek != null ? `OKQ8 ex-VAT · ${esc(okq8.obs_date)}` : `OKQ8 B2B · ${esc(okq8.obs_date)}`;
  }

  el.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Local Pump Median</div>
      <div class="kpi-value">${localVal}</div>
      <div class="kpi-meta">${localMeta}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Local vs. National Ref</div>
      <div class="kpi-value">${natDeltaHtml}</div>
      <div class="kpi-meta">${natMeta}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Price Change</div>
      <div class="kpi-value">${chgVal}</div>
      <div class="kpi-meta">${chgMeta}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${nat && nat.tax_share_pct != null ? "National Tax Share" : "B2B Net Reference"}</div>
      <div class="kpi-value">${fourthVal}</div>
      <div class="kpi-meta">${fourthMeta}</div>
    </div>
  `;
}

function _renderEventDetail(ev) {
  const box = document.getElementById("histEventDetail");
  if (!ev) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const catLbl = HIST_CAT_LABELS[ev.category] || ev.category;
  const confLbl = HIST_CONF_LABELS[ev.confidence] || ev.confidence;
  const pm = ev.price_move;
  const moveStr = pm
    ? `${pm.step_1d ? `1d step: ${pm.step_1d.delta_sek > 0 ? "+" : ""}${pm.step_1d.delta_sek.toFixed(2)} kr/l · ` : ""}Window: ${pm.delta_sek > 0 ? "+" : ""}${pm.delta_sek.toFixed(2)} kr/l (${pm.pct > 0 ? "+" : ""}${pm.pct.toFixed(1)}%)`
    : "";
  const macroParts = [];
  if (ev.brent_change) macroParts.push(`Brent ${ev.brent_change.pct > 0 ? "+" : ""}${ev.brent_change.pct.toFixed(1)}%`);
  if (ev.usd_sek_change) macroParts.push(`USD/SEK ${ev.usd_sek_change.pct > 0 ? "+" : ""}${ev.usd_sek_change.pct.toFixed(1)}%`);

  const driversHtml = (ev.drivers || [])
    .map((dr) => `<span class="ev-driver-pill"><strong>${esc(dr.factor)}</strong>: ${esc(dr.detail || dr.role || "")}</span>`)
    .join("");
  const sourcesHtml = (ev.sources || [])
    .map((s) => `<a href="${esc(_safeHref(s.url))}" target="_blank" rel="noopener noreferrer">${esc(s.label)} ↗</a>`)
    .join("");

  box.innerHTML = `
    <div class="ev-detail-head">
      <div>
        <span class="cat-dot cat-${esc(ev.category)}" style="margin-right:6px"></span>
        <span class="ev-detail-title">${esc(ev.title)}</span>
        <span class="ev-badge ev-badge-${esc(ev.confidence)}" style="margin-left:8px">${esc(confLbl)}</span>
      </div>
      <button type="button" class="ev-close-btn" id="evDetailClose" aria-label="Close event details">×</button>
    </div>
    <div class="ev-detail-meta">
      <span>${esc(ev.date)}${ev.end_date ? ` → ${esc(ev.end_date)}` : ""}</span>
      <span>· ${esc(catLbl)}</span>
      ${moveStr ? `<span>· ${esc(moveStr)}</span>` : ""}
      ${macroParts.length ? `<span>· Macro: ${esc(macroParts.join(" · "))}</span>` : ""}
    </div>
    <p class="ev-detail-summary">${esc(ev.summary)}</p>
    ${driversHtml ? `<div class="ev-detail-drivers">${driversHtml}</div>` : ""}
    ${sourcesHtml ? `<div class="ev-detail-sources">${sourcesHtml}</div>` : ""}
  `;
  box.classList.remove("hidden");
  document.getElementById("evDetailClose").addEventListener("click", () => {
    state.historySelectedEventId = null;
    _renderEventDetail(null);
    document.querySelectorAll("#histEventChips .ev-chip").forEach((c) => c.classList.remove("selected"));
  });
}

function _renderHistoryCharts() {
  if (typeof Chart === "undefined") return;
  const d = state.historyData;
  if (!d) return;
  const muted = _cssVar("--text-muted", "#64748b");
  const border = _cssVar("--border", "#e4eae6");

  const okPts = d.series.okq8_b2b || [];
  const wobPts = d.series.eu_wob_d1 || [];
  const locPts = d.series.local_pump || [];
  const fillPts = state.historyShowFillups ? (d.series.fill_ups || []) : [];

  const labelSet = new Set();
  okPts.forEach((p) => labelSet.add(p.d));
  wobPts.forEach((p) => labelSet.add(p.d));
  locPts.forEach((p) => labelSet.add(p.d));
  fillPts.forEach((p) => labelSet.add(p.day));
  const labels = Array.from(labelSet).sort();

  const okMap = new Map(okPts.map((p) => [p.d, p.p]));
  const wobMap = new Map(wobPts.map((p) => [p.d, p.p]));
  const locMap = new Map(locPts.map((p) => [p.d, p.avg]));
  const fillMap = new Map();
  fillPts.forEach((p) => fillMap.set(p.day, p.pump_price_sek));

  const visibleEvents = (d.events || []).filter(
    (ev) => state.historyShowEvents && state.historyCats.has(ev.category)
  );

  // Build Chart.js annotation config (shaded policy bands + event lines)
  const annotations = {};
  if (state.historyShowEvents && window["chartjs-plugin-annotation"]) {
    visibleEvents.forEach((ev) => {
      const col = HIST_CAT_COLORS[ev.category] || "#64748b";
      const xStart = _nearestLabel(labels, ev.date);
      if (!xStart) return;
      if (ev.end_date) {
        const xEnd = _nearestLabel(labels, ev.end_date) || labels[labels.length - 1];
        annotations[`band_${ev.id}`] = {
          type: "box",
          xMin: xStart,
          xMax: xEnd,
          backgroundColor: `${col}18`,
          borderColor: `${col}55`,
          borderWidth: 1,
          drawTime: "beforeDatasetsDraw",
        };
      }
      if (ev.default_visible || ev.id === state.historySelectedEventId) {
        annotations[`line_${ev.id}`] = {
          type: "line",
          xMin: xStart,
          xMax: xStart,
          borderColor: ev.id === state.historySelectedEventId ? col : `${col}aa`,
          borderWidth: ev.id === state.historySelectedEventId ? 2.5 : 1.3,
          borderDash: ev.kind === "detected_anomaly" ? [3, 3] : [],
          click: () => {
            state.historySelectedEventId = ev.id;
            _renderEventDetail(ev);
            _renderEventChips(visibleEvents);
            _renderHistoryCharts();
          },
        };
      }
    });
  }

  const datasets = [];
  if (okPts.length) {
    datasets.push({
      label: "OKQ8 B2B list (incl. VAT)",
      data: labels.map((l) => (okMap.has(l) ? okMap.get(l) : null)),
      borderColor: "#059669",
      backgroundColor: "#059669",
      borderWidth: 2,
      pointRadius: 0,
      pointHoverRadius: 4,
      spanGaps: true,
      tension: 0.1,
    });
  }
  if (wobPts.length) {
    datasets.push({
      label: "SE avg · EU WOB (Mondays)",
      data: labels.map((l) => (wobMap.has(l) ? wobMap.get(l) : null)),
      borderColor: "#2563eb",
      backgroundColor: "#2563eb",
      borderWidth: 1.8,
      borderDash: [5, 4],
      pointRadius: 0,
      pointHoverRadius: 4,
      stepped: "after",
      spanGaps: true,
    });
  }
  if (locPts.length) {
    datasets.push({
      label: "Local Halmstad pump avg",
      data: labels.map((l) => (locMap.has(l) ? locMap.get(l) : null)),
      borderColor: "#d97706",
      backgroundColor: "#d97706",
      borderWidth: 2.2,
      pointRadius: locPts.length <= 30 ? 3.5 : 1.5,
      pointHoverRadius: 5,
      spanGaps: true,
    });
  }
  if (fillPts.length) {
    datasets.push({
      label: "My fill-ups (pump)",
      data: labels.map((l) => (fillMap.has(l) ? fillMap.get(l) : null)),
      borderColor: "#e11d48",
      backgroundColor: "#e11d48",
      showLine: false,
      pointRadius: 4.5,
      pointHoverRadius: 6,
      pointStyle: "circle",
    });
  }

  document.getElementById("historyMeta").textContent =
    `${labels.length} dates · OKQ8: ${okPts.length} · EU WOB: ${wobPts.length} · Local: ${locPts.length}` +
    (state.historyShowEvents ? ` · ${visibleEvents.length} events` : "");

  if (state.historyChart) state.historyChart.destroy();
  state.historyChart = new Chart(document.getElementById("historyChart"), {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      scales: {
        x: {
          ticks: { color: muted, maxTicksLimit: 10 },
          grid: { color: "transparent" },
        },
        y: {
          ticks: { color: muted, callback: (v) => `${Number(v).toFixed(1)} kr` },
          grid: { color: border },
        },
      },
      plugins: {
        legend: { labels: { color: muted, boxWidth: 14, font: { size: 12 } } },
        tooltip: {
          callbacks: {
            label: (ctx) => (ctx.parsed.y != null ? `${ctx.dataset.label}: ${ctx.parsed.y.toFixed(2)} kr/l` : null),
          },
        },
        annotation: { annotations },
      },
    },
  });

  _renderEventChips(visibleEvents);
  const selected = visibleEvents.find((e) => e.id === state.historySelectedEventId);
  _renderEventDetail(selected || null);

  // Tax Wedge chart (95 & Diesel only when toggled on)
  const taxCard = document.getElementById("histTaxCard");
  const taxPts = wobPts.filter((p) => p.net != null);
  if (state.historyShowTax && taxPts.length) {
    taxCard.classList.remove("hidden");
    const lastT = taxPts[taxPts.length - 1];
    document.getElementById("histTaxMeta").textContent =
      lastT.tax_pct != null ? `Latest: ${Number(lastT.tax_pct).toFixed(1)}% tax (${lastT.d})` : `${taxPts.length} weeks`;
    if (state.histTaxChart) state.histTaxChart.destroy();
    state.histTaxChart = new Chart(document.getElementById("histTaxChart"), {
      type: "line",
      data: {
        labels: taxPts.map((p) => p.d),
        datasets: [
          {
            label: "Net fuel & margin (ex-tax)",
            data: taxPts.map((p) => Number(p.net.toFixed(2))),
            backgroundColor: "rgba(5, 150, 105, 0.45)",
            borderColor: "#059669",
            borderWidth: 1.5,
            fill: true,
            pointRadius: 0,
            stack: "wedge",
          },
          {
            label: "Tax wedge (CO₂, energy & VAT)",
            data: taxPts.map((p) => Number(Math.max(0, p.p - p.net).toFixed(2))),
            backgroundColor: "rgba(217, 119, 6, 0.38)",
            borderColor: "#d97706",
            borderWidth: 1.5,
            fill: true,
            pointRadius: 0,
            stack: "wedge",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        scales: {
          x: { ticks: { color: muted, maxTicksLimit: 10 }, grid: { color: "transparent" } },
          y: { stacked: true, ticks: { color: muted, callback: (v) => `${Number(v).toFixed(0)} kr` }, grid: { color: border } },
        },
        plugins: {
          legend: { labels: { color: muted, boxWidth: 14, font: { size: 12 } } },
          tooltip: {
            callbacks: {
              label: (ctx) => `${ctx.dataset.label}: ${ctx.parsed.y.toFixed(2)} kr/l`,
            },
          },
        },
      },
    });
  } else {
    taxCard.classList.add("hidden");
    if (state.histTaxChart) {
      state.histTaxChart.destroy();
      state.histTaxChart = null;
    }
  }
}

function _renderEventChips(visibleEvents) {
  const wrap = document.getElementById("histEventChips");
  if (!state.historyShowEvents || !visibleEvents.length) {
    wrap.innerHTML = "";
    return;
  }
  wrap.innerHTML = visibleEvents
    .map((ev) => {
      const sel = ev.id === state.historySelectedEventId ? "selected" : "";
      return `<button type="button" class="ev-chip ${sel}" data-ev-id="${esc(ev.id)}">
        <span class="cat-dot cat-${esc(ev.category)}"></span>
        <span class="ev-chip-date">${esc(ev.date.slice(0, 7))}</span>
        <span>${esc(ev.title)}</span>
      </button>`;
    })
    .join("");
  wrap.querySelectorAll(".ev-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = btn.dataset.evId;
      state.historySelectedEventId = state.historySelectedEventId === id ? null : id;
      _renderHistoryCharts();
    });
  });
}

function _renderTimingAndSeasonality(d) {
  if (typeof Chart === "undefined") return;
  const muted = _cssVar("--text-muted", "#64748b");
  const border = _cssVar("--border", "#e4eae6");
  const srcKey = document.getElementById("weekdaySource").value;
  const wd = srcKey === "local_pump" ? d.timing.weekday_local : d.timing.weekday_okq8;
  const wdBox = document.getElementById("cheapestDayBox");
  const wdMeta = document.getElementById("weekdayMeta");

  if (state.weekdayChart) state.weekdayChart.destroy();
  if (wd && wd.available) {
    const pTxt = wd.friedman_p == null ? "Too few weeks for inference" : wd.friedman_p < 0.001 ? "p < 0.001" : `p = ${wd.friedman_p.toFixed(3)}`;
    wdMeta.textContent = `${wd.weeks_n} wks · ${pTxt} · spread ${wd.max_spread_tank_sek.toFixed(2)} SEK/${wd.tank_size_l.toFixed(0)} L`;
    const cheapestIdx = wd.cheapest.weekday;
    const priciestIdx = wd.priciest.weekday;
    state.weekdayChart = new Chart(document.getElementById("weekdayChart"), {
      type: "bar",
      data: {
        labels: wd.days.map((x) => (x.weekend_frozen ? `${x.short}*` : x.short)),
        datasets: [{
          label: "Dev vs. week avg (kr/l)",
          data: wd.days.map((x) => x.dev_sek),
          backgroundColor: wd.days.map((x) =>
            x.weekday === cheapestIdx ? "#059669" : x.weekday === priciestIdx ? "#e11d48" : "#64748b88"
          ),
          borderRadius: 6,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          x: { ticks: { color: muted }, grid: { color: "transparent" } },
          y: { ticks: { color: muted, callback: (v) => `${v > 0 ? "+" : ""}${Number(v).toFixed(3)}` }, grid: { color: border } },
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: (ctx) => {
                const row = wd.days[ctx.dataIndex];
                return [
                  `Dev: ${row.dev_sek > 0 ? "+" : ""}${row.dev_sek.toFixed(4)} kr/l (${row.tank_sek > 0 ? "+" : ""}${row.tank_sek.toFixed(2)} kr/${wd.tank_size_l.toFixed(0)} L)`,
                  `95% CI: [${row.ci_lo.toFixed(4)}, ${row.ci_hi.toFixed(4)}]`,
                  `P(below avg): ${row.prob_below_avg_pct.toFixed(1)}% · Changed: ${row.pct_days_changed.toFixed(1)}%`,
                ];
              },
            },
          },
        },
      },
    });
    const badge = wd.practical_impact === "weak" ? "Weak practical impact — " : "";
    const wkNote = srcKey === "okq8_b2b" ? " (*Sat/Sun list prices rarely change.)" : "";
    wdBox.textContent = `${badge}Rank #1: ${wd.cheapest.label} (${wd.cheapest.dev_sek > 0 ? "+" : ""}${wd.cheapest.dev_sek.toFixed(3)} kr/l, ${wd.cheapest.tank_sek.toFixed(2)} kr/${wd.tank_size_l.toFixed(0)} L). ${wd.note}${wkNote}`;
  } else {
    wdMeta.textContent = wd && wd.weeks_n ? `${wd.weeks_n}/5 complete wks` : "Collecting data";
    state.weekdayChart = null;
    wdBox.textContent = srcKey === "local_pump"
      ? `Collecting local Halmstad pump history (${d.sources.local_unique_days}/35+ days needed for 5 complete weeks). Switch to "OKQ8 list" to view 20-year weekday reference.`
      : "Awaiting benchmark sync.";
  }

  // Monthly Seasonality
  const se = d.timing.seasonality;
  const seMeta = document.getElementById("seasonalityMeta");
  const seBox = document.getElementById("seasonalityBox");
  if (state.seasonalityChart) state.seasonalityChart.destroy();
  if (se && se.available) {
    seMeta.textContent = `${se.from_year}–${se.to_year} (${se.years_n} yrs · ${se.source === "eu_wob_d1" ? "EU WOB" : "OKQ8"})`;
    state.seasonalityChart = new Chart(document.getElementById("seasonalityChart"), {
      type: "bar",
      data: {
        labels: se.months.map((m) => m.label),
        datasets: [{
          label: "% vs. annual avg",
          data: se.months.map((m) => m.dev_pct),
          backgroundColor: se.months.map((m) => (m.dev_pct <= 0 ? "rgba(5, 150, 105, 0.75)" : "rgba(225, 29, 72, 0.65)")),
          borderRadius: 5,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          x: { ticks: { color: muted }, grid: { color: "transparent" } },
          y: { ticks: { color: muted, callback: (v) => `${v > 0 ? "+" : ""}${Number(v).toFixed(1)}%` }, grid: { color: border } },
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: (ctx) => {
                const m = se.months[ctx.dataIndex];
                return `${m.dev_pct > 0 ? "+" : ""}${m.dev_pct.toFixed(2)}% [95% CI ${m.ci_lo.toFixed(2)}%, ${m.ci_hi.toFixed(2)}%]`;
              },
            },
          },
        },
      },
    });
    const st = se.summer_vs_winter_test;
    if (st) {
      const pTxt = st.p_value < 0.001 ? "p < 0.001" : `p = ${st.p_value.toFixed(3)}`;
      seBox.textContent = st.significant
        ? `Consistent seasonality: June averages ${st.diff_sek > 0 ? "+" : ""}${st.diff_sek.toFixed(2)} kr/l vs. adjacent Jan (${st.years_higher}/${st.years_total} yrs, ${pTxt}). Peak: ${se.peak_month.label} (${se.peak_month.dev_pct > 0 ? "+" : ""}${se.peak_month.dev_pct.toFixed(1)}%), trough: ${se.trough_month.label} (${se.trough_month.dev_pct.toFixed(1)}%). Context only.`
        : `No strong summer peak: June vs. adjacent Jan is ${st.diff_sek > 0 ? "+" : ""}${st.diff_sek.toFixed(2)} kr/l (${st.years_higher}/${st.years_total} yrs, ${pTxt}).`;
    } else {
      seBox.textContent = `Peak: ${se.peak_month.label} (${se.peak_month.dev_pct > 0 ? "+" : ""}${se.peak_month.dev_pct.toFixed(1)}%), trough: ${se.trough_month.label} (${se.trough_month.dev_pct.toFixed(1)}%). Context only.`;
    }
  } else {
    seMeta.textContent = "Awaiting data";
    state.seasonalityChart = null;
    seBox.textContent = "At least 3 complete calendar years are required for seasonality analysis.";
  }
}

function _renderPeriodTable(d) {
  const rows = d.period_changes || [];
  document.getElementById("periodTableMeta").textContent = rows.length
    ? `Reference: ${rows[0].source === "okq8_b2b" ? "OKQ8 B2B daily list" : "EU WOB SE avg"}`
    : "—";
  const tbody = document.getElementById("historyPeriodRows");
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No historical benchmark data yet. Click Sync to download.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map((r) => {
      const sign = r.delta_sek > 0 ? "+" : "";
      const cls = r.delta_sek < 0 ? "price-cheap" : r.delta_sek > 0 ? "price-high" : "";
      return `<tr>
        <td><strong>${esc(r.label)}</strong></td>
        <td>${fmtSEK(r.from_price)} <span class="muted-sm">(${esc(r.from_date)})</span></td>
        <td>${fmtSEK(r.to_price)} <span class="muted-sm">(${esc(r.to_date)})</span></td>
        <td class="${cls}"><strong>${sign}${r.delta_sek.toFixed(2)} kr/l</strong> (${sign}${r.delta_pct.toFixed(1)}%)</td>
        <td>${fmtSEK(r.min_price)} – ${fmtSEK(r.max_price)}</td>
      </tr>`;
    })
    .join("");
}

async function loadHistory() {
  const wp = document.getElementById("weekdayPeriod").value;
  const d = await api(
    `/api/history/dashboard?fuel=${encodeURIComponent(state.historyFuel)}&range=${encodeURIComponent(state.historyRange)}&weekday_period=${encodeURIComponent(wp)}`
  );
  state.historyData = d;
  _renderHistoryKpis(d);

  const cavBar = document.getElementById("historyCaveats");
  const msgs = [...(d.caveats || [])];
  if (d.sources.okq8_b2b?.last_error) msgs.push(`OKQ8 sync warning: ${d.sources.okq8_b2b.last_error}`);
  if (d.sources.eu_wob_d1?.last_error) msgs.push(`EU WOB sync warning: ${d.sources.eu_wob_d1.last_error}`);
  if (msgs.length) {
    cavBar.textContent = msgs.join(" · ");
    cavBar.classList.remove("hidden");
  } else {
    cavBar.classList.add("hidden");
  }

  document.getElementById("historyAttribution").textContent = d.sources.attribution || "";
  if (await ensureCharts()) {
    _renderHistoryCharts();
    _renderTimingAndSeasonality(d);
  } else {
    showToast("Charts unavailable. Period figures are still available below.");
  }
  _renderPeriodTable(d);
}

/* Savings View */
async function loadSavings() {
  const fuel = document.getElementById("savFuel").value;
  const tank = document.getElementById("savTank").value;
  const cons = (parseFloat(document.getElementById("savCons").value || "0.75") * 10).toFixed(2);
  const [olat, olon] = document.getElementById("savOriginPreset").value.split(",");
  const d = await api(`/api/savings?fuel=${fuel}&tank_size_l=${tank}&consumption_l_per_100km=${cons}&origin_lat=${olat}&origin_lon=${olon}`);

  const kpis = document.getElementById("savingsKpis");
  if (!d.best_net) {
    kpis.innerHTML = "";
    document.getElementById("savingsRows").innerHTML = `<tr><td colspan="7" class="empty-cell">No prices available for the selected fuel.</td></tr>`;
    return;
  }

  kpis.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Best Net Option</div>
      <div class="kpi-value kpi-value-sm">${esc(d.best_net.name)}</div>
      <div class="kpi-meta">${fmtSEK(d.best_net.price_sek)} · ${fmtKm(d.best_net.distance_km)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Total Fill-up Cost</div>
      <div class="kpi-value">${fmtSEK(d.best_net.total_refuel_cost_sek, "SEK")}</div>
      <div class="kpi-meta">${d.tank_size_l} L + ${fmtSEK(d.best_net.drive_cost_sek, "SEK")} drive</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Nearest Station</div>
      <div class="kpi-value kpi-value-sm">${esc(d.nearest_baseline.name)}</div>
      <div class="kpi-meta">${fmtSEK(d.nearest_baseline.price_sek)} · ${fmtKm(d.nearest_baseline.distance_km)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Net Savings</div>
      <div class="kpi-value price-cheap">${d.best_net.net_saving_vs_nearest_sek.toFixed(2)} SEK</div>
      <div class="kpi-meta">Compared to nearest station</div>
    </div>
  `;

  document.getElementById("savingsRows").innerHTML = d.items
    .map((x) => {
      const saveCls = x.net_saving_vs_nearest_sek > 0 ? "price-cheap" : x.net_saving_vs_nearest_sek < 0 ? "price-high" : "";
      const sign = x.net_saving_vs_nearest_sek > 0 ? "+" : "";
      const det = x.detour || {};
      const extraRt = det.extra_round_trip_km != null ? det.extra_round_trip_km : 0;
      const beOneWay = det.breakeven_extra_one_way_km;
      const detSub = x.is_nearest
        ? "baseline"
        : `${extraRt.toFixed(1)} km${beOneWay > 0 ? `<div class="src-meta">BE: +${beOneWay.toFixed(1)} km 1-way</div>` : ""}`;
      const effP = x.effective_price_sek != null ? x.effective_price_sek : x.price_sek;
      const grossNote = !x.is_nearest && det.gross_saving_sek != null
        ? `<div class="src-meta">Gross ${det.gross_saving_sek >= 0 ? "+" : ""}${det.gross_saving_sek.toFixed(0)} SEK</div>`
        : "";
      return `
        <tr>
          <td><strong>${esc(x.name)}</strong>${x.is_nearest ? ' <span class="kind-pill kind-pump">Nearest</span>' : ""}</td>
          <td class="num">${fmtKm(x.distance_km)}</td>
          <td class="num">${detSub}</td>
          <td class="num">${fmtSEK(effP)}</td>
          <td class="num">${fmtSEK(x.drive_cost_sek, "SEK")}</td>
          <td class="num"><strong>${fmtSEK(x.total_refuel_cost_sek, "SEK")}</strong></td>
          <td class="num"><strong class="${saveCls}">${sign}${x.net_saving_vs_nearest_sek.toFixed(2)} SEK</strong>${grossNote}</td>
        </tr>
      `;
    })
    .join("");
}

/* Settings & Data Sources View */
async function loadSettingsAndProviders() {
  const pData = await api("/api/providers");
  document.getElementById("corridorCard")?.classList.toggle("hidden", !pData.here_enabled);
  document.getElementById("providersGrid").innerHTML = pData.providers
    .map((p) => {
      const statusCls = !p.configured ? "status-warn" : p.last_error ? "status-err" : p.provides_prices ? "status-ok" : "status-warn";
      const statusTxt = !p.configured ? "Missing key" : p.last_error ? "Error" : p.provides_prices ? "Active" : "Metadata only";
      const pct = p.monthly_limit ? Math.min(100, Math.round((p.month_calls / p.monthly_limit) * 100)) : 0;
      return `
        <div class="card prov-card">
          <div class="prov-head">
            <strong>${esc(p.display_name)}</strong>
            <span class="status-dot ${statusCls}">● ${statusTxt}</span>
          </div>
          <div class="prov-stats">
            <span>Stations: <strong>${p.stations_returned}</strong></span>
            <span>Priced: <strong>${p.stations_with_prices}</strong></span>
            <span>Today: <strong>${p.today_calls}</strong></span>
            <span>Month: <strong>${p.month_calls}${p.monthly_limit ? " / " + p.monthly_limit : ""}</strong></span>
            <span>Latency: <strong>${p.last_latency_ms ? Math.round(p.last_latency_ms) + " ms" : "—"}</strong></span>
            <span>History: <strong>${p.history_allowed ? "Yes" : "No"}</strong></span>
          </div>
          ${p.monthly_limit ? `<div class="quota-bar"><div class="quota-fill" style="width:${pct}%"></div></div>` : ""}
          ${p.last_error ? `<div class="muted-sm" style="color:var(--high)">${esc(p.last_error)}</div>` : ""}
          <div class="prov-tos">${esc(p.tos_note)}</div>
        </div>
      `;
    })
    .join("");
}

/* Alerts View */
async function loadAlerts() {
  const aData = await api("/api/alerts");
  const evEl = document.getElementById("alertEventsList");
  if (evEl) {
    if (!aData.events || !aData.events.length) {
      evEl.innerHTML = `<div class="muted-sm">No alerts have triggered yet. Once enough price history accumulates and a drop hits your threshold, events will appear here.</div>`;
    } else {
      evEl.innerHTML = aData.events
        .map((ev) => {
          const fuelLbl = FUEL_LABELS[ev.fuel_type] || ev.fuel_type;
          const dropTxt = ev.drop_sek != null ? ` · −${fmtSEK(ev.drop_sek)}` : "";
          const when = ev.triggered_at ? new Date(ev.triggered_at).toLocaleString("sv-SE", { dateStyle: "short", timeStyle: "short" }) : "";
          const statusLbl = ev.delivery_status === "sent" ? "Sent" : ev.delivery_status === "failed" ? `Failed (${ev.last_delivery_error || "error"})` : ev.delivery_status || "—";
          return `
            <div class="alert-item" style="flex-direction:column;align-items:flex-start;gap:3px">
              <div style="width:100%;display:flex;justify-content:space-between;gap:8px">
                <strong>${esc(fuelLbl)} · ${fmtSEK(ev.price_sek)}${esc(dropTxt)}</strong>
                <span class="muted-sm">${esc(when)}</span>
              </div>
              <div class="muted-sm">${esc(ev.station_name)} · Delivery: ${esc(statusLbl)}</div>
            </div>`;
        })
        .join("");
    }
  }

  const al = document.getElementById("alertsList");
  if (!aData.alerts.length) {
    al.innerHTML = `<div class="muted-sm">No price alerts yet.</div>`;
  } else {
    al.innerHTML = aData.alerts
      .map((a) => {
        const fuelLbl = FUEL_LABELS[a.fuel_type] || a.fuel_type;
        const type = a.alert_type || "threshold";
        const isOn = Boolean(a.enabled);
        const cond = type === "drop_1d"
          ? `Drop ≥ ${fmtSEK(a.drop_sek)} in 1 day`
          : type === "drop_nd"
            ? `Drop ≥ ${fmtSEK(a.drop_sek)} in ${a.window_days || 3} days`
            : `≤ ${fmtSEK(a.threshold_sek)}`;
        const trig = a.last_triggered_price ? ` · Last: ${fmtSEK(a.last_triggered_price)}` : "";
        const cd = a.cooldown_hours ? ` · ${a.cooldown_hours}h cooldown` : "";
        return `
        <div class="alert-item" data-alert-id="${a.id}" data-alert-type="${type}" style="${isOn ? "" : "opacity:0.6;"}flex-wrap:wrap;gap:8px">
          <span>
            <strong>${esc(fuelLbl)}</strong> · ${esc(cond)}${esc(cd)}${esc(trig)}${isOn ? "" : " · <em>Paused</em>"}
          </span>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn btn-ghost btn-sm" data-edit-alert="${a.id}">Edit</button>
            <button type="button" class="btn btn-ghost btn-sm" data-toggle-alert="${a.id}" data-enabled="${isOn ? "1" : "0"}">${isOn ? "Pause" : "Resume"}</button>
            <button type="button" class="btn btn-ghost btn-sm" data-del-alert="${a.id}">Delete</button>
          </div>
          <div class="hidden" data-edit-panel="${a.id}" style="width:100%;display:flex;gap:6px;align-items:center;flex-wrap:wrap;padding-top:6px;border-top:1px solid var(--border)">
            ${type === "threshold"
              ? `<label class="muted-sm">Target (kr/l) <input type="number" data-field="threshold_sek" step="0.05" min="5.1" max="59.9" value="${esc(a.threshold_sek)}" style="width:82px" /></label>`
              : `<label class="muted-sm">Drop (kr/l) <input type="number" data-field="drop_sek" step="0.05" min="0.05" max="9.95" value="${esc(a.drop_sek)}" style="width:82px" /></label>`}
            ${type === "drop_nd"
              ? `<label class="muted-sm">Days <input type="number" data-field="window_days" step="1" min="2" max="14" value="${esc(a.window_days || 3)}" style="width:62px" /></label>`
              : ""}
            <label class="muted-sm">Cooldown (h) <input type="number" data-field="cooldown_hours" step="1" min="1" max="168" value="${esc(a.cooldown_hours || 24)}" style="width:64px" /></label>
            <button type="button" class="btn btn-primary btn-sm" data-save-alert="${a.id}">Save</button>
            <button type="button" class="btn btn-ghost btn-sm" data-cancel-alert="${a.id}">Cancel</button>
          </div>
        </div>`;
      })
      .join("");
    al.querySelectorAll("[data-edit-alert]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const panel = al.querySelector(`[data-edit-panel="${btn.dataset.editAlert}"]`);
        if (panel) panel.classList.toggle("hidden");
      });
    });
    al.querySelectorAll("[data-cancel-alert]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const panel = al.querySelector(`[data-edit-panel="${btn.dataset.cancelAlert}"]`);
        if (panel) panel.classList.add("hidden");
      });
    });
    al.querySelectorAll("[data-save-alert]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.saveAlert;
        const panel = al.querySelector(`[data-edit-panel="${id}"]`);
        const body = {};
        panel.querySelectorAll("input[data-field]").forEach((inp) => {
          const f = inp.dataset.field;
          const val = inp.value;
          if (val !== "") {
            body[f] = f === "window_days" || f === "cooldown_hours" ? parseInt(val, 10) : parseFloat(val);
          }
        });
        try {
          await api(`/api/alerts/${id}`, { method: "PATCH", body: JSON.stringify(body) });
          showToast("Alert updated");
          loadAlerts();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
    al.querySelectorAll("[data-toggle-alert]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const enabled = btn.dataset.enabled !== "1";
        try {
          await api(`/api/alerts/${btn.dataset.toggleAlert}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled }),
          });
          showToast(enabled ? "Alert resumed" : "Alert paused");
          loadAlerts();
        } catch (err) {
          showToast(`Error: ${err.message}`);
        }
      });
    });
    al.querySelectorAll("[data-del-alert]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/alerts/${btn.dataset.delAlert}`, { method: "DELETE" });
        loadAlerts();
      });
    });
  }
}

/* Events */
function bindEvents() {
  const localMapToggle = document.getElementById("localMapToggle");
  localMapToggle?.addEventListener("click", () => {
    if (typeof L === "undefined") {
      showToast("Map is temporarily unavailable");
      return;
    }
    const expanded = document.getElementById("localStationLayout").classList.toggle("show-mobile-map");
    localMapToggle.setAttribute("aria-expanded", String(expanded));
    localMapToggle.textContent = expanded ? "Hide map" : "Show map";
    if (expanded) state.map?.invalidateSize();
  });
  document.querySelectorAll("#fuelPills .pill").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll("#fuelPills .pill").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.fuel = b.dataset.fuel;
      loadStations();
    });
  });

  document.querySelectorAll("#historyFuelPills .pill").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll("#historyFuelPills .pill").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.historyFuel = b.dataset.fuel;
      loadHistory();
    });
  });

  ["brandFilter", "distanceFilter", "freshnessFilter", "maxPriceFilter", "favFilter", "includeNoPrice", "sortSelect"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => {
      if (id === "sortSelect") syncSortHeaders(document.getElementById("sortSelect").value);
      loadStations();
    });
  });

  document.querySelectorAll(".station-table .sort-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.sort;
      document.getElementById("sortSelect").value = key;
      syncSortHeaders(key);
      loadStations();
    });
  });
  document.querySelectorAll("#historyRangePills .pill").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll("#historyRangePills .pill").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.historyRange = b.dataset.range;
      loadHistory();
    });
  });
  document.getElementById("histToggleEvents").addEventListener("click", (e) => {
    state.historyShowEvents = !state.historyShowEvents;
    e.currentTarget.classList.toggle("active", state.historyShowEvents);
    _renderHistoryCharts();
  });
  document.getElementById("histToggleFillups").addEventListener("click", (e) => {
    state.historyShowFillups = !state.historyShowFillups;
    e.currentTarget.classList.toggle("active", state.historyShowFillups);
    _renderHistoryCharts();
  });
  document.getElementById("histToggleTax").addEventListener("click", (e) => {
    state.historyShowTax = !state.historyShowTax;
    e.currentTarget.classList.toggle("active", state.historyShowTax);
    _renderHistoryCharts();
  });
  document.querySelectorAll("#histCategoryFilters .cat-chip").forEach((b) => {
    b.addEventListener("click", () => {
      const cat = b.dataset.cat;
      if (state.historyCats.has(cat)) state.historyCats.delete(cat);
      else state.historyCats.add(cat);
      b.classList.toggle("active", state.historyCats.has(cat));
      _renderHistoryCharts();
    });
  });
  document.getElementById("weekdayPeriod").addEventListener("change", loadHistory);
  document.getElementById("weekdaySource").addEventListener("change", () => {
    if (state.historyData) _renderTimingAndSeasonality(state.historyData);
  });
  document.getElementById("histSyncBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Syncing…";
    try {
      await api("/api/history/sync", { method: "POST" });
      showToast("Historical benchmarks updated.");
      await loadHistory();
    } catch (err) {
      showToast(`Sync failed: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "Sync";
    }
  });
  ["savFuel", "savTank", "savCons", "savOriginPreset"].forEach((id) => {
    document.getElementById(id).addEventListener("change", loadSavings);
  });

  document.getElementById("drawerClose").addEventListener("click", closeDrawer);
  document.getElementById("drawerBackdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !document.getElementById("stationDrawer").classList.contains("hidden")) {
      closeDrawer();
    }
  });

  document.getElementById("refreshBtn").addEventListener("click", async () => {
    const btn = document.getElementById("refreshBtn");
    const icon = document.getElementById("refreshIcon");
    btn.disabled = true;
    icon.classList.add("spin");
    try {
      const res = await api("/api/refresh?manual=true", { method: "POST" });
      if (!res.ok) {
        showToast(res.message || "Refresh paused (cooldown)");
      } else {
        showToast("Prices refreshed!");
        await loadDashboard();
        await loadStations();
      }
    } catch (err) {
      showToast(`Refresh error: ${err.message}`);
    } finally {
      btn.disabled = false;
      icon.classList.remove("spin");
    }
  });

  const syncAlertInputs = () => {
    const type = document.getElementById("alertType")?.value || "drop_1d";
    document.getElementById("alertThreshold")?.classList.toggle("hidden", type !== "threshold");
    document.getElementById("alertDrop")?.classList.toggle("hidden", type === "threshold");
    document.getElementById("alertDays")?.classList.toggle("hidden", type !== "drop_nd");
  };
  document.getElementById("alertType")?.addEventListener("change", syncAlertInputs);
  syncAlertInputs();

  document.getElementById("alertForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fuel_type = document.getElementById("alertFuel").value;
    const alert_type = document.getElementById("alertType").value;
    const body = { fuel_type, alert_type };
    if (alert_type === "threshold") {
      const target = parseFloat(document.getElementById("alertThreshold").value);
      if (!Number.isFinite(target)) {
        showToast("Enter a target price (kr/l)");
        return;
      }
      body.threshold_sek = target;
    } else {
      const drop = parseFloat(document.getElementById("alertDrop").value);
      if (!Number.isFinite(drop) || drop < 0.05) {
        showToast("Enter a drop amount ≥ 0.05 kr/l");
        return;
      }
      body.drop_sek = drop;
      if (alert_type === "drop_nd") {
        body.window_days = parseInt(document.getElementById("alertDays").value, 10) || 3;
      }
    }
    try {
      await api("/api/alerts", { method: "POST", body: JSON.stringify(body) });
      document.getElementById("alertThreshold").value = "";
      showToast("Price alert created");
      loadAlerts();
    } catch (err) {
      showToast(`Error: ${err.message}`);
    }
  });

  document.getElementById("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = {
      origin_label: document.getElementById("setOriginLabel").value,
      origin_lat: parseFloat(document.getElementById("setOriginLat").value),
      origin_lon: parseFloat(document.getElementById("setOriginLon").value),
      tank_size_l: parseFloat(document.getElementById("setTank").value),
      consumption_l_per_100km: parseFloat(document.getElementById("setCons").value) * 10,
    };
    const newWh = document.getElementById("setWebhook").value.trim();
    if (newWh) body.webhook_url = newWh;
    try {
      await api("/api/settings", { method: "PATCH", body: JSON.stringify(body) });
      showToast("Settings saved");
      await loadDashboard();
      await loadStations();
    } catch (err) {
      showToast(`Error: ${err.message}`);
    }
  });

  document.getElementById("clearWebhookBtn")?.addEventListener("click", async () => {
    await api("/api/settings", { method: "PATCH", body: JSON.stringify({ webhook_url: "" }) });
    showToast("Webhook cleared");
    await loadDashboard();
  });

  document.getElementById("testWebhookBtn").addEventListener("click", async () => {
    const res = await api("/api/alerts/test-webhook", { method: "POST" });
    showToast(res.sent ? "Test notification sent!" : `Failed: ${res.error || "Configure and save a webhook URL first."}`);
  });

  document.getElementById("testTelegramBtn")?.addEventListener("click", async () => {
    const res = await api("/api/alerts/test-telegram", { method: "POST" });
    showToast(res.sent ? "Telegram test message sent!" : `Failed: ${res.error || "Configure Telegram env vars first."}`);
  });

  document.getElementById("discountProfileForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/discounts/profile", {
      method: "PATCH",
      body: JSON.stringify({
        memberships: {
          preem_member: document.getElementById("memPreem").checked,
          circlek_extra: document.getElementById("memCircleK").checked,
          ok_member: document.getElementById("memOK").checked,
          st1_mobility: document.getElementById("memSt1").checked,
        },
        cards: {
          preem_mastercard: document.getElementById("cardPreemMC").checked,
          carpay: document.getElementById("cardCarPay").checked,
          qstar_smartkort: document.getElementById("cardQstar").checked,
        },
        current_fuel_level_pct: parseFloat(document.getElementById("profFuelLvl").value || "15"),
        ingo_free_litres: parseFloat(document.getElementById("profIngoFree").value || "0"),
        tanka_bonus_balance_sek: parseFloat(document.getElementById("profTankaBonus").value || "0"),
        circlek_visits_90d: parseInt(document.getElementById("profCkVisits").value || "0", 10),
        circlek_welcome_remaining: parseInt(document.getElementById("profCkWelcome").value || "0", 10),
        circlek_registered_date: document.getElementById("profCkDate").value || null,
        include_cashback_in_ranking: document.getElementById("inclCashback").checked,
      }),
    });
    showToast("Discount profile saved!");
    await loadDashboard();
    await loadStations();
    await loadDiscounts();
  });

  document.getElementById("addRuleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = document.getElementById("ruleName").value.trim();
    const id = "custom-" + name.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 32) + "-" + Date.now().toString().slice(-4);
    await api("/api/discounts/rules", {
      method: "POST",
      body: JSON.stringify({
        id,
        brand: document.getElementById("ruleBrand").value,
        name,
        amount_sek: parseFloat(document.getElementById("ruleAmt").value),
        start_date: document.getElementById("ruleStart").value || null,
        end_date: document.getElementById("ruleEnd").value || null,
        station_type: document.getElementById("ruleType").value,
        stacking_mode: document.getElementById("ruleStack").value,
        verified: false,
        user_confirmed: true,
        enabled: true,
        is_annual_cashback: false,
        fuel_types: ["bensin_95", "bensin_98", "diesel", "e85", "hvo100"],
      }),
    });
    e.target.reset();
    showToast("Custom discount added!");
    await loadDiscounts();
    await loadStations();
  });

  document.getElementById("verifySourcesBtn").addEventListener("click", async () => {
    showToast("Checking official discount pages...");
    const res = await api("/api/discounts/verify-now", { method: "POST" });
    const changed = (res.checked || []).filter((x) => x.changed).length;
    showToast(`Checked ${res.checked?.length || 0} pages (${changed} changed).`);
    await loadDiscounts();
  });

  // On-demand Sweden Location Picker
  const originBtn = document.getElementById("originChip");
  const mobileLocBtn = document.getElementById("mobileLocBtn");
  const pop = document.getElementById("locPopover");
  const locInput = document.getElementById("locSearchInput");
  const locList = document.getElementById("locSuggestions");

  const openLocPopover = (e) => {
    e.stopPropagation();
    setMobileMenuOpen(false);
    pop.classList.toggle("hidden");
    if (!pop.classList.contains("hidden") && window.matchMedia("(min-width: 761px)").matches) {
      locInput.focus();
    }
  };
  originBtn.addEventListener("click", openLocPopover);
  mobileLocBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    setMobileMenuOpen(false);
    pop.classList.remove("hidden");
  });
  document.addEventListener("click", (e) => {
    if (!pop.contains(e.target) && !originBtn.contains(e.target) && !mobileLocBtn?.contains(e.target)) {
      pop.classList.add("hidden");
    }
  });

  const switchRemote = async (lat, lon, label) => {
    pop.classList.add("hidden");
    showToast(`Fetching live prices near ${label}...`);
    try {
      const res = await api("/api/location/lookup", {
        method: "POST",
        body: JSON.stringify({ lat, lon, label, radius_m: 15000, use_google: true }),
      });
      state.remoteLocation = res;
      setOriginLabels(label);
      document.getElementById("locResetBtn").classList.remove("hidden");
      locInput.value = "";
      locList.innerHTML = "";
      if (state.originMarker) state.originMarker.setLatLng([lat, lon]);
      showToast(`Found ${res.count} priced stations near ${label}`);
      await loadStations();
    } catch (err) {
      showToast(`Lookup failed: ${err.message}`);
    }
  };

  document.getElementById("locResetBtn").addEventListener("click", async () => {
    state.remoteLocation = null;
    pop.classList.add("hidden");
    document.getElementById("locResetBtn").classList.add("hidden");
    setOriginLabels(state.dashboard?.origin?.label || "Frösakull");
    if (state.map && state.dashboard?.origin) {
      state.map.setView([56.672, 12.835], 12);
      state.originMarker.setLatLng([state.dashboard.origin.lat, state.dashboard.origin.lon]);
    }
    await loadStations();
  });

  locInput.addEventListener("keydown", (e) => {
    const items = Array.from(locList.querySelectorAll(".loc-item"));
    if (e.key === "Escape") { pop.classList.add("hidden"); return; }
    if (!items.length) return;
    let idx = items.findIndex((el) => el.dataset.active === "1");
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (idx >= 0) items[idx].dataset.active = "";
      idx = (idx + 1) % items.length;
      items[idx].dataset.active = "1";
      items[idx].style.background = "var(--accent-soft)";
      items.forEach((el, i) => { if (i !== idx) el.style.background = ""; });
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (idx >= 0) items[idx].dataset.active = "";
      idx = (idx - 1 + items.length) % items.length;
      items[idx].dataset.active = "1";
      items[idx].style.background = "var(--accent-soft)";
      items.forEach((el, i) => { if (i !== idx) el.style.background = ""; });
    } else if (e.key === "Enter" && idx >= 0) {
      e.preventDefault();
      items[idx].click();
    }
  });

  // Explicit GPS ("Use my current location") button
  const gpsBtn = document.getElementById("locGpsBtn");
  gpsBtn?.addEventListener("click", () => {
    if (!navigator.geolocation) {
      locList.innerHTML = `<div class="muted-sm" style="padding:6px;color:var(--high)">Geolocation is not supported by this browser.</div>`;
      return;
    }
    const labelSpan = gpsBtn.querySelector("span");
    const origText = labelSpan ? labelSpan.textContent : "Use my current location";
    const resetBtn = () => {
      gpsBtn.disabled = false;
      if (labelSpan) labelSpan.textContent = origText;
    };
    gpsBtn.disabled = true;
    if (labelSpan) labelSpan.textContent = "Locating...";
    locList.innerHTML = `<div class="muted-sm" style="padding:6px">Requesting GPS location...</div>`;

    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        const lat = pos.coords.latitude;
        const lon = pos.coords.longitude;
        if (lat < 54 || lat > 70 || lon < 10 || lon > 25) {
          resetBtn();
          locList.innerHTML = `<div class="muted-sm" style="padding:6px;color:var(--high)">Your location (${lat.toFixed(2)}, ${lon.toFixed(2)}) is outside Sweden.</div>`;
          return;
        }
        let label = "My location";
        try {
          const rev = await api(`/api/location/reverse?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lon)}`);
          if (rev && rev.label) label = rev.label;
        } catch (_) {
          // Keep fallback label if reverse geocoding is unavailable
        }
        resetBtn();
        await switchRemote(lat, lon, label);
      },
      (err) => {
        resetBtn();
        let msg = "Could not get your location.";
        if (err.code === err.PERMISSION_DENIED) {
          msg = "Location permission denied. Allow location access in your browser settings.";
        } else if (err.code === err.POSITION_UNAVAILABLE) {
          msg = "GPS position unavailable right now.";
        } else if (err.code === err.TIMEOUT) {
          msg = "Location request timed out. Please try again.";
        }
        locList.innerHTML = `<div class="muted-sm" style="padding:6px;color:var(--high)">${esc(msg)}</div>`;
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 60000 }
    );
  });

  // Explicit submitted location search (respects public Nominatim usage policy — M13)
  document.getElementById("locSearchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = locInput.value.trim();
    if (q.length < 2) {
      locList.innerHTML = `<div class="muted-sm" style="padding:6px">Enter at least 2 characters.</div>`;
      return;
    }
    locList.innerHTML = `<div class="muted-sm" style="padding:6px">Searching...</div>`;
    try {
      const res = await api(`/api/location/search?q=${encodeURIComponent(q)}`);
      locList.innerHTML = (res.results || [])
        .map((item) => `<button type="button" class="loc-item" data-lat="${item.lat}" data-lon="${item.lon}" data-label="${esc(item.label)}">${esc(item.label)}<small>${esc(item.display_name)}</small></button>`)
        .join("") || `<div class="muted-sm" style="padding:6px">No Swedish locations found.</div>`;
      locList.querySelectorAll(".loc-item").forEach((b) => {
        b.addEventListener("click", () => switchRemote(parseFloat(b.dataset.lat), parseFloat(b.dataset.lon), b.dataset.label));
      });
    } catch (err) {
      locList.innerHTML = `<div class="muted-sm" style="padding:6px;color:var(--high)">Search failed: ${esc(err.message)}</div>`;
    }
  });

  // Fuel Log bindings
  document.querySelectorAll("#logPeriodPills .pill").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll("#logPeriodPills .pill").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.logPeriod = b.dataset.period;
      document.getElementById("logStart").value = "";
      document.getElementById("logEnd").value = "";
      loadFuelLog();
    });
  });
  ["logStart", "logEnd"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => {
      if (document.getElementById("logStart").value || document.getElementById("logEnd").value) {
        state.logPeriod = "custom";
      }
      loadFuelLog();
    });
  });

  // 2-of-3 live auto-calculation
  const solveLogFields = (changedId) => {
    const lEl = document.getElementById("flLitres");
    const pEl = document.getElementById("flPrice");
    const tEl = document.getElementById("flTotal");
    const l = parseFloat(lEl.value);
    const p = parseFloat(pEl.value);
    const t = parseFloat(tEl.value);
    if (changedId !== "flTotal" && l > 0 && p > 0) tEl.value = (l * p).toFixed(2);
    else if (changedId !== "flPrice" && l > 0 && t > 0) pEl.value = (t / l).toFixed(3);
    else if (changedId !== "flLitres" && p > 0 && t > 0) lEl.value = (t / p).toFixed(2);
  };
  ["flLitres", "flPrice", "flTotal"].forEach((id) => {
    document.getElementById(id).addEventListener("blur", () => solveLogFields(id));
  });

  document.getElementById("useMeasuredBtn").addEventListener("click", async () => {
    const fl = await api("/api/fuel-log");
    if (fl.avg_consumption_l_per_10km != null) {
      document.getElementById("savCons").value = fl.avg_consumption_l_per_10km.toFixed(2);
      showToast(`Using measured ${fl.avg_consumption_l_per_10km.toFixed(2)} L/10km`);
      loadSavings();
    } else {
      showToast("Not enough full-tank data yet.");
    }
  });

  document.getElementById("corridorForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const from_q = document.getElementById("corrFrom").value.trim();
    const to_q = document.getElementById("corrTo").value.trim();
    document.getElementById("corridorMeta").textContent = "Searching route...";
    const res = await api("/api/location/corridor", {
      method: "POST",
      body: JSON.stringify({ from_q, to_q, radius_m: 8000 }),
    });
    if (!res.ok) {
      document.getElementById("corridorMeta").textContent = res.error || "Route lookup failed.";
      return;
    }
    if (res.here_enabled === false) {
      document.getElementById("corridorMeta").textContent = res.coverage_note || "Route corridor pricing is currently unavailable.";
      document.getElementById("corridorResults").innerHTML = "";
      return;
    }
    document.getElementById("corridorMeta").textContent = `${res.from} → ${res.to} · ${res.route_km} km (${res.route_distance_source || "osrm"}) · ${res.stations.length} stops · ${res.here_calls} HERE calls. ${res.coverage_note || ""}`;
    document.getElementById("corridorResults").innerHTML = (res.stations || [])
      .map((s) => `
        <div class="chain-card">
          <div class="chain-name"><span class="chain-dot" style="background:${BRAND_COLORS[s.brand] || "#64748b"}"></span>${esc(s.name)}</div>
          ${s.prices.bensin_95 ? `<div class="chain-row"><span>95 / E10</span><strong>${s.prices.bensin_95.toFixed(2)} kr/l</strong></div>` : ""}
          ${s.prices.diesel ? `<div class="chain-row"><span>Diesel</span><strong>${s.prices.diesel.toFixed(2)} kr/l</strong></div>` : ""}
          <a href="${esc(safeUrl(s.nav_url))}" target="_blank" rel="noopener noreferrer" class="muted-sm" style="display:inline-block;margin-top:4px;color:var(--accent)">Route ↗</a>
        </div>
      `)
      .join("");
  });

  document.getElementById("parseReceiptBtn").addEventListener("click", async () => {
    const text = document.getElementById("receiptPasteInput").value.trim();
    if (!text) return;
    const res = await api("/api/fuel-log/parse-receipt", { method: "POST", body: JSON.stringify({ text }) });
    if (res.filled_at) document.getElementById("flDate").value = res.filled_at;
    if (res.station_name) document.getElementById("flStation").value = res.station_name;
    if (res.litres != null) document.getElementById("flLitres").value = res.litres;
    if (res.effective_price_sek != null) document.getElementById("flPrice").value = res.effective_price_sek;
    if (res.total_paid_sek != null) document.getElementById("flTotal").value = res.total_paid_sek;
    showToast(res.warnings?.length ? `Parsed with warning: ${res.warnings[0]}` : "Receipt parsed — review and click Save!");
  });

  // Photo OCR scanning (pump display, receipt, app screenshot, or dashboard)
  ["flDate", "flStation", "flFuel", "flOdo", "flLitres", "flPrice", "flTotal", "flDisc"].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", () => el.classList.remove("field-autofilled"));
    el.addEventListener("change", () => el.classList.remove("field-autofilled"));
  });

  document.getElementById("scanPhotosBtn")?.addEventListener("click", () => {
    if (state.scanBusy) return;
    const maxImgs = state.ocrStatus?.max_images || 2;
    if (state.scanImages.length >= maxImgs) {
      showToast(`Maximum ${maxImgs} photos attached. Clear one to add another.`);
      return;
    }
    const input = document.getElementById("scanPhotosInput");
    input.value = "";
    input.click();
  });

  document.getElementById("scanPhotosInput")?.addEventListener("change", async (e) => {
    const files = Array.from(e.target.files || []).filter((f) => f && (f.type || "").startsWith("image/"));
    if (!files.length) return;
    const maxImgs = state.ocrStatus?.max_images || 2;
    const room = Math.max(0, maxImgs - state.scanImages.length);
    if (!room) {
      showToast(`Maximum ${maxImgs} photos attached.`);
      return;
    }
    const picked = files.slice(0, room);
    const hadExisting = state.scanImages.length > 0;
    setScanStatus("is-loading", `Preparing ${picked.length} photo${picked.length > 1 ? "s" : ""}…`);
    const added = [];
    for (const file of picked) {
      try {
        const prepared = await prepareImageForOcr(file);
        state.scanImages.push(prepared);
        added.push(prepared);
      } catch (err) {
        setScanStatus("is-error", err.message || "Could not read image file.");
        return;
      }
    }
    renderScanThumbs();
    await runPhotoOcrScan(added, { merge: hadExisting });
  });

  document.getElementById("scanClearBtn")?.addEventListener("click", () => {
    clearScanState();
  });

  document.getElementById("flStation").addEventListener("input", (e) => {
    e.target.dataset.stationId = "";
    e.target.dataset.brand = "";
  });

  document.getElementById("flCancelEditBtn").addEventListener("click", () => {
    state.editingLogId = null;
    state.editingLogOriginal = null;
    document.getElementById("fuelLogForm").reset();
    clearScanState();
    document.getElementById("flFull").checked = true;
    document.getElementById("flSubmitBtn").textContent = "Save fill-up";
    document.getElementById("flCancelEditBtn").classList.add("hidden");
  });

  document.getElementById("fuelLogForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const stInput = document.getElementById("flStation");
    const fullPayload = {
      filled_at: document.getElementById("flDate").value || new Date().toISOString().slice(0, 16),
      station_id: stInput.dataset.stationId || null,
      station_name: stInput.value.trim(),
      brand: stInput.dataset.brand || stInput.value.split("·")[0].trim(),
      fuel_type: document.getElementById("flFuel").value,
      odometer_km: document.getElementById("flOdo").value ? parseFloat(document.getElementById("flOdo").value) : null,
      litres: document.getElementById("flLitres").value ? parseFloat(document.getElementById("flLitres").value) : null,
      effective_price_sek: document.getElementById("flPrice").value ? parseFloat(document.getElementById("flPrice").value) : null,
      total_paid_sek: document.getElementById("flTotal").value ? parseFloat(document.getElementById("flTotal").value) : null,
      discount_sek: parseFloat(document.getElementById("flDisc").value || "0"),
      is_full_tank: document.getElementById("flFull").checked,
      missed_previous: document.getElementById("flMissed").checked,
      notes: document.getElementById("flNotes").value.trim(),
      vehicle_id: document.getElementById("logVehicleFilter")?.value ? Number(document.getElementById("logVehicleFilter").value) : null,
    };
    try {
      if (state.editingLogId) {
        const orig = state.editingLogOriginal || {};
        const patch = {};
        for (const [k, v] of Object.entries(fullPayload)) {
          if (k !== "vehicle_id" && orig[k] !== v) patch[k] = v;
        }
        await api(`/api/fuel-log/${state.editingLogId}`, { method: "PATCH", body: JSON.stringify(patch) });
        showToast("Fill-up updated!");
      } else {
        await api("/api/fuel-log", { method: "POST", body: JSON.stringify(fullPayload) });
        showToast("Fill-up logged!");
      }
      state.editingLogId = null;
      state.editingLogOriginal = null;
      e.target.reset();
      clearScanState();
      stInput.dataset.stationId = "";
      stInput.dataset.brand = "";
      document.getElementById("flFull").checked = true;
      document.getElementById("flSubmitBtn").textContent = "Save fill-up";
      document.getElementById("flCancelEditBtn").classList.add("hidden");
      loadFuelLog();
      window.TankKollOwnership?.loadOverviewSummary?.();
    } catch (err) {
      showToast(`Error: ${err.message}`);
    }
  });

  document.getElementById("clearSamplesBtn").addEventListener("click", async () => {
    const res = await api("/api/fuel-log/samples", { method: "DELETE" });
    showToast(`Cleared ${res.deleted} sample entries.`);
    loadFuelLog();
  });

  document.getElementById("importCsvInput").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await fetch("./api/fuel-log/import.csv", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      const errNote = data.errors?.length ? ` First issue (row ${data.errors[0].row}): ${data.errors[0].error}` : "";
      showToast(`Imported ${data.imported} rows (${data.skipped} skipped).${errNote}`, 5000);
      loadFuelLog();
    } catch (err) {
      showToast(`CSV import failed: ${err.message}`, 5000);
    } finally {
      e.target.value = "";
    }
  });
}

/* Fuel Log Photo OCR helpers */
async function loadOcrStatus() {
  const bar = document.getElementById("scanPhotoBar");
  if (!bar) return;
  if (state.ocrStatus === null) {
    try {
      state.ocrStatus = await api("/api/fuel-log/ocr-status");
    } catch {
      state.ocrStatus = { enabled: false };
    }
  }
  bar.classList.toggle("hidden", !state.ocrStatus?.enabled);
}

function setScanStatus(kind, message, warnings = []) {
  const el = document.getElementById("scanStatus");
  if (!el) return;
  el.className = `scan-status ${kind || ""}`.trim();
  if (!kind && !message) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.classList.remove("hidden");
  const warnHtml = warnings.length
    ? `<ul>${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`
    : "";
  el.innerHTML = `<span>${esc(message)}</span>${warnHtml}`;
}

function clearScanState() {
  for (const img of state.scanImages) {
    if (img.preview_url) URL.revokeObjectURL(img.preview_url);
  }
  state.scanImages = [];
  state.scanBusy = false;
  const input = document.getElementById("scanPhotosInput");
  if (input) input.value = "";
  renderScanThumbs();
  setScanStatus("", "");
  document.querySelectorAll("#fuelLogForm .field-autofilled").forEach((el) => el.classList.remove("field-autofilled"));
}

function renderScanThumbs() {
  const wrap = document.getElementById("scanThumbsWrap");
  const list = document.getElementById("scanThumbs");
  const btnText = document.getElementById("scanPhotosBtnText");
  const maxImgs = state.ocrStatus?.max_images || 2;
  if (!wrap || !list) return;
  wrap.classList.toggle("hidden", state.scanImages.length === 0);
  if (btnText) {
    if (state.scanImages.length === 0) btnText.textContent = "Scan photo(s)";
    else if (state.scanImages.length < maxImgs) btnText.textContent = "Add 2nd photo";
    else btnText.textContent = "Max photos added";
  }
  list.innerHTML = state.scanImages
    .map(
      (img, idx) => `
      <div class="scan-thumb">
        <img src="${esc(img.preview_url)}" alt="Photo ${idx + 1}" />
        <button type="button" class="scan-thumb-rm" data-idx="${idx}" aria-label="Remove photo ${idx + 1}">×</button>
      </div>`
    )
    .join("");
  list.querySelectorAll(".scan-thumb-rm").forEach((btn) => {
    btn.addEventListener("click", () => {
      const i = parseInt(btn.dataset.idx, 10);
      const removed = state.scanImages.splice(i, 1)[0];
      if (removed?.preview_url) URL.revokeObjectURL(removed.preview_url);
      renderScanThumbs();
      if (!state.scanImages.length) setScanStatus("", "");
    });
  });
}

function readExifDateFromBuffer(buf) {
  // Minimal safe JPEG EXIF DateTimeOriginal (0x9003) / DateTime (0x0132) parser
  try {
    const view = new DataView(buf);
    if (view.byteLength < 12 || view.getUint16(0) !== 0xffd8) return "";
    let offset = 2;
    while (offset + 4 < view.byteLength) {
      const marker = view.getUint16(offset);
      if (marker === 0xffe1) {
        const len = view.getUint16(offset + 2);
        const start = offset + 4;
        if (start + 14 > view.byteLength) return "";
        const exifId = String.fromCharCode(
          view.getUint8(start),
          view.getUint8(start + 1),
          view.getUint8(start + 2),
          view.getUint8(start + 3)
        );
        if (exifId !== "Exif") return "";
        const tiff = start + 6;
        const little = view.getUint16(tiff) === 0x4949;
        const u16 = (p) => (p + 2 <= view.byteLength ? view.getUint16(p, little) : 0);
        const u32 = (p) => (p + 4 <= view.byteLength ? view.getUint32(p, little) : 0);
        const readStr = (p, count) => {
          if (p < 0 || p + count > view.byteLength) return "";
          let out = "";
          for (let i = 0; i < count; i++) {
            const c = view.getUint8(p + i);
            if (!c) break;
            out += String.fromCharCode(c);
          }
          return out;
        };
        const parseExifStr = (raw) => {
          const m = raw.match(/^(\d{4}):(\d{2}):(\d{2})\s+(\d{2}):(\d{2})/);
          return m ? `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}` : "";
        };
        const ifd0 = tiff + u32(tiff + 4);
        const entries = Math.min(u16(ifd0), 64);
        let exifIfd = 0;
        let fallbackDate = "";
        for (let i = 0; i < entries; i++) {
          const e = ifd0 + 2 + i * 12;
          const tag = u16(e);
          const count = u32(e + 4);
          if (tag === 0x8769) exifIfd = tiff + u32(e + 8);
          else if (tag === 0x0132 && count >= 16 && count <= 32) {
            fallbackDate = parseExifStr(readStr(tiff + u32(e + 8), count));
          }
        }
        if (exifIfd && exifIfd + 2 < view.byteLength) {
          const subCount = Math.min(u16(exifIfd), 64);
          for (let i = 0; i < subCount; i++) {
            const e = exifIfd + 2 + i * 12;
            const tag = u16(e);
            const count = u32(e + 4);
            if ((tag === 0x9003 || tag === 0x9004) && count >= 16 && count <= 32) {
              const dt = parseExifStr(readStr(tiff + u32(e + 8), count));
              if (dt) return dt;
            }
          }
        }
        return fallbackDate;
      }
      if ((marker & 0xff00) !== 0xff00) break;
      const segLen = view.getUint16(offset + 2);
      if (segLen < 2) break;
      offset += 2 + segLen;
    }
  } catch {}
  return "";
}

async function prepareImageForOcr(file) {
  let exifDate = "";
  if (file.type === "image/jpeg" || /\.jpe?g$/i.test(file.name || "")) {
    try {
      exifDate = readExifDateFromBuffer(await file.slice(0, 65536).arrayBuffer());
    } catch {}
  }
  let bitmap;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    throw new Error(`Could not decode "${file.name}". Try JPEG or PNG.`);
  }
  const maxDim = 1600;
  let w = bitmap.width;
  let h = bitmap.height;
  if (w > maxDim || h > maxDim) {
    const scale = maxDim / Math.max(w, h);
    w = Math.max(1, Math.round(w * scale));
    h = Math.max(1, Math.round(h * scale));
  }
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, w, h);
  ctx.drawImage(bitmap, 0, 0, w, h);
  if (bitmap.close) bitmap.close();

  const dataUrl = canvas.toDataURL("image/jpeg", 0.82);
  const b64 = dataUrl.split(",", 2)[1] || "";
  const blob = await new Promise((res) => canvas.toBlob(res, "image/jpeg", 0.7));
  const previewUrl = blob ? URL.createObjectURL(blob) : dataUrl;
  return { data_base64: b64, mime_type: "image/jpeg", preview_url: previewUrl, exif_date: exifDate };
}

function applyOcrResult(res, { merge = false } = {}) {
  const filledFields = [];
  const markFilled = (id, value, { onlyIfEmpty = false } = {}) => {
    const el = document.getElementById(id);
    if (!el || value == null || value === "") return;
    if (onlyIfEmpty && String(el.value || "").trim() !== "") return;
    el.value = value;
    el.classList.add("field-autofilled");
    filledFields.push(id);
  };

  const exifFallback = state.scanImages.map((i) => i.exif_date).find(Boolean) || "";
  if (res.filled_at) {
    markFilled("flDate", res.filled_at, { onlyIfEmpty: merge });
  } else if (exifFallback && !merge) {
    markFilled("flDate", exifFallback);
  }
  if (res.station_name) {
    const stEl = document.getElementById("flStation");
    if (!merge || !stEl.value.trim()) {
      markFilled("flStation", res.station_name);
      stEl.dataset.stationId = "";
      stEl.dataset.brand = res.brand || "";
    }
  }
  if (res.fuel_type) {
    const sel = document.getElementById("flFuel");
    if (Array.from(sel.options).some((o) => o.value === res.fuel_type)) {
      if (!merge || !sel.classList.contains("field-autofilled")) {
        sel.value = res.fuel_type;
        sel.classList.add("field-autofilled");
        filledFields.push("flFuel");
      }
    }
  }
  if (res.odometer_km != null) markFilled("flOdo", Math.round(res.odometer_km), { onlyIfEmpty: merge });
  if (res.litres != null) markFilled("flLitres", Number(res.litres).toFixed(2), { onlyIfEmpty: merge });
  if (res.effective_price_sek != null) markFilled("flPrice", Number(res.effective_price_sek).toFixed(3).replace(/0$/, ""), { onlyIfEmpty: merge });
  if (res.total_paid_sek != null) markFilled("flTotal", Number(res.total_paid_sek).toFixed(2), { onlyIfEmpty: merge });
  if (res.discount_sek != null && res.discount_sek > 0) markFilled("flDisc", Number(res.discount_sek).toFixed(2), { onlyIfEmpty: merge });

  const warnings = [...(res.warnings || [])];
  if (res.pump_price_sek != null && res.effective_price_sek != null && Math.abs(res.pump_price_sek - res.effective_price_sek) >= 0.02) {
    warnings.push(`Pump price was ${Number(res.pump_price_sek).toFixed(2)} kr/l; effective price ${Number(res.effective_price_sek).toFixed(2)} kr/l filled.`);
  }
  const sourceLabels = {
    pump_display: "pump display",
    receipt: "receipt",
    app_screenshot: "app screenshot",
    dashboard: "dashboard",
    unknown: "photo",
  };
  const srcTxt = (res.detected_sources || []).map((s) => sourceLabels[s] || s).join(" + ") || "photo";
  const sec = res.elapsed_ms ? ` (${(res.elapsed_ms / 1000).toFixed(1)} s)` : "";
  if (!filledFields.length) {
    setScanStatus("is-warn", `No fuel or odometer values could be read clearly from the ${srcTxt}${sec}. Try a closer, sharper photo.`, warnings);
    return;
  }
  const msg = `Filled ${filledFields.length} field${filledFields.length > 1 ? "s" : ""} from ${srcTxt}${sec} — review and click Save.`;
  setScanStatus(warnings.length ? "is-warn" : "is-ok", msg, warnings);
  showToast(warnings.length ? `Scanned with ${warnings.length} note${warnings.length > 1 ? "s" : ""} — please review.` : `Auto-filled ${filledFields.length} fields — review & save!`);
}

async function runPhotoOcrScan(imagesToSend, { merge = false } = {}) {
  if (!imagesToSend.length || state.scanBusy) return;
  state.scanBusy = true;
  const btn = document.getElementById("scanPhotosBtn");
  if (btn) btn.disabled = true;
  setScanStatus("is-loading", `Reading ${imagesToSend.length} photo${imagesToSend.length > 1 ? "s" : ""}…`);
  try {
    const res = await api("/api/fuel-log/scan-images", {
      method: "POST",
      body: JSON.stringify({
        images: imagesToSend.map((img) => ({ data_base64: img.data_base64, mime_type: img.mime_type })),
      }),
    });
    applyOcrResult(res, { merge });
  } catch (err) {
    setScanStatus("is-error", `Scan failed: ${err.message}`);
    showToast(`Scan error: ${err.message}`);
  } finally {
    state.scanBusy = false;
    if (btn) btn.disabled = false;
  }
}

/* Fuel Log View */
async function loadFuelLog() {
  loadOcrStatus();
  const now = new Date();
  if (!document.getElementById("flDate").value) {
    document.getElementById("flDate").value = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  }
  const params = new URLSearchParams({ period: state.logPeriod });
  const sd = document.getElementById("logStart").value;
  const ed = document.getElementById("logEnd").value;
  const lvid = document.getElementById("logVehicleFilter")?.value;
  if (sd) params.set("start_date", sd);
  if (ed) params.set("end_date", ed);
  if (lvid) params.set("vehicle_id", lvid);

  const d = await api(`/api/fuel-log?${params}`);
  document.getElementById("sampleNotice").classList.toggle("hidden", !d.has_sample_data);
  document.getElementById("clearSamplesBtn").classList.toggle("hidden", !d.has_sample_data);

  document.getElementById("logKpiCons").textContent = d.avg_consumption_l_per_10km != null ? `${d.avg_consumption_l_per_10km.toFixed(2)} L/10km` : "—";
  document.getElementById("logKpiConsMeta").textContent = `${d.consumption_series.length} full-tank intervals`;
  document.getElementById("logKpiMil").textContent = d.cost_per_mil_sek != null ? `${d.cost_per_mil_sek.toFixed(2)} kr/mil` : "—";
  document.getElementById("logKpiMilMeta").textContent = d.cost_per_km_sek != null ? `${d.cost_per_km_sek.toFixed(2)} kr/km` : "Need odometer span";
  document.getElementById("logKpiDist").textContent = `${d.distance_km.toFixed(0)} km`;
  document.getElementById("logKpiDistMeta").textContent = d.avg_distance_between_fills_km != null ? `Avg ${d.avg_distance_between_fills_km.toFixed(0)} km / fill` : "—";
  document.getElementById("logKpiSpend").textContent = `${d.spend_total_sek.toFixed(0)} kr`;
  document.getElementById("logKpiSpendMeta").textContent = d.weighted_avg_price_sek != null ? `Weighted avg ${d.weighted_avg_price_sek.toFixed(2)} kr/l` : "—";
  document.getElementById("logAnnualEst").textContent = d.estimated_annual_spend_sek != null
    ? `Est. ${d.estimated_annual_spend_sek.toFixed(0)} SEK/year${d.estimated_annual_spend_span_days ? ` (${d.estimated_annual_spend_span_days}d span)` : ""}`
    : "";
  document.getElementById("logDiscountSummary").textContent = `Total discounts saved: ${d.discount_total_sek.toFixed(2)} SEK`;
  document.getElementById("logCount").textContent = d.count;

  const anom = document.getElementById("logAnomalies");
  if (d.anomalies?.length) {
    anom.classList.remove("hidden");
    anom.innerHTML = d.anomalies.map((a) => `⚠ ${esc(a.date)}: ${esc(a.message)}`).join("<br>");
  } else {
    anom.classList.add("hidden");
  }

  if (await ensureCharts()) {
    // Monthly spend + distance chart
    if (state.logSpendChart) state.logSpendChart.destroy();
    state.logSpendChart = new Chart(document.getElementById("logSpendChart"), {
      type: "bar",
      data: {
        labels: d.monthly_series.map((m) => m.month),
        datasets: [
          { label: "Spend (SEK)", data: d.monthly_series.map((m) => m.spend_sek), backgroundColor: "#059669", yAxisID: "y" },
          { label: "Distance (km)", data: d.monthly_series.map((m) => m.distance_km), type: "line", borderColor: "#0284c7", tension: 0.25, yAxisID: "y1" },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          y: { beginAtZero: true, title: { display: true, text: "SEK" } },
          y1: { beginAtZero: true, position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "km" } },
        },
      },
    });

    // Consumption trend chart (L/10km)
    if (state.logConsChart) state.logConsChart.destroy();
    state.logConsChart = new Chart(document.getElementById("logConsChart"), {
      type: "line",
      data: {
        labels: d.consumption_series.map((c) => c.date),
        datasets: [{ label: "L/10km", data: d.consumption_series.map((c) => c.l_per_10km), borderColor: "#059669", backgroundColor: "rgba(5,150,105,0.12)", fill: true, tension: 0.25 }],
      },
      options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } } },
    });

    // Your Price vs. Halmstad Benchmark chart
    if (state.logPriceCmpChart) state.logPriceCmpChart.destroy();
    const cmpPts = d.price_comparison_series || [];
    state.logPriceCmpChart = new Chart(document.getElementById("logPriceCmpChart"), {
      type: "line",
      data: {
        labels: cmpPts.map((p) => p.date),
        datasets: [
          { label: "Your paid (kr/l)", data: cmpPts.map((p) => p.actual_sek), borderColor: "#059669", tension: 0.2 },
          { label: "Local avg (kr/l)", data: cmpPts.map((p) => p.local_avg_sek), borderColor: "#f59e0b", borderDash: [4, 4], spanGaps: true, tension: 0.2 },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false },
    });

  }

  // Brand breakdown
  document.getElementById("logBrandGrid").innerHTML = (d.by_brand || [])
    .map((b) => `
      <div class="chain-card">
        <div class="chain-name"><span class="chain-dot" style="background:${BRAND_COLORS[b.brand] || "#64748b"}"></span>${esc(b.brand)}</div>
        <div class="chain-row"><span>Spend (${b.fills} fills)</span><strong>${b.spend_sek.toFixed(0)} SEK</strong></div>
        <div class="chain-row"><span>Volume / Avg</span><strong>${b.litres.toFixed(1)} L · ${b.avg_price_sek ? b.avg_price_sek.toFixed(2) : "—"}</strong></div>
        ${b.discount_sek > 0 ? `<div class="chain-row"><span>Discounts</span><strong class="price-cheap">-${b.discount_sek.toFixed(2)} SEK</strong></div>` : ""}
      </div>
    `)
    .join("");

  // Table
  document.getElementById("logRows").innerHTML = (d.entries_enriched || [])
    .map((r) => `
      <tr>
        <td>${esc((r.filled_at || "").slice(0, 10))}${r.is_sample ? ' <span class="kind-pill kind-recommended">Sample</span>' : ""}</td>
        <td><strong>${esc(r.station_name || r.brand)}</strong>${!r.is_full_tank ? ' <span class="kind-pill kind-pump">Partial</span>' : ""}${r.missed_previous ? ' <span class="kind-pill kind-suspect">Gap</span>' : ""}${(r.notes || "").toLowerCase().includes("pending") ? ' <span class="kind-pill kind-recommended">Pending</span>' : ""}${r.notes ? `<div class="src-meta">${esc(r.notes)}</div>` : ""}</td>
        <td class="num">${r.odometer_km != null ? r.odometer_km.toFixed(0) : "—"}</td>
        <td class="num">${r.litres.toFixed(2)}</td>
        <td class="num">${r.effective_price_sek.toFixed(2)}${r.discount_sek > 0 ? `<div class="cb-note">-${r.discount_sek.toFixed(0)} SEK</div>` : ""}</td>
        <td class="num"><strong>${r.total_paid_sek.toFixed(2)}</strong></td>
        <td class="num">${r.consumption_l_per_10km != null ? `<strong>${r.consumption_l_per_10km.toFixed(2)}</strong>` : (!r.is_full_tank ? '<span class="muted-sm">→ full</span>' : '<span class="muted-sm">base</span>')}</td>
        <td class="actions-col"><span class="row-actions"><button class="btn btn-ghost btn-sm" data-edit-log="${r.id}">Edit</button><button class="btn btn-ghost btn-sm" data-del-log="${r.id}">Del</button></span></td>
      </tr>
    `)
    .join("") || `<tr><td colspan="8" class="empty-cell">No fill-ups logged yet.</td></tr>`;

  document.querySelectorAll("[data-edit-log]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.dataset.editLog);
      const r = (d.entries_enriched || []).find((x) => x.id === id);
      if (!r) return;
      state.editingLogId = id;
      state.editingLogOriginal = {
        filled_at: (r.filled_at || "").slice(0, 16),
        station_id: r.station_id || null,
        station_name: (r.station_name || r.brand || "").trim(),
        brand: r.brand || (r.station_name || "").split("·")[0].trim(),
        fuel_type: r.fuel_type || "bensin_95",
        odometer_km: r.odometer_km ?? null,
        litres: r.litres,
        effective_price_sek: r.effective_price_sek,
        total_paid_sek: r.total_paid_sek,
        discount_sek: r.discount_sek || 0,
        is_full_tank: !!r.is_full_tank,
        missed_previous: !!r.missed_previous,
        notes: r.notes || "",
      };
      document.getElementById("flDate").value = state.editingLogOriginal.filled_at;
      const stEl = document.getElementById("flStation");
      stEl.value = r.station_name || r.brand || "";
      stEl.dataset.stationId = r.station_id || "";
      stEl.dataset.brand = r.brand || "";
      document.getElementById("flFuel").value = r.fuel_type || "bensin_95";
      document.getElementById("flOdo").value = r.odometer_km ?? "";
      document.getElementById("flLitres").value = r.litres;
      document.getElementById("flPrice").value = r.effective_price_sek;
      document.getElementById("flTotal").value = r.total_paid_sek;
      document.getElementById("flDisc").value = r.discount_sek || 0;
      document.getElementById("flFull").checked = !!r.is_full_tank;
      document.getElementById("flMissed").checked = !!r.missed_previous;
      document.getElementById("flNotes").value = r.notes || "";
      document.getElementById("flSubmitBtn").textContent = "Save changes";
      document.getElementById("flCancelEditBtn").classList.remove("hidden");
      document.getElementById("fuelLogForm").scrollIntoView({ behavior: "smooth", block: "center" });
    });
  });

  document.querySelectorAll("[data-del-log]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/fuel-log/${btn.dataset.delLog}`, { method: "DELETE" });
      showToast("Fill-up deleted");
      loadFuelLog();
    });
  });
}

/* Discounts View */
function syncSortHeaders(activeKey) {
  document.querySelectorAll(".station-table th.sortable").forEach((th) => {
    const isActive = th.dataset.sort === activeKey;
    th.classList.toggle("sort-active", isActive);
    th.setAttribute("aria-sort", isActive ? (activeKey === "updated" ? "descending" : "ascending") : "none");
    const ind = th.querySelector(".sort-ind");
    if (ind) ind.textContent = isActive ? (activeKey === "updated" ? "↓" : "↑") : "";
  });
}

async function loadDiscounts() {
  const d = await api("/api/discounts");
  const p = d.profile;
  document.getElementById("fillLitresHint").textContent = `Est. fill-up volume: ${d.fill_litres} L`;
  document.getElementById("memPreem").checked = !!p.memberships?.preem_member;
  document.getElementById("memCircleK").checked = !!p.memberships?.circlek_extra;
  document.getElementById("memOK").checked = !!p.memberships?.ok_member;
  document.getElementById("memSt1").checked = !!p.memberships?.st1_mobility;
  document.getElementById("cardPreemMC").checked = !!p.cards?.preem_mastercard;
  document.getElementById("cardCarPay").checked = !!p.cards?.carpay;
  document.getElementById("cardQstar").checked = !!p.cards?.qstar_smartkort;
  document.getElementById("inclCashback").checked = !!p.include_cashback_in_ranking;
  document.getElementById("profFuelLvl").value = p.current_fuel_level_pct ?? 15;
  document.getElementById("profIngoFree").value = p.ingo_free_litres ?? 0;
  document.getElementById("profTankaBonus").value = p.tanka_bonus_balance_sek ?? 0;
  document.getElementById("profCkVisits").value = p.circlek_visits_90d ?? 0;
  document.getElementById("profCkWelcome").value = p.circlek_welcome_remaining ?? 0;
  document.getElementById("profCkDate").value = p.circlek_registered_date || "";

  document.getElementById("discountRulesRows").innerHTML = (d.rules || [])
    .map((r) => {
      const val = r.amount_sek != null ? `${Number(r.amount_sek).toFixed(2)}` : (r.percent != null ? `${r.percent}%` : "Unknown");
      const status = r.verified
        ? `<span class="kind-pill kind-pump">Verified</span>`
        : r.user_confirmed
          ? `<span class="kind-pill kind-manual">Custom</span>`
          : `<span class="kind-pill kind-recommended">Unverified</span>`;
      const dates = r.start_date || r.end_date ? `${r.start_date || ""} → ${r.end_date || ""}` : "Ongoing";
      const src = r.source_url ? ` <a href="${esc(safeUrl(r.source_url))}" target="_blank" rel="noopener noreferrer" class="muted-sm">source ↗</a>` : "";
      return `
        <tr>
          <td><strong>${esc(r.name)}</strong>${src}<div class="src-meta">${esc(r.notes || "")}</div></td>
          <td>${esc(r.brand)}</td>
          <td class="num"><strong>${val}</strong>${r.is_annual_cashback ? '<div class="cb-note">annual</div>' : ""}</td>
          <td><div>${esc(dates)}</div><div class="src-meta">${esc(r.station_type || "all")}</div></td>
          <td>${status}</td>
          <td class="actions-col">
            ${r.id.startsWith("custom-") ? `<button class="btn btn-ghost btn-sm" data-del-rule="${esc(r.id)}">Del</button>` : ""}
          </td>
        </tr>
      `;
    })
    .join("");

  document.querySelectorAll("[data-del-rule]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/discounts/rules/${btn.dataset.delRule}`, { method: "DELETE" });
      showToast("Rule deleted");
      loadDiscounts();
    });
  });
}

/* ============================================================
   MY VEHICLE — Personalized Fuel Cost Dashboard & Detour Check
   ============================================================ */

function _srcBadge(src) {
  const map = {
    official: ["Official", "src-badge-official"],
    fuel_log: ["Real (Fuel Log)", "src-badge-fuel_log"],
    user_real: ["Real (User)", "src-badge-user_real"],
    user: ["User override", "src-badge-user"],
    missing: ["Missing", "src-badge-missing"],
  };
  const [lbl, cls] = map[src] || ["Source", "src-badge-neutral"];
  return `<span class="src-badge ${cls}">${esc(lbl)}</span>`;
}

function _buildDrawerDetourHtml(station, isRemote) {
  if (isRemote) return "";
  const fuel = state.fuel;
  const sp = station.prices?.[fuel];
  if (!sp || sp.is_suspect) return "";
  const pool = (state.stations || []).filter((x) => x.prices?.[fuel] && !x.prices[fuel].is_suspect);
  if (pool.length < 2) return "";
  const nearest = pool.reduce((a, b) => (a.distance_km < b.distance_km ? a : b));
  if (nearest.id === station.id) {
    return `<div class="drawer-detour-box"><strong>Nearest station baseline</strong><span class="muted-sm">This is the closest priced station (${fmtKm(station.distance_km)}) for ${esc(FUEL_LABELS[fuel] || fuel)}.</span></div>`;
  }
  const activeV = state.vehicleData?.active_vehicle;
  const cons = activeV?.effective_cons_l100 || state.dashboard?.settings?.consumption_l_per_100km || 7.5;
  const tank = activeV?.tank_litres || state.dashboard?.settings?.tank_size_l || 60;
  const fillL = activeV?.metrics?.fill_litres || Math.round(tank * 0.75);
  const stEff = station.discount?.effective_price_sek ?? sp.price_sek;
  const baseEff = nearest.discount?.effective_price_sek ?? nearest.prices[fuel].price_sek;
  const extra1w = Math.max(0, (station.distance_km || 0) - (nearest.distance_km || 0));
  const extraRt = extra1w * 2;
  const diff = baseEff - stEff;
  const gross = diff * fillL;
  const driveCost = extraRt * (cons / 100) * stEff;
  const net = gross - driveCost;
  const costPerRtKm = (cons / 100) * stEff;
  const be1w = gross > 0 && costPerRtKm > 0 ? gross / costPerRtKm / 2 : 0;
  const verdict = gross <= 0 ? ["More expensive", "price-high"] : net > 1 ? ["Worth the detour", "price-cheap"] : net >= -1 ? ["Roughly break-even", ""] : ["Not worth the detour", "price-high"];
  return `
    <div class="drawer-detour-box">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <strong>Detour check vs ${esc(nearest.name)}</strong>
        <strong class="${verdict[1]}">${verdict[0]}</strong>
      </div>
      <div class="detour-meta-grid">
        <div class="detour-meta-item"><span>Total dist.</span><strong>${fmtKm(station.distance_km)}</strong></div>
        <div class="detour-meta-item"><span>Extra RT detour</span><strong>+${extraRt.toFixed(1)} km</strong></div>
        <div class="detour-meta-item"><span>Gross (${fillL.toFixed(0)} L)</span><strong>${gross >= 0 ? "+" : ""}${gross.toFixed(0)} SEK</strong></div>
        <div class="detour-meta-item"><span>Detour fuel</span><strong>−${driveCost.toFixed(1)} SEK</strong></div>
        <div class="detour-meta-item"><span>Net saving</span><strong class="${net > 0 ? "price-cheap" : net < 0 ? "price-high" : ""}">${net >= 0 ? "+" : ""}${net.toFixed(1)} SEK</strong></div>
        <div class="detour-meta-item"><span>Break-even</span><strong>${be1w > 0 ? `+${be1w.toFixed(1)} km 1-way` : "—"}</strong></div>
      </div>
    </div>`;
}

function _fmtSekInt(v) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return `${Math.round(Number(v)).toLocaleString("sv-SE").replace(/\u00a0/g, " ")} SEK`;
}

async function loadVehicles() {
  try {
    const d = await api("/api/my-vehicles");
    state.vehicleData = d;
    renderVehicleDashboard();
  } catch (err) {
    showToast(`Failed to load vehicles: ${err.message}`);
  }
}

function renderVehicleDashboard() {
  const d = state.vehicleData;
  if (!d) return;
  const switcher = document.getElementById("vehSwitcher");
  const headerBody = document.getElementById("vehHeaderBody");
  const emptyState = document.getElementById("vehEmptyState");
  const dashBody = document.getElementById("vehDashboardBody");
  const editBtn = document.getElementById("vehEditBtn");
  const delBtn = document.getElementById("vehDeleteBtn");

  const list = d.vehicles || [];
  const active = d.active_vehicle;

  switcher.innerHTML = list.length
    ? list.map((v) => `<button type="button" class="veh-pill ${active && v.id === active.id ? "active" : ""}" data-veh-id="${v.id}">${esc(v.nickname || `${v.make} ${v.model}`)}${v.year ? ` (${v.year})` : ""}</button>`).join("")
    : `<span class="muted-sm">No saved vehicles yet</span>`;

  switcher.querySelectorAll("[data-veh-id]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/my-vehicles/${btn.dataset.vehId}/activate`, { method: "POST" });
        await loadVehicles();
        showToast("Switched active vehicle");
      } catch (err) {
        showToast(`Error: ${err.message}`);
      }
    });
  });

  if (!active) {
    headerBody.innerHTML = "";
    emptyState.classList.remove("hidden");
    dashBody.classList.add("hidden");
    editBtn.classList.add("hidden");
    delBtn.classList.add("hidden");
    return;
  }

  emptyState.classList.add("hidden");
  dashBody.classList.remove("hidden");
  editBtn.classList.remove("hidden");
  delBtn.classList.remove("hidden");

  const title = active.nickname || `${active.make} ${active.model}`;
  const subParts = [
    active.nickname ? `${active.make} ${active.model}` : null,
    active.year || null,
    active.variant || null,
    active.power_hp ? `${active.power_hp} hp` : null,
  ].filter(Boolean);
  const grades = (active.supported_fuels || []).map((g) => `<span class="src-badge src-badge-neutral">${esc(g)}</span>`).join("");
  headerBody.innerHTML = `
    <div class="veh-header-row">
      <div>
        <h2 class="veh-title">${esc(title)}</h2>
        <div class="veh-subtitle">${esc(subParts.join(" · "))}</div>
        <div class="veh-badges">
          <span class="src-badge src-badge-official">${esc(active.fuel_type_label)}</span>
          ${grades}
          ${active.is_custom ? `<span class="src-badge src-badge-user">Manual entry</span>` : `<span class="src-badge src-badge-neutral">Catalog</span>`}
          ${active.tank_litres == null ? `<span class="src-badge src-badge-missing">Tank capacity missing — enter below</span>` : ""}
          ${active.effective_cons_l100 == null ? `<span class="src-badge src-badge-missing">Consumption missing — enter below</span>` : ""}
        </div>
      </div>
      <div class="muted-sm" style="text-align:right">
        <div>Active tracker fuel: <strong>${esc(FUEL_LABELS[active.tracker_fuel] || active.tracker_fuel)}</strong></div>
        ${active.reference_prices?.local_cheapest_station ? `<div>Cheapest nearby: <strong>${esc(active.reference_prices.local_cheapest_station.name)}</strong> (${active.reference_prices.local_cheapest_sek.toFixed(2)} kr/l)</div>` : ""}
      </div>
    </div>
  `;

  // Hydrate interactive controls
  const dist = active.annual_distance_km ?? 15000;
  document.getElementById("vehDistSlider").value = Math.min(50000, dist);
  document.getElementById("vehDistInput").value = dist;
  document.getElementById("vehConsInput").value = active.effective_cons_l100 ?? "";
  document.getElementById("vehPriceInput").value = active.reference_prices?.active_price_sek ?? "";
  document.getElementById("vehTankInput").value = active.tank_litres ?? "";
  document.getElementById("vehLevelSlider").value = active.current_fuel_level_pct ?? 25;
  document.getElementById("vehFillInput").value = active.desired_fill_l ?? "";
  document.getElementById("vehTankSourceLabel").innerHTML = _srcBadge(active.tank_source || "missing");
  document.getElementById("vehBenchFuelLabel").textContent = FUEL_LABELS[active.tracker_fuel] || active.tracker_fuel;

  // Consumption quick-pick chips
  const cChips = [];
  if (active.cons_combined_l100) cChips.push({ val: active.cons_combined_l100, lbl: `${active.cons_cycle_label || "Official"} ${active.cons_combined_l100}` });
  if (active.cons_urban_l100) cChips.push({ val: active.cons_urban_l100, lbl: `Urban ${active.cons_urban_l100}` });
  if (active.cons_extra_urban_l100) cChips.push({ val: active.cons_extra_urban_l100, lbl: `Highway ${active.cons_extra_urban_l100}` });
  if (active.fuel_log_avg_l100) cChips.push({ val: active.fuel_log_avg_l100, lbl: `Log actual ${active.fuel_log_avg_l100}` });
  document.getElementById("vehConsChips").innerHTML = cChips
    .map((c) => `<button type="button" class="mini-chip" data-pick-cons="${c.val}">${esc(c.lbl)}</button>`)
    .join("");
  document.querySelectorAll("[data-pick-cons]").forEach((b) => {
    b.addEventListener("click", () => {
      document.getElementById("vehConsInput").value = b.dataset.pickCons;
      recomputeVehicleLive();
    });
  });

  // Price quick-pick chips
  const rp = active.reference_prices || {};
  const pChips = [];
  if (rp.local_cheapest_sek) pChips.push({ val: rp.local_cheapest_sek, lbl: `Cheapest ${rp.local_cheapest_sek.toFixed(2)}` });
  if (rp.local_avg_sek) pChips.push({ val: rp.local_avg_sek, lbl: `Local avg ${rp.local_avg_sek.toFixed(2)}` });
  if (rp.national_avg_sek) pChips.push({ val: rp.national_avg_sek, lbl: `National ${rp.national_avg_sek.toFixed(2)}` });
  document.getElementById("vehPriceChips").innerHTML = pChips
    .map((c) => `<button type="button" class="mini-chip" data-pick-price="${c.val}" data-pick-lbl="${esc(c.lbl)}">${esc(c.lbl)}</button>`)
    .join("");
  document.querySelectorAll("[data-pick-price]").forEach((b) => {
    b.addEventListener("click", () => {
      document.getElementById("vehPriceInput").value = b.dataset.pickPrice;
      document.getElementById("vehPriceSourceLabel").textContent = b.dataset.pickLbl.split(" ")[0];
      recomputeVehicleLive();
    });
  });

  // Render Insights
  _renderVehicleInsights(active);
  window.TankKollOwnership?.renderVehicleOwnershipStrip?.(active);

  // Sync detour calculator defaults from active vehicle
  document.getElementById("detLitres").value = active.metrics?.fill_litres ? Math.round(active.metrics.fill_litres) : 45;
  recomputeVehicleLive();

  // Multi-vehicle comparison
  const cmpCard = document.getElementById("vehCompareCard");
  if ((d.comparison || []).length >= 2) {
    cmpCard.classList.remove("hidden");
    document.getElementById("vehCompareRows").innerHTML = d.comparison
      .map((c) => `
        <tr class="${c.is_active ? "row-active" : ""}">
          <td><strong>${esc(c.name)}</strong>${c.year ? ` <span class="muted-sm">(${c.year})</span>` : ""}${c.is_active ? ` <span class="src-badge src-badge-official">Active</span>` : ""}</td>
          <td>${esc(c.fuel_type_label)}</td>
          <td class="num">${c.cons_l_per_100km != null ? `${c.cons_l_per_100km.toFixed(2)} L/100km` : "—"}</td>
          <td class="num">${c.cost_per_mil_sek != null ? `${c.cost_per_mil_sek.toFixed(2)} SEK` : "—"}</td>
          <td class="num">${c.annual_litres != null ? `${Math.round(c.annual_litres)} L` : "—"}</td>
          <td class="num">${_fmtSekInt(c.monthly_cost_sek)}</td>
          <td class="num"><strong>${_fmtSekInt(c.annual_cost_sek)}</strong></td>
        </tr>
      `)
      .join("");
  } else {
    cmpCard.classList.add("hidden");
  }

  // Collapsible Technical Specs
  const specs = [
    ["Combined consumption", active.cons_combined_l100 != null ? `${active.cons_combined_l100} L/100km` : "—", active.cons_cycle_label || active.cons_combined_source],
    ["Urban consumption", active.cons_urban_l100 != null ? `${active.cons_urban_l100} L/100km` : "—", "Official"],
    ["Highway / extra-urban", active.cons_extra_urban_l100 != null ? `${active.cons_extra_urban_l100} L/100km` : "—", "Official"],
    ["Real-world consumption", active.cons_real_l100 != null ? `${active.cons_real_l100} L/100km` : (active.fuel_log_avg_l100 ? `${active.fuel_log_avg_l100} L/100km` : "—"), active.cons_real_l100 ? "User" : (active.fuel_log_avg_l100 ? "Fuel Log" : "")],
    ["Tank capacity", active.tank_litres != null ? `${active.tank_litres} L` : "—", active.tank_source],
    ["CO₂ emissions", active.co2_g_km != null ? `${active.co2_g_km} g/km` : "—", active.emissions_standard],
    ["Power", active.power_hp ? `${active.power_hp} hp${active.power_kw ? ` (${active.power_kw} kW)` : ""}` : "—", ""],
    ["Displacement", active.displacement_cc ? `${active.displacement_cc} cc${active.cylinders ? ` · ${active.cylinders} cyl` : ""}` : "—", ""],
    ["Transmission", active.transmission ? `${active.transmission}${active.gears ? ` (${active.gears}-spd)` : ""}` : "—", active.drivetrain],
    ["Body type", active.body_type || "—", ""],
    ["Curb weight / boot", active.weight_kg || active.boot_litres ? `${active.weight_kg ? `${active.weight_kg} kg` : "—"} / ${active.boot_litres ? `${active.boot_litres} L` : "—"}` : "—", ""],
    ["EV battery / range", active.battery_kwh || active.electric_range_km ? `${active.battery_kwh ? `${active.battery_kwh} kWh` : "—"} / ${active.electric_range_km ? `${active.electric_range_km} km` : "—"}` : "—", ""],
  ];
  document.getElementById("vehSpecsGrid").innerHTML = specs
    .map(([k, v, sub]) => `<div class="spec-item"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div>${sub ? `<div class="muted-sm" style="font-size:10.5px">${esc(sub)}</div>` : ""}</div>`)
    .join("");

  const ovKeys = Object.keys(active.overrides || {});
  const specActions = document.getElementById("vehSpecsActions");
  specActions.innerHTML = ovKeys.length
    ? `<span class="src-badge src-badge-user">Overridden: ${esc(ovKeys.join(", "))}</span>${active.catalog_id ? `<button type="button" class="btn btn-ghost btn-sm" id="vehResetCatalogBtn">Reset to catalog defaults</button>` : ""}`
    : `<span class="muted-sm">${active.catalog_id ? "Matches bundled catalog specifications." : "Manually entered vehicle profile."}</span>`;
  document.getElementById("vehResetCatalogBtn")?.addEventListener("click", async () => {
    await api(`/api/my-vehicles/${active.id}`, {
      method: "PATCH",
      body: JSON.stringify({ reset_to_catalog: true }),
    });
    showToast("Reset to catalog specifications");
    await loadVehicles();
  });

  if (d.catalog?.attribution) {
    document.getElementById("vehAttribution").textContent =
      `${d.catalog.attribution} Local catalog: ${(d.catalog.db_rows || 0).toLocaleString()} variants (${d.catalog.version || "bundled"}). Missing values are never invented.`;
  }
}

function _renderVehicleInsights(active) {
  const m = active.metrics || {};
  const cmp = m.comparisons || {};
  const rp = active.reference_prices || {};
  const rows = [];

  if (cmp.cheapest_fill_cost_sek != null) {
    rows.push(`<div class="veh-ins-row"><span class="veh-ins-label">Fill (${m.fill_litres} L) at cheapest nearby</span><span class="veh-ins-val">${cmp.cheapest_fill_cost_sek.toFixed(0)} SEK</span></div>`);
  }
  if (cmp.fill_vs_local_avg_sek != null) {
    const cls = cmp.fill_vs_local_avg_sek > 0 ? "price-cheap" : "";
    rows.push(`<div class="veh-ins-row"><span class="veh-ins-label">Saving vs local avg (${rp.local_avg_sek?.toFixed(2)} kr/l)</span><span class="veh-ins-val ${cls}">${cmp.fill_vs_local_avg_sek >= 0 ? "+" : ""}${cmp.fill_vs_local_avg_sek.toFixed(0)} SEK / fill${cmp.annual_vs_local_avg_sek != null ? ` · ${_fmtSekInt(cmp.annual_vs_local_avg_sek)}/yr` : ""}</span></div>`);
  }
  if (cmp.fill_vs_national_avg_sek != null) {
    const cls = cmp.fill_vs_national_avg_sek > 0 ? "price-cheap" : "";
    rows.push(`<div class="veh-ins-row"><span class="veh-ins-label">Saving vs national EU WOB avg (${rp.national_avg_sek?.toFixed(2)} kr/l)</span><span class="veh-ins-val ${cls}">${cmp.fill_vs_national_avg_sek >= 0 ? "+" : ""}${cmp.fill_vs_national_avg_sek.toFixed(0)} SEK / fill</span></div>`);
  }
  const wk = active.weekday_context;
  if (wk && wk.spread_sek_per_l > 0) {
    const note = wk.practical
      ? `Save ~${Math.round(wk.spread_sek_per_l * (m.annual_litres || 0))} SEK/yr (${wk.cheapest_day} vs ${wk.most_expensive_day})`
      : `Weak pattern: ${wk.spread_sek_per_l.toFixed(3)} kr/l spread (${wk.cheapest_day} vs ${wk.most_expensive_day}) — station choice matters 10–40× more.`;
    rows.push(`<div class="veh-ins-row"><span class="veh-ins-label">Refueling day pattern (3Y)</span><span class="veh-ins-val" style="font-weight:500;font-size:11.5px;max-width:60%">${esc(note)}</span></div>`);
  }

  const hc = active.historical_costs || {};
  const histCells = ["1y", "3y", "5y"]
    .filter((k) => hc[k])
    .map((k) => `<div class="veh-hist-cell"><div class="lbl">${k.toUpperCase()} avg/yr</div><div class="val">${_fmtSekInt(hc[k].annual_cost_sek)}</div><div class="sub">${hc[k].avg_price_sek.toFixed(2)} kr/l</div></div>`)
    .join("");
  if (histCells) {
    rows.push(`<div style="margin-top:2px"><div class="muted-sm" style="margin-bottom:5px;font-size:11.5px">Historical annual spend at your consumption</div><div class="veh-hist-strip">${histCells}</div></div>`);
  }

  document.getElementById("vehInsightsBody").innerHTML = rows.length
    ? rows.join("")
    : `<div class="muted-sm">Enter consumption and tank capacity to see personalized benchmarks and historical cost estimates.</div>`;
}

function recomputeVehicleLive() {
  const active = state.vehicleData?.active_vehicle;
  if (!active) return;

  const dist = Math.max(0, parseFloat(document.getElementById("vehDistInput").value) || 0);
  const cons = parseFloat(document.getElementById("vehConsInput").value);
  const price = parseFloat(document.getElementById("vehPriceInput").value);
  const tank = parseFloat(document.getElementById("vehTankInput").value);
  const level = Math.min(99, Math.max(0, parseFloat(document.getElementById("vehLevelSlider").value) || 0));
  const customFill = parseFloat(document.getElementById("vehFillInput").value);

  const hasCons = Number.isFinite(cons) && cons > 0;
  const hasPrice = Number.isFinite(price) && price > 0;
  const hasTank = Number.isFinite(tank) && tank > 0;
  const autoFill = hasTank ? tank * (1 - level / 100) : null;
  const fillL = Number.isFinite(customFill) && customFill > 0 ? customFill : autoFill;

  document.getElementById("vehMilReadout").textContent = `${Math.round(dist / 10).toLocaleString("sv-SE").replace(/\u00a0/g, " ")} mil/yr`;
  document.getElementById("vehConsMilReadout").textContent = hasCons ? `${(cons / 10).toFixed(2)} L/10km` : "— L/10km";
  document.getElementById("vehLevelReadout").textContent = `${Math.round(level)}%`;
  document.getElementById("vehRemainReadout").textContent = hasTank
    ? `${(tank * level / 100).toFixed(0)} L left · ~${hasCons ? Math.round(((tank * level / 100) / cons) * 100) : "—"} km remaining`
    : "Enter tank capacity to see remaining fuel";
  document.getElementById("vehFillCostReadout").textContent = fillL && hasPrice ? `${(fillL * price).toFixed(0)} SEK for ${fillL.toFixed(1)} L` : "—";

  const fullTankCost = hasTank && hasPrice ? tank * price : null;
  const costPerMil = hasCons && hasPrice ? (cons / 10) * price : null;
  const estRange = hasTank && hasCons ? (tank / cons) * 100 : null;
  const annualL = hasCons ? dist * (cons / 100) : null;
  const annualCost = annualL != null && hasPrice ? annualL * price : null;
  const monthlyCost = annualCost != null ? annualCost / 12 : null;
  const save1kr = annualL != null ? annualL : null;

  const consBadge = active.effective_cons_source ? _srcBadge(active.effective_cons_source) : "";
  document.getElementById("vehKpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-top"><span class="kpi-label">Empty-to-Full Tank</span></div>
      <div class="kpi-value">${fullTankCost != null ? `${fullTankCost.toFixed(0)} SEK` : "—"}</div>
      <div class="kpi-meta">${hasTank ? `${tank} L tank` : "Tank size needed"}${hasPrice ? ` · ${price.toFixed(2)} kr/l` : ""}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-top"><span class="kpi-label">Cost per Swedish mil</span>${consBadge}</div>
      <div class="kpi-value">${costPerMil != null ? `${costPerMil.toFixed(2)} SEK` : "—"}</div>
      <div class="kpi-meta">${hasCons ? `${(cons / 10).toFixed(2)} L/10km (${cons.toFixed(2)} L/100km)` : "Consumption needed"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-top"><span class="kpi-label">Estimated Range</span></div>
      <div class="kpi-value">${estRange != null ? `${Math.round(estRange)} km` : "—"}</div>
      <div class="kpi-meta">${estRange != null ? `${Math.round(estRange / 10)} mil per full tank` : "Tank & consumption needed"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-top"><span class="kpi-label">Monthly Fuel Cost</span></div>
      <div class="kpi-value">${_fmtSekInt(monthlyCost)}</div>
      <div class="kpi-meta">${annualL != null ? `${Math.round(annualL / 12)} L/month` : "—"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-top"><span class="kpi-label">Annual Fuel Cost</span></div>
      <div class="kpi-value">${_fmtSekInt(annualCost)}</div>
      <div class="kpi-meta">${annualL != null ? `${Math.round(annualL).toLocaleString("sv-SE").replace(/\u00a0/g, " ")} L/yr` : "—"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-top"><span class="kpi-label">Save per 1 kr/l Drop</span></div>
      <div class="kpi-value price-cheap">${save1kr != null ? `${_fmtSekInt(save1kr)}` : "—"}</div>
      <div class="kpi-meta">Per year at ${Math.round(dist).toLocaleString("sv-SE").replace(/\u00a0/g, " ")} km</div>
    </div>
  `;

  recomputeDetourWidget();
}

function recomputeDetourWidget() {
  const diff = Math.max(0, parseFloat(document.getElementById("detDiff")?.value) || 0);
  const extra1w = Math.max(0, parseFloat(document.getElementById("detExtraKm")?.value) || 0);
  const litres = Math.max(0, parseFloat(document.getElementById("detLitres")?.value) || 0);
  const cons = Math.max(0.1, parseFloat(document.getElementById("vehConsInput")?.value) || 7.0);
  const targetPrice = Math.max(5, parseFloat(document.getElementById("vehPriceInput")?.value) || 18.0);
  const extraRt = extra1w * 2;
  const gross = diff * litres;
  const detourL = extraRt * (cons / 100);
  const detourCost = detourL * targetPrice;
  const net = gross - detourCost;
  const costPerRtKm = (cons / 100) * targetPrice;
  const beRt = gross > 0 && costPerRtKm > 0 ? gross / costPerRtKm : 0;
  const be1w = beRt / 2;

  const badge = gross <= 0
    ? ["No price advantage", "src-badge-neutral"]
    : net > 1
      ? ["Worth the detour", "src-badge-real"]
      : net >= -1
        ? ["Roughly break-even", "src-badge-user"]
        : ["Not worth the detour", "src-badge-missing"];

  const box = document.getElementById("detResultBox");
  if (!box) return;
  box.innerHTML = `
    <div class="detour-verdict-row">
      <div>
        <div class="muted-sm" style="font-size:11px">Net savings (${litres.toFixed(0)} L · +${extraRt.toFixed(1)} km RT)</div>
        <div class="detour-verdict-net ${net > 1 ? "price-cheap" : net < -1 ? "price-high" : ""}">${net >= 0 ? "+" : ""}${net.toFixed(2)} SEK</div>
      </div>
      <span class="src-badge ${badge[1]}" style="font-size:11.5px;padding:4px 10px">${badge[0]}</span>
    </div>
    <div class="detour-meta-grid">
      <div class="detour-meta-item"><span>Gross saving</span><strong>+${gross.toFixed(2)} SEK</strong></div>
      <div class="detour-meta-item"><span>Detour fuel (${detourL.toFixed(2)} L)</span><strong>−${detourCost.toFixed(2)} SEK</strong></div>
      <div class="detour-meta-item"><span>Break-even extra 1-way</span><strong>${be1w > 0 ? `${be1w.toFixed(1)} km` : "—"}</strong></div>
      <div class="detour-meta-item"><span>Break-even extra RT</span><strong>${beRt > 0 ? `${beRt.toFixed(1)} km` : "—"}</strong></div>
    </div>
  `;
}

async function openVehicleModal(tab = "catalog", editVehicle = null) {
  document.getElementById("vehModalBackdrop").classList.remove("hidden");
  document.getElementById("vehModal").classList.remove("hidden");
  document.getElementById("vehModalTitle").textContent = editVehicle ? "Edit Vehicle Specs" : "Add Vehicle";

  const form = document.getElementById("vehManualForm");
  form.reset();
  document.getElementById("vmEditId").value = editVehicle ? String(editVehicle.id) : "";
  document.getElementById("vmCatalogId").value = editVehicle?.catalog_id ? String(editVehicle.catalog_id) : "";
  document.getElementById("vmSelectedBanner").classList.add("hidden");

  if (editVehicle) {
    document.getElementById("vmNickname").value = editVehicle.nickname || "";
    document.getElementById("vmFuelType").value = editVehicle.fuel_type || "petrol";
    document.getElementById("vmManMake").value = editVehicle.make || "";
    document.getElementById("vmManModel").value = editVehicle.model || "";
    document.getElementById("vmManYear").value = editVehicle.year ?? "";
    document.getElementById("vmManVariant").value = editVehicle.variant || "";
    document.getElementById("vmManTank").value = editVehicle.tank_litres ?? "";
    document.getElementById("vmManComb").value = editVehicle.cons_combined_l100 ?? "";
    document.getElementById("vmManUrban").value = editVehicle.cons_urban_l100 ?? "";
    document.getElementById("vmManExtra").value = editVehicle.cons_extra_urban_l100 ?? "";
    document.getElementById("vmManReal").value = editVehicle.cons_real_l100 ?? "";
    document.getElementById("vmManDist").value = editVehicle.annual_distance_km ?? 15000;
    document.getElementById("vmManCo2").value = editVehicle.co2_g_km ?? "";
    document.getElementById("vmManHp").value = editVehicle.power_hp ?? "";
    document.getElementById("vmManNotes").value = editVehicle.notes || "";
    const setV = (id, val) => { const el = document.getElementById(id); if (el) el.value = val ?? ""; };
    setV("vmOwnershipType", editVehicle.ownership_type || "owned");
    setV("vmOdometer", editVehicle.current_odometer_km ?? editVehicle.latest_odometer_km ?? "");
    setV("vmPurchaseDate", editVehicle.purchase_date || "");
    setV("vmPurchasePrice", editVehicle.purchase_price_sek ?? "");
    setV("vmEstValue", editVehicle.estimated_value_sek ?? "");
    setV("vmMonthlyLease", editVehicle.monthly_lease_sek ?? "");
  }

  _switchVehModalTab(editVehicle ? "manual" : tab);
  if (!state.vehMakesLoaded) {
    const res = await api("/api/vehicles/makes");
    const sel = document.getElementById("vmMake");
    sel.innerHTML = `<option value="">Select make…</option>` + (res.makes || []).map((m) => `<option value="${esc(m.make_slug)}">${esc(m.make)} (${m.variants})</option>`).join("");
    state.vehMakesLoaded = true;
  }
}

function closeVehicleModal() {
  document.getElementById("vehModalBackdrop").classList.add("hidden");
  document.getElementById("vehModal").classList.add("hidden");
}

function _switchVehModalTab(tab) {
  document.querySelectorAll("#vehModalTabs .pill").forEach((b) => b.classList.toggle("active", b.dataset.mtab === tab));
  document.getElementById("vehModalCatalogPane").classList.toggle("hidden", tab !== "catalog");
  document.getElementById("vehManualForm").classList.toggle("hidden", tab !== "manual");
}

function _selectCatalogItemForForm(item) {
  document.getElementById("vmEditId").value = "";
  document.getElementById("vmCatalogId").value = String(item.id);
  document.getElementById("vmFuelType").value = item.fuel_type || "petrol";
  document.getElementById("vmManMake").value = item.make || "";
  document.getElementById("vmManModel").value = item.model || "";
  document.getElementById("vmManYear").value = document.getElementById("vmYear").value || item.year_from || "";
  document.getElementById("vmManVariant").value = item.variant || "";
  document.getElementById("vmManTank").value = item.tank_litres ?? "";
  document.getElementById("vmManComb").value = item.cons_combined_l100 ?? "";
  document.getElementById("vmManUrban").value = item.cons_urban_l100 ?? "";
  document.getElementById("vmManExtra").value = item.cons_extra_urban_l100 ?? "";
  document.getElementById("vmManReal").value = "";
  document.getElementById("vmManCo2").value = item.co2_g_km ?? "";
  document.getElementById("vmManHp").value = item.power_hp ?? "";
  document.getElementById("vmManDist").value = 15000;
  const missing = [];
  if (item.tank_litres == null) missing.push("tank size");
  if (item.cons_combined_l100 == null) missing.push("combined consumption");
  const banner = document.getElementById("vmSelectedBanner");
  banner.classList.remove("hidden");
  banner.innerHTML = `Selected <strong>${esc(item.make)} ${esc(item.model)} · ${esc(item.variant)}</strong>.${missing.length ? ` Missing in catalog: <strong>${esc(missing.join(", "))}</strong> — fill manually if known.` : " All core specs populated from catalog."}`;
  _switchVehModalTab("manual");
}

function _renderVmVariantButtons(container, items) {
  if (!items || !items.length) {
    container.innerHTML = `<div class="muted-sm">No matching variants found. Try “Add / Edit Manually”.</div>`;
    return;
  }
  container.innerHTML = items
    .map((x) => {
      const yrs = x.year_from ? `${x.year_from}–${x.year_to || "now"}` : "";
      const meta = [
        yrs,
        x.fuel_type,
        x.tank_litres != null ? `${x.tank_litres} L tank` : "tank n/a",
        x.cons_combined_l100 != null ? `${x.cons_combined_l100} L/100km` : "cons n/a",
        x.co2_g_km != null ? `${x.co2_g_km} g/km` : null,
      ].filter(Boolean);
      return `<button type="button" class="vm-item" data-pick-cat="${x.id}"><div class="vm-item-title">${esc(x.make)} ${esc(x.model)} · ${esc(x.variant)}</div><div class="vm-item-meta">${meta.map((t) => `<span>${esc(t)}</span>`).join("")}</div></button>`;
    })
    .join("");
  const byId = new Map(items.map((x) => [String(x.id), x]));
  container.querySelectorAll("[data-pick-cat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const item = byId.get(btn.dataset.pickCat);
      if (item) _selectCatalogItemForForm(item);
    });
  });
}

function bindVehicleEvents() {
  // Swedish license plate external lookup (no scraping / no API key)
  const normalizePlate = (raw) => (raw || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
  const openPlateLookup = (form, site) => {
    const input = form.querySelector("[data-plate-input]");
    const errEl = form.parentElement.querySelector("[data-plate-error]");
    const plate = normalizePlate(input?.value);
    if (!/^[A-Z]{3}\d{2}[A-Z0-9]$/.test(plate)) {
      if (errEl) {
        errEl.textContent = "Enter a valid Swedish plate (e.g. ABC123 or ABC12A).";
        errEl.classList.remove("hidden");
      }
      input?.focus();
      return;
    }
    if (errEl) errEl.classList.add("hidden");
    const url = site === "biluppgifter"
      ? `https://biluppgifter.se/fordon/${encodeURIComponent(plate)}`
      : `https://www.car.info/sv-se/license-plate/S/${encodeURIComponent(plate)}`;
    window.open(url, "_blank", "noopener,noreferrer");
  };
  document.querySelectorAll("[data-plate-form]").forEach((form) => {
    const input = form.querySelector("[data-plate-input]");
    input?.addEventListener("input", () => {
      const errEl = form.parentElement.querySelector("[data-plate-error]");
      if (errEl) errEl.classList.add("hidden");
    });
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      openPlateLookup(form, "carinfo");
    });
    form.querySelectorAll("button[data-plate-site='biluppgifter']").forEach((btn) => {
      btn.addEventListener("click", () => openPlateLookup(form, "biluppgifter"));
    });
  });

  document.getElementById("vehAddBtn")?.addEventListener("click", () => openVehicleModal("catalog"));
  document.getElementById("vehEmptySearchBtn")?.addEventListener("click", () => openVehicleModal("catalog"));
  document.getElementById("vehEmptyManualBtn")?.addEventListener("click", () => openVehicleModal("manual"));
  document.getElementById("vehEditBtn")?.addEventListener("click", () => {
    if (state.vehicleData?.active_vehicle) openVehicleModal("manual", state.vehicleData.active_vehicle);
  });
  document.getElementById("vehDeleteBtn")?.addEventListener("click", async () => {
    const active = state.vehicleData?.active_vehicle;
    if (!active || !confirm(`Delete "${active.nickname || `${active.make} ${active.model}`}"?`)) return;
    try {
      await api(`/api/my-vehicles/${active.id}`, { method: "DELETE" });
      showToast("Vehicle removed");
      await loadVehicles();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("vehModalClose")?.addEventListener("click", closeVehicleModal);
  document.getElementById("vmCancelBtn")?.addEventListener("click", closeVehicleModal);
  document.getElementById("vehModalBackdrop")?.addEventListener("click", closeVehicleModal);
  document.querySelectorAll("#vehModalTabs .pill").forEach((b) => {
    b.addEventListener("click", () => _switchVehModalTab(b.dataset.mtab));
  });

  // Sliders & live inputs
  const slider = document.getElementById("vehDistSlider");
  const distIn = document.getElementById("vehDistInput");
  slider?.addEventListener("input", () => { distIn.value = slider.value; recomputeVehicleLive(); });
  distIn?.addEventListener("input", () => { slider.value = Math.min(50000, parseFloat(distIn.value) || 0); recomputeVehicleLive(); });
  ["vehConsInput", "vehPriceInput", "vehTankInput", "vehLevelSlider", "vehFillInput"].forEach((id) => {
    document.getElementById(id)?.addEventListener("input", recomputeVehicleLive);
  });
  document.getElementById("vehFillAutoBtn")?.addEventListener("click", () => {
    document.getElementById("vehFillInput").value = "";
    recomputeVehicleLive();
  });
  ["detDiff", "detExtraKm", "detLitres"].forEach((id) => {
    document.getElementById(id)?.addEventListener("input", recomputeDetourWidget);
  });

  // Save interactive controls back to active vehicle
  document.getElementById("vehSaveControlsBtn")?.addEventListener("click", async () => {
    const active = state.vehicleData?.active_vehicle;
    if (!active) return;
    const consVal = parseFloat(document.getElementById("vehConsInput").value);
    const tankVal = parseFloat(document.getElementById("vehTankInput").value);
    const fillRaw = document.getElementById("vehFillInput").value.trim();
    const payload = {
      annual_distance_km: Math.max(0, parseFloat(document.getElementById("vehDistInput").value) || 0),
      current_fuel_level_pct: Math.min(99, Math.max(0, parseFloat(document.getElementById("vehLevelSlider").value) || 0)),
      desired_fill_l: fillRaw ? parseFloat(fillRaw) : null,
      tank_litres: Number.isFinite(tankVal) ? tankVal : null,
    };
    if (Number.isFinite(consVal) && consVal > 0) {
      if (active.effective_cons_source === "user_real" || consVal !== active.cons_combined_l100) {
        payload.cons_real_l100 = consVal;
        payload.cons_real_source = "user_real";
      }
    }
    try {
      await api(`/api/my-vehicles/${active.id}`, { method: "PATCH", body: JSON.stringify(payload) });
      showToast("Vehicle settings saved");
      await loadVehicles();
      await loadDashboard();
    } catch (err) {
      showToast(`Error: ${err.message}`);
    }
  });

  // Quick search autocomplete
  document.getElementById("vmSearchInput")?.addEventListener("input", (e) => {
    clearTimeout(state.vehSearchTimer);
    const q = e.target.value.trim();
    const box = document.getElementById("vmSearchResults");
    if (q.length < 2) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    state.vehSearchTimer = setTimeout(async () => {
      try {
        const res = await api(`/api/vehicles/search?q=${encodeURIComponent(q)}&limit=20`);
        box.classList.remove("hidden");
        _renderVmVariantButtons(box, res.results || []);
      } catch (err) {
        box.classList.remove("hidden");
        box.innerHTML = `<div class="muted-sm">Search error: ${esc(err.message)}</div>`;
      }
    }, 220);
  });

  // Cascading Make -> Model -> Year -> Fuel -> Variants
  document.getElementById("vmMake")?.addEventListener("change", async (e) => {
    const slug = e.target.value;
    const modSel = document.getElementById("vmModel");
    const yrSel = document.getElementById("vmYear");
    const fSel = document.getElementById("vmFuelFilter");
    document.getElementById("vmVariantList").innerHTML = "";
    yrSel.disabled = true; yrSel.innerHTML = `<option value="">Any year</option>`;
    fSel.disabled = true; fSel.value = "all";
    if (!slug) { modSel.disabled = true; modSel.innerHTML = `<option value="">Select model…</option>`; return; }
    const res = await api(`/api/vehicles/models?make=${encodeURIComponent(slug)}`);
    modSel.disabled = false;
    modSel.innerHTML = `<option value="">Select model…</option>` + (res.models || []).map((m) => `<option value="${esc(m.model)}">${esc(m.model)} (${m.variants})</option>`).join("");
  });

  const loadVariants = async () => {
    const slug = document.getElementById("vmMake").value;
    const model = document.getElementById("vmModel").value;
    const year = document.getElementById("vmYear").value;
    const fuel = document.getElementById("vmFuelFilter").value;
    if (!slug || !model) return;
    const params = new URLSearchParams({ make: slug, model });
    if (year) params.set("year", year);
    if (fuel && fuel !== "all") params.set("fuel", fuel);
    const res = await api(`/api/vehicles/variants?${params.toString()}`);
    _renderVmVariantButtons(document.getElementById("vmVariantList"), res.variants || []);
  };

  document.getElementById("vmModel")?.addEventListener("change", async (e) => {
    const slug = document.getElementById("vmMake").value;
    const model = e.target.value;
    const yrSel = document.getElementById("vmYear");
    const fSel = document.getElementById("vmFuelFilter");
    if (!model) { yrSel.disabled = true; fSel.disabled = true; return; }
    const yrs = await api(`/api/vehicles/years?make=${encodeURIComponent(slug)}&model=${encodeURIComponent(model)}`);
    yrSel.disabled = false;
    yrSel.innerHTML = `<option value="">Any year</option>` + (yrs.years || []).map((y) => `<option value="${y}">${y}</option>`).join("");
    fSel.disabled = false;
    await loadVariants();
  });
  document.getElementById("vmYear")?.addEventListener("change", loadVariants);
  document.getElementById("vmFuelFilter")?.addEventListener("change", loadVariants);

  // Manual / Catalog save form submit
  document.getElementById("vehManualForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const editId = document.getElementById("vmEditId").value;
    const catId = document.getElementById("vmCatalogId").value;
    const numOrNull = (id) => {
      const v = document.getElementById(id).value.trim();
      return v === "" ? null : Number(v);
    };
    const payload = {
      nickname: document.getElementById("vmNickname").value.trim(),
      fuel_type: document.getElementById("vmFuelType").value,
      make: document.getElementById("vmManMake").value.trim(),
      model: document.getElementById("vmManModel").value.trim(),
      year: numOrNull("vmManYear"),
      variant: document.getElementById("vmManVariant").value.trim(),
      tank_litres: numOrNull("vmManTank"),
      cons_combined_l100: numOrNull("vmManComb"),
      cons_urban_l100: numOrNull("vmManUrban"),
      cons_extra_urban_l100: numOrNull("vmManExtra"),
      cons_real_l100: numOrNull("vmManReal"),
      annual_distance_km: numOrNull("vmManDist") ?? 15000,
      co2_g_km: numOrNull("vmManCo2"),
      power_hp: numOrNull("vmManHp"),
      ownership_type: document.getElementById("vmOwnershipType")?.value || "owned",
      current_odometer_km: numOrNull("vmOdometer"),
      purchase_date: document.getElementById("vmPurchaseDate")?.value || null,
      purchase_price_sek: numOrNull("vmPurchasePrice"),
      estimated_value_sek: numOrNull("vmEstValue"),
      monthly_lease_sek: numOrNull("vmMonthlyLease"),
      notes: document.getElementById("vmManNotes").value.trim(),
    };
    try {
      if (editId) {
        await api(`/api/my-vehicles/${editId}`, { method: "PATCH", body: JSON.stringify(payload) });
        showToast("Vehicle updated");
      } else {
        if (catId) payload.catalog_id = Number(catId);
        payload.is_active = true;
        await api("/api/my-vehicles", { method: "POST", body: JSON.stringify(payload) });
        showToast("Vehicle saved");
      }
      closeVehicleModal();
      await loadVehicles();
      await loadDashboard();
    } catch (err) {
      showToast(`Error: ${err.message}`);
    }
  });
}

(async function boot() {
  initTheme();
  initTabs();
  bindEvents();
  bindVehicleEvents();
  try {
    await loadDashboard();
    await loadStations();
  } catch (err) {
    showToast(`Failed to load data: ${err.message}`, 5000);
  }
})();
