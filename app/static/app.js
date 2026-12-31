/* Sahara Mesh Ops — Main ES6 Frontend Controller */
import { ConvoyMap, snrColor } from './map.js';
import { renderMarkdown } from './markdown.js';

const state = {
  status: null,
  blueprint: null,
  catalog: null,
  channelUrls: { public: '', secure: '' },
  qrMode: 'public',
  selectedProfile: 'lead_v4',
  draftRolePreset: null,
  addDevRole: 'client',
  tgRole: 'client',
  nodes: [],
  positions: [],
  telemetry: [],
  neighbors: [],
  packets: [],
  traceroutes: [],
  rangePoints: [],
  backups: [],
  tracks: [],
  routeGeojsonCache: {},
  routeVisible: {},
  preferredBase: null,
  mapBaseApplied: false,
  docs: [],
  activeDoc: 'README',
  docCache: {},
  otmPollTimer: null,
  pendingRestoreFile: null,
  opsProgress: null,
  opsLogs: [],
  opsBusy: false,
  opsElapsedTimer: null,
  opsStartMs: 0,
  btnOrigHtml: {},
  convoyOnly: false,
  ws: null,
  refreshTimer: null,
};

function getConvoyProfilesByNodeId() {
  const map = new Map();
  const profiles = (state.blueprint && state.blueprint.profiles) || {};
  for (const p of Object.values(profiles)) {
    if (p && p.bound_node_id) map.set(p.bound_node_id, p);
  }
  return map;
}

function getConvoyIdSet() {
  const boundMap = getConvoyProfilesByNodeId();
  if (boundMap.size > 0) return new Set(boundMap.keys());
  const ids = new Set();
  for (const n of state.nodes) {
    if ((n.short_name || '').toUpperCase().startsWith('SC')) ids.add(n.node_id);
  }
  return ids;
}

function getFilteredNodes(forceConvoy) {
  if (!forceConvoy) return state.nodes;
  const ids = getConvoyIdSet();
  return state.nodes.filter((n) => ids.has(n.node_id));
}

const OTM_SCOPE_ROUTES = {
  hybrid: ['Morocco_2027_OSM_Hybrid_v3.gpx'],
  main4: [
    'Morocco_2027_OSM_Hybrid_v3.gpx',
    'Morocco_2027_OSM_Max_Sand.gpx',
    'Morocco_2027_OSM_Master_Expedition.gpx',
    'Dakhla_Challenge_2012.gpx',
  ],
  all5: [
    'Morocco_2027_OSM_Hybrid_v3.gpx',
    'Morocco_2027_OSM_Max_Sand.gpx',
    'Morocco_2027_OSM_Master_Expedition.gpx',
    'Morocco_Overland_Chris_Scott_OSM_Appendix.gpx',
    'Dakhla_Challenge_2012.gpx',
  ],
};

const convoyMap = new ConvoyMap('convoy-map');

function $(id) { return document.getElementById(id); }
function esc(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function toast(msg, kind = 'info') {
  const c = $('toast-container');
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = msg;
  c.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(url, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (opts.body && !(opts.body instanceof FormData) && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const resp = await fetch(url, { ...opts, headers });
  const text = await resp.text();
  let data = null;
  try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
  if (!resp.ok) {
    throw new Error(data.detail || data.message || `HTTP ${resp.status}`);
  }
  return data;
}

/* ---------- Theme & Tabs ---------- */
function initThemeAndTabs() {
  const saved = localStorage.getItem('smo-theme') || 'dark';
  document.documentElement.setAttribute('data-theme', saved);
  $('btn-theme').textContent = saved === 'dark' ? 'Day Mode' : 'Night Mode';

  $('btn-theme').addEventListener('click', () => {
    const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('smo-theme', next);
    $('btn-theme').textContent = next === 'dark' ? 'Day Mode' : 'Night Mode';
  });

  document.querySelectorAll('.tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.tab;
      document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b === btn));
      document.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${target}`));
      if (target === 'map') {
        convoyMap.init();
        if (state.preferredBase && !state.mapBaseApplied) {
          $('map-base-select').value = state.preferredBase;
          convoyMap.setBaseLayer(state.preferredBase);
          state.mapBaseApplied = true;
        }
        convoyMap.invalidate();
        loadVisibleRouteGeojsons().then(() => renderMap());
        renderMap();
      } else if (target === 'docs') {
        if (!state.docs.length) {
          loadDocsList();
        } else {
          openDoc(state.activeDoc);
        }
      }
    });
  });
}

/* ---------- Connection Controls ---------- */
function updateTransportInputs() {
  const t = $('conn-transport').value;
  $('conn-port').style.display = t === 'serial' ? '' : 'none';
  $('btn-refresh-ports').style.display = t === 'serial' ? '' : 'none';
  $('conn-host').style.display = t === 'tcp' ? '' : 'none';
}

async function scanPorts() {
  try {
    const res = await api('/api/ports');
    const sel = $('conn-port');
    sel.innerHTML = '';
    if (!res.ports.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'No USB COM ports found';
      sel.appendChild(opt);
      return;
    }
    for (const p of res.ports) {
      const opt = document.createElement('option');
      opt.value = p.device;
      opt.textContent = p.hint ? `${p.device} — ${p.hint}` : `${p.device} (${p.description})`;
      sel.appendChild(opt);
    }
  } catch (err) {
    toast(`Port scan failed: ${err.message}`, 'err');
  }
}

function renderStatus() {
  const st = state.status;
  if (!st) return;
  const chip = $('chip-conn');
  if (st.connected) {
    chip.className = 'status-chip live';
    const label = st.transport === 'demo' ? 'DEMO SIM' : `${st.transport.toUpperCase()} (${st.target})`;
    chip.innerHTML = `<span class="dot"></span>${esc(label)}`;
    $('btn-connect').textContent = 'Disconnect';
    $('btn-connect').className = 'btn btn-sm';
    $('conn-transport').value = st.transport;
    updateTransportInputs();
  } else {
    chip.className = 'status-chip';
    chip.innerHTML = '<span class="dot"></span>Disconnected';
    $('btn-connect').textContent = 'Connect';
    $('btn-connect').className = 'btn btn-primary btn-sm';
  }

  const mode = st.blueprint_mode || 'public_convoy';
  const modeLabel = mode === 'offgrid_secure' ? 'OFF-GRID SECURE' : 'PUBLIC + CONVOY';
  const cm = $('chip-mode');
  cm.textContent = modeLabel;
  cm.className = `status-chip ${mode === 'offgrid_secure' ? 'secure' : ''}`;
  $('vault-mode-badge').textContent = modeLabel;
  $('vault-mode-badge').className = `badge ${mode === 'offgrid_secure' ? 'accent' : 'info'}`;

  const pkts = st.db_stats ? st.db_stats.packets : 0;
  $('chip-db').textContent = `${pkts} pkts`;
  renderTargetStrip();
}

async function handleConnectToggle() {
  const btn = $('btn-connect');
  if (state.status && state.status.connected) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span>Disconnecting…';
    try {
      state.status = await api('/api/disconnect', { method: 'POST' });
      renderStatus();
      syncV4WifiUi();
      toast('Disconnected from radio.', 'warn');
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      btn.disabled = false;
      renderStatus();
      refreshOpsStatus();
    }
    return;
  }
  const transport = $('conn-transport').value;
  const body = { transport };
  if (transport === 'serial') body.port = $('conn-port').value || null;
  if (transport === 'tcp') body.host = $('conn-host').value.trim();
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span>Connecting…`;
  try {
    state.status = await api('/api/connect', { method: 'POST', body: JSON.stringify(body) });
    renderStatus();
    if (transport === 'tcp') {
      const chk = $('prov-v4-wifi-enabled');
      if (chk) chk.checked = true;
      syncV4WifiUi();
      toast("Connected over Wi-Fi/TCP — 'Enable / Keep V4 Wi-Fi ON' enabled in Fleet Setup.", 'ok');
    } else {
      syncV4WifiUi();
      toast(`Connected via ${transport.toUpperCase()}`, 'ok');
    }
    await refreshAllData();
  } catch (err) {
    toast(`Connect failed: ${err.message}`, 'err');
  } finally {
    btn.disabled = false;
    renderStatus();
    refreshOpsStatus();
  }
}

/* ---------- WebSocket Live Stream ---------- */
function connectWebSocket() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  state.ws = ws;
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'hello') {
        if (msg.status) {
          state.status = msg.status;
          renderStatus();
        }
        if (msg.ops_progress) {
          state.opsProgress = msg.ops_progress;
          renderOpsProgress();
        }
        if (Array.isArray(msg.ops_logs)) {
          state.opsLogs = msg.ops_logs;
          renderOpsConsole();
        }
      } else if (msg.type === 'connection' && msg.status) {
        state.status = msg.status;
        renderStatus();
      } else if (msg.type === 'ops_progress' && msg.progress) {
        state.opsProgress = msg.progress;
        renderOpsProgress();
      } else if (msg.type === 'ops_log' && msg.entry) {
        appendOpsLog(msg.entry);
      } else if (msg.type === 'packet' || msg.type === 'nodes_updated' || msg.type === 'traceroute' || msg.type === 'range_points_updated') {
        scheduleRefresh();
      }
    } catch {}
  };
  ws.onclose = () => {
    setTimeout(connectWebSocket, 3000);
  };
}

function scheduleRefresh() {
  if (state.refreshTimer) return;
  state.refreshTimer = setTimeout(async () => {
    state.refreshTimer = null;
    await refreshLiveData();
  }, 550);
}

/* ---------- Data Loading ---------- */
async function refreshAllData() {
  const [st, bpRes, catRes, tileRes, trkRes, opsRes] = await Promise.all([
    api('/api/status'),
    api('/api/blueprint'),
    api('/api/device-catalog'),
    api('/api/tiles/sources'),
    api('/api/tracks'),
    api('/api/ops/status'),
  ]);
  state.status = st;
  state.blueprint = bpRes.blueprint;
  state.catalog = catRes;
  state.channelUrls = { public: bpRes.channel_url_public, secure: bpRes.channel_url_secure };
  state.tracks = trkRes.tracks || [];
  state.opsProgress = opsRes.progress || null;
  state.opsLogs = opsRes.logs || [];
  for (const t of state.tracks) {
    if (state.routeVisible[t.id] === undefined) {
      state.routeVisible[t.id] = Boolean(t.default_visible);
    }
  }
  populateCatalogSelects();
  renderStatus();
  renderBlueprintForm();
  renderProfilePicker();
  renderProfileDetail();
  renderChannelQR();
  renderOpsProgress();
  renderOpsConsole();
  const preferred = convoyMap.registerTileSources(tileRes.sources, $('map-base-select'));
  if (preferred && !state.preferredBase) {
    state.preferredBase = preferred;
  }
  if (state.preferredBase && !state.mapBaseApplied) {
    $('map-base-select').value = state.preferredBase;
    if (convoyMap.map) {
      convoyMap.setBaseLayer(state.preferredBase);
      state.mapBaseApplied = true;
    }
  }
  renderRoutesList();
  loadVisibleRouteGeojsons().then(() => {
    if ($('tab-map').classList.contains('active')) renderMap();
  });
  await refreshLiveData();
  await refreshBackups();
  refreshOtmStatus();
  updateOtmEstimate();
  loadDocsList();
}

async function refreshLiveData() {
  const portFilter = $('pkt-filter-port').value;
  const search = $('pkt-filter-search').value.trim();
  const params = new URLSearchParams({ limit: '250' });
  if (portFilter) params.set('portnum', portFilter);
  if (search) params.set('search', search);

  const [st, nRes, pRes, posRes, tRes, nbRes, trRes, rpRes] = await Promise.all([
    api('/api/status'),
    api('/api/nodes'),
    api(`/api/packets?${params.toString()}`),
    api('/api/positions?limit=2000'),
    api('/api/telemetry?limit=300'),
    api('/api/neighbors'),
    api('/api/traceroutes?limit=20'),
    api('/api/range-points?limit=1000'),
  ]);
  state.status = st;
  state.nodes = nRes.nodes || [];
  state.packets = pRes.packets || [];
  state.positions = posRes.positions || [];
  state.telemetry = tRes.telemetry || [];
  state.neighbors = nbRes.neighbors || [];
  state.traceroutes = trRes.traceroutes || [];
  state.rangePoints = rpRes.range_points || [];

  renderStatus();
  renderMonitor();
  renderPacketsAndChat();
  renderTraceroutes();
  renderNodeSelectors();
  if ($('tab-map').classList.contains('active')) {
    renderMap();
  }
}

/* ---------- Tab 1: Monitor ---------- */
function ageText(epochSecs) {
  if (!epochSecs) return 'never';
  const d = Math.max(0, Math.round(Date.now() / 1000 - epochSecs));
  if (d < 60) return `${d}s ago`;
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  return `${Math.floor(d / 3600)}h ago`;
}

function buildSparklineSVG(values, color, minVal, maxVal) {
  if (!values || values.length < 2) return '';
  const w = 220, h = 28;
  const lo = minVal !== undefined ? minVal : Math.min(...values);
  const hi = maxVal !== undefined ? maxVal : Math.max(...values);
  const span = Math.max(0.01, hi - lo);
  const pts = values.map((v, i) => {
    const x = (i / (values.length - 1)) * w;
    const y = h - 3 - ((v - lo) / span) * (h - 6);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(' ');
  return `<svg class="sparkline" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><polyline fill="none" stroke="${color}" stroke-width="1.8" points="${pts}"/></svg>`;
}

function renderMonitor() {
  const wrap = $('fleet-cards');
  const convoyIds = getConvoyIdSet();
  const filterBtn = $('btn-convoy-filter');
  if (filterBtn) {
    const cCount = state.nodes.filter((n) => convoyIds.has(n.node_id)).length;
    filterBtn.textContent = state.convoyOnly ? `Convoy Only (${cCount})` : `All Mesh (${state.nodes.length})`;
    filterBtn.className = `btn btn-sm ${state.convoyOnly ? 'btn-primary' : ''}`;
  }

  const visibleNodes = getFilteredNodes(state.convoyOnly);
  if (!visibleNodes.length) {
    wrap.innerHTML = state.convoyOnly
      ? '<div class="panel text-muted">No bound convoy nodes heard yet. Click <strong>Convoy Only</strong> to show all mesh nodes.</div>'
      : '<div class="panel text-muted">No nodes heard yet. Connect a radio or start <strong>Demo Sim</strong> in the top bar.</div>';
    return;
  }

  const boundMap = getConvoyProfilesByNodeId();
  wrap.innerHTML = visibleNodes.map((n) => {
    const bat = n.battery_level != null ? `${Math.round(n.battery_level)}%` : '—';
    const volt = n.voltage != null ? `${Number(n.voltage).toFixed(2)}V` : '';
    const snr = n.snr != null ? `${Number(n.snr).toFixed(1)} dB` : 'LOCAL';
    const rssi = n.rssi != null ? `${Math.round(n.rssi)} dBm` : '';
    const sats = n.sats != null ? `${n.sats} sat` : 'no fix';
    const spd = n.speed != null ? `${Number(n.speed).toFixed(0)} km/h` : '—';
    const airTx = Number(n.air_util_tx || 0);
    const chUtil = Number(n.ch_util || 0);
    const dutyPct = Math.min(100, (airTx / 10) * 100);
    const dutyCls = airTx >= 8.5 ? 'err' : (airTx >= 6.5 ? 'warn' : '');
    const roleCls = n.role === 'CLIENT_BASE' ? 'accent' : (n.role === 'TAK' || n.role === 'TAK_TRACKER' ? 'info' : 'ok');

    const alerts = [];
    if (airTx >= 8.5) alerts.push('<span class="badge err">Near 10% Lockout</span>');
    else if (airTx >= 6.5) alerts.push('<span class="badge warn">High AirTX</span>');
    const prof = boundMap.get(n.node_id);
    if (prof && prof.has_gps && n.lat == null) alerts.push('<span class="badge warn">No GPS Fix</span>');

    const snrHist = state.positions
      .filter((p) => p.node_id === n.node_id && p.snr != null)
      .slice(-20)
      .map((p) => Number(p.snr));

    return `
      <article class="node-card">
        <div class="node-head">
          <div>
            <div class="node-name">${esc(n.long_name || n.node_id)} <span class="node-sub">${esc(n.short_name || '')}</span></div>
            <div class="node-sub">${esc(n.hw_model || 'Meshtastic')} • ${esc(n.node_id)} • ${esc(ageText(n.last_heard))}</div>
          </div>
          <span class="badge ${roleCls}">${esc(n.role || 'CLIENT')}</span>
        </div>
        ${alerts.length ? `<div class="inline-row" style="gap:6px;flex-wrap:wrap;margin-bottom:6px;">${alerts.join('')}</div>` : ''}
        <div class="node-metrics">
          <div>
            <div class="metric-lbl">Battery</div>
            <div class="metric-val">${bat} <span class="node-sub">${volt}</span></div>
          </div>
          <div>
            <div class="metric-lbl">RF Link</div>
            <div class="metric-val" style="color:${snrColor(n.snr)}">${snr}</div>
            <div class="node-sub">${rssi} ${n.hops_away != null ? `• ${n.hops_away}h` : ''}</div>
          </div>
          <div>
            <div class="metric-lbl">GNSS / Spd</div>
            <div class="metric-val">${spd}</div>
            <div class="node-sub">${sats}</div>
          </div>
        </div>
        <div class="duty-wrap">
          <div class="duty-head"><span>EU 10% Duty TX</span><span>${airTx.toFixed(1)}% / 10% (Ch ${chUtil.toFixed(0)}%)</span></div>
          <div class="bar-track"><div class="bar-fill ${dutyCls}" style="width:${dutyPct.toFixed(1)}%"></div></div>
        </div>
        ${snrHist.length >= 2 ? buildSparklineSVG(snrHist, snrColor(n.snr), -18, 15) : ''}
      </article>
    `;
  }).join('');

  renderNeighborMatrix();
  renderTrendCharts();
}

function renderNeighborMatrix() {
  const wrap = $('neighbor-matrix-wrap');
  if (!state.neighbors.length) {
    wrap.innerHTML = '<div class="text-muted small" style="padding:10px;">Waiting for Neighbor Info packets (4h interval over private Ch 0)…</div>';
    return;
  }
  const names = new Map(state.nodes.map((n) => [n.node_id, n.short_name || n.node_id.slice(-4)]));
  const ids = Array.from(new Set([
    ...state.neighbors.map((x) => x.node_id),
    ...state.neighbors.map((x) => x.neighbor_id),
  ])).sort();

  const lookup = new Map();
  for (const nb of state.neighbors) {
    lookup.set(`${nb.node_id}|${nb.neighbor_id}`, nb.snr);
  }

  let html = '<table><thead><tr><th>From \\ To</th>';
  for (const id of ids) html += `<th style="text-align:center;">${esc(names.get(id) || id)}</th>`;
  html += '</tr></thead><tbody>';
  for (const rowId of ids) {
    html += `<tr><td class="mono"><strong>${esc(names.get(rowId) || rowId)}</strong></td>`;
    for (const colId of ids) {
      if (rowId === colId) {
        html += '<td class="matrix-cell text-muted">—</td>';
      } else if (lookup.has(`${rowId}|${colId}`)) {
        const s = Number(lookup.get(`${rowId}|${colId}`));
        const cls = s > 5 ? 'snr-good' : (s >= -5 ? 'snr-mid' : 'snr-weak');
        html += `<td class="matrix-cell ${cls}">${s.toFixed(1)}</td>`;
      } else {
        html += '<td class="matrix-cell text-muted">·</td>';
      }
    }
    html += '</tr>';
  }
  html += '</tbody></table>';
  wrap.innerHTML = html;
}

function renderTrendCharts() {
  const sel = $('trend-node-select');
  const prev = sel.value;
  if (state.nodes.length && sel.options.length !== state.nodes.length) {
    sel.innerHTML = state.nodes.map((n) => `<option value="${esc(n.node_id)}">${esc(n.long_name || n.node_id)}</option>`).join('');
    if (prev && state.nodes.some((n) => n.node_id === prev)) sel.value = prev;
  }
  const nid = sel.value || (state.nodes[0] && state.nodes[0].node_id);
  if (!nid) return;
  const rows = state.telemetry.filter((t) => t.node_id === nid).reverse().slice(-30);
  const el = $('trend-charts');
  if (!rows.length) {
    el.innerHTML = '<div class="text-muted small">No telemetry samples logged for this node yet.</div>';
    return;
  }
  const bats = rows.filter((r) => r.battery_level != null).map((r) => Number(r.battery_level));
  const airs = rows.filter((r) => r.air_util_tx != null).map((r) => Number(r.air_util_tx));
  el.innerHTML = `
    <div>
      <div class="duty-head mb-2"><span>Battery Level (%)</span><span>Latest: ${bats.length ? bats[bats.length - 1].toFixed(1) + '%' : '—'}</span></div>
      ${bats.length >= 2 ? buildSparklineSVG(bats, '#46a36b', 0, 100) : '<div class="small text-muted">Collecting more points…</div>'}
    </div>
    <div>
      <div class="duty-head mb-2"><span>EU 10% Duty Cycle TX (%)</span><span>Latest: ${airs.length ? airs[airs.length - 1].toFixed(2) + '%' : '—'}</span></div>
      ${airs.length >= 2 ? buildSparklineSVG(airs, '#d9913b', 0, 10) : '<div class="small text-muted">Collecting more points…</div>'}
    </div>
  `;
}

/* ---------- Tab 2: Map, Morocco Routes & Offline OpenTopoMap ---------- */
function renderMap() {
  convoyMap.init();
  const mapConvoyOnly = Boolean($('chk-convoy-only') && $('chk-convoy-only').checked);
  convoyMap.renderData({
    nodes: getFilteredNodes(mapConvoyOnly),
    positions: state.positions,
    neighbors: state.neighbors,
    rangePoints: state.rangePoints,
    showTracks: $('chk-tracks').checked,
    showLinks: $('chk-links').checked,
    showRange: $('chk-range').checked,
    autoFollow: $('chk-follow').checked,
  });
  const mergedTracks = state.tracks.map((t) => ({
    ...t,
    visible: Boolean(state.routeVisible[t.id]),
    geojson: state.routeGeojsonCache[t.id] || null,
  }));
  convoyMap.renderTrackOverlays(mergedTracks);
}

async function ensureRouteGeojson(trackId) {
  if (state.routeGeojsonCache[trackId]) return state.routeGeojsonCache[trackId];
  try {
    const geo = await api(`/api/tracks/${encodeURIComponent(trackId)}/geojson`);
    state.routeGeojsonCache[trackId] = geo;
    return geo;
  } catch (err) {
    toast(`Failed to load route ${trackId}: ${err.message}`, 'err');
    return null;
  }
}

async function loadVisibleRouteGeojsons() {
  const needed = state.tracks.filter((t) => state.routeVisible[t.id] && !state.routeGeojsonCache[t.id]);
  if (!needed.length) return;
  await Promise.all(needed.map((t) => ensureRouteGeojson(t.id)));
}

function renderRoutesList() {
  const el = $('routes-toggle-list');
  if (!el) return;
  if (!state.tracks.length) {
    el.innerHTML = '<div class="small text-muted">No routes loaded yet.</div>';
    return;
  }
  el.innerHTML = state.tracks.map((t) => {
    const checked = state.routeVisible[t.id] ? 'checked' : '';
    const swatch = esc(t.color || '#e09f3e');
    const title = esc(t.short_label || t.label || t.filename);
    const meta = `${t.distance_km != null ? `${t.distance_km} km` : '—'} • ${t.tracks || 0} trk`
      + (t.waypoints ? ` • ${t.waypoints} wpt` : '')
      + (t.tier ? ` • ${esc(t.tier)}` : '');
    return `
      <div class="route-row" title="${esc(t.provenance || t.label || t.filename)}">
        <div class="route-row-top">
          <label class="route-row-label">
            <input type="checkbox" data-route-toggle="${esc(t.id)}" ${checked} />
            <span class="route-swatch" style="background:${swatch};"></span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${title}</span>
          </label>
          <button class="btn btn-sm" style="padding:1px 6px;font-size:10px;" data-route-zoom="${esc(t.id)}" ${t.bbox ? '' : 'disabled'}>Zoom</button>
        </div>
        <div class="route-row-meta">${meta}</div>
      </div>
    `;
  }).join('');

  el.querySelectorAll('[data-route-toggle]').forEach((chk) => {
    chk.addEventListener('change', async () => {
      const id = chk.dataset.routeToggle;
      state.routeVisible[id] = chk.checked;
      if (chk.checked && !state.routeGeojsonCache[id]) {
        await ensureRouteGeojson(id);
      }
      renderMap();
    });
  });

  el.querySelectorAll('[data-route-zoom]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const id = btn.dataset.routeZoom;
      const tr = state.tracks.find((x) => x.id === id);
      if (!tr || !tr.bbox) return;
      state.routeVisible[id] = true;
      const chk = el.querySelector(`[data-route-toggle="${CSS.escape(id)}"]`);
      if (chk) chk.checked = true;
      if (!state.routeGeojsonCache[id]) {
        await ensureRouteGeojson(id);
      }
      convoyMap.init();
      renderMap();
      convoyMap.fitBbox(tr.bbox);
    });
  });
}

function getOtmPlanPayload() {
  const scope = $('otm-scope').value || 'hybrid';
  const maxzoom = Number($('otm-maxzoom').value) || 11;
  return {
    route_ids: OTM_SCOPE_ROUTES[scope] || OTM_SCOPE_ROUTES.hybrid,
    minzoom: Math.min(10, maxzoom),
    maxzoom,
    pad: 0,
  };
}

function renderOtmStatus(st) {
  const badge = $('otm-size-badge');
  const summary = $('otm-pack-summary');
  const pack = st.pack || {};
  if (pack.exists && pack.total_tiles > 0) {
    badge.textContent = `${Number(pack.size_mb || 0).toFixed(1)} MB`;
    badge.className = 'badge ok';
    const zRange = pack.minzoom != null && pack.maxzoom != null ? `z${pack.minzoom}–${pack.maxzoom}` : 'empty';
    summary.textContent = `${pack.total_tiles} tiles • ${zRange} • ${pack.filename || 'morocco_opentopo.mbtiles'}`;
  } else {
    badge.textContent = 'Not built';
    badge.className = 'badge warn';
    summary.textContent = 'No OpenTopoMap MBTiles pack installed yet.';
  }

  const progWrap = $('otm-progress-wrap');
  const dlBtn = $('btn-otm-download');
  const cancelBtn = $('btn-otm-cancel');
  if (st.running) {
    progWrap.style.display = '';
    dlBtn.disabled = true;
    cancelBtn.style.display = '';
    const processed = (st.done || 0) + (st.skipped || 0) + (st.failed || 0);
    const total = Math.max(1, st.total || 1);
    const pct = Math.min(100, (processed / total) * 100);
    $('otm-progress-bar').style.width = `${pct.toFixed(1)}%`;
    $('otm-progress-text').textContent =
      `[${processed}/${st.total || 0}] z=${st.current_zoom ?? '—'} • new=${st.done || 0} cached=${st.skipped || 0} fail=${st.failed || 0}`;
  } else {
    dlBtn.disabled = false;
    cancelBtn.style.display = 'none';
    if (st.finished_at) {
      progWrap.style.display = '';
      $('otm-progress-bar').style.width = st.cancelled ? '0%' : '100%';
      const prefix = st.last_error ? `Error: ${st.last_error}` : (st.cancelled ? 'Cancelled' : 'Complete');
      $('otm-progress-text').textContent =
        `${prefix} • new=${st.done || 0} cached=${st.skipped || 0} fail=${st.failed || 0}`;
    } else {
      progWrap.style.display = 'none';
    }
  }
}

async function refreshOtmStatus() {
  try {
    const st = await api('/api/tiles/opentopo/status');
    renderOtmStatus(st);
    if (st.running && !state.otmPollTimer) {
      startOtmPolling();
    }
    return st;
  } catch (err) {
    const summary = $('otm-pack-summary');
    if (summary) summary.textContent = `Status error: ${err.message}`;
    return null;
  }
}

function startOtmPolling() {
  if (state.otmPollTimer) return;
  state.otmPollTimer = setInterval(async () => {
    try {
      const st = await api('/api/tiles/opentopo/status');
      renderOtmStatus(st);
      if (!st.running) {
        clearInterval(state.otmPollTimer);
        state.otmPollTimer = null;
        const tileRes = await api('/api/tiles/sources');
        const preferred = convoyMap.registerTileSources(tileRes.sources, $('map-base-select'));
        if (preferred) {
          state.preferredBase = state.preferredBase || preferred;
          if ($('map-base-select').value === '' || !Array.from($('map-base-select').options).some((o) => o.value === $('map-base-select').value)) {
            $('map-base-select').value = preferred;
          }
        }
        await updateOtmEstimate();
        toast(st.cancelled ? 'OpenTopoMap download cancelled.' : `OpenTopoMap pack updated (+${st.done || 0} new tiles).`, st.failed ? 'warn' : 'ok');
      }
    } catch {
      clearInterval(state.otmPollTimer);
      state.otmPollTimer = null;
    }
  }, 1500);
}

async function updateOtmEstimate() {
  const el = $('otm-estimate');
  if (!el) return;
  try {
    const est = await api('/api/tiles/opentopo/estimate', {
      method: 'POST',
      body: JSON.stringify(getOtmPlanPayload()),
    });
    if (est.to_download === 0) {
      el.textContent = `All ${est.total_tiles} corridor tiles already cached offline.`;
    } else {
      el.textContent = `Need ${est.to_download} new / ${est.total_tiles} total (~${est.estimated_mb} MB, ~${est.estimated_minutes} min)`;
    }
  } catch (err) {
    el.textContent = `Estimate unavailable: ${err.message}`;
  }
}

/* ---------- Tab 6: Offline Field Docs ---------- */
async function loadDocsList() {
  try {
    const res = await api('/api/docs');
    state.docs = res.docs || [];
    renderDocsNav();
    if (state.docs.length) {
      const target = state.docs.some((d) => d.slug === state.activeDoc) ? state.activeDoc : state.docs[0].slug;
      await openDoc(target);
    }
  } catch (err) {
    const nav = $('docs-nav');
    if (nav) nav.innerHTML = `<div class="small text-muted">Docs unavailable: ${esc(err.message)}</div>`;
  }
}

function renderDocsNav() {
  const nav = $('docs-nav');
  if (!nav) return;
  nav.innerHTML = state.docs.map((d) => {
    const sel = d.slug === state.activeDoc ? 'selected' : '';
    return `
      <div class="doc-item ${sel}" data-doc-slug="${esc(d.slug)}">
        <div class="doc-item-title">${esc(d.title)}</div>
        <div class="doc-item-sub">${esc(d.summary)}</div>
      </div>
    `;
  }).join('');
  nav.querySelectorAll('[data-doc-slug]').forEach((el) => {
    el.addEventListener('click', () => openDoc(el.dataset.docSlug));
  });
}

async function openDoc(slug) {
  state.activeDoc = slug;
  renderDocsNav();
  const content = $('docs-content');
  if (!content) return;
  try {
    let data = state.docCache[slug];
    if (!data) {
      data = await api(`/api/docs/${encodeURIComponent(slug)}`);
      state.docCache[slug] = data;
    }
    content.innerHTML = renderMarkdown(data.markdown);
    content.querySelectorAll('[data-doc-link]').forEach((a) => {
      a.addEventListener('click', (e) => {
        e.preventDefault();
        openDoc(a.dataset.docLink);
      });
    });
  } catch (err) {
    content.innerHTML = `<p class="text-muted">Failed to load doc <code>${esc(slug)}</code>: ${esc(err.message)}</p>`;
  }
}

/* ---------- Generic Device Catalog Helpers ---------- */
function getHwPresets() {
  return (state.catalog && state.catalog.hardware_presets) || {};
}

function getRolePresets() {
  return (state.catalog && state.catalog.role_presets) || {};
}

function inferHwClass(p) {
  if (!p) return 'gps_handheld';
  const hw = getHwPresets();
  if (p.hardware_class && hw[p.hardware_class]) return p.hardware_class;
  if (p.key === 'lead_v4' || p.store_forward_server) return 'pa_base';
  if (p.key === 'scout_tag' || (p.screen_on_secs === 0 && p.role === 'CLIENT_MUTE')) return 'compact_tracker';
  if (p.role === 'ROUTER_LATE') return 'solar_relay';
  if (!p.has_gps) return 'no_gps';
  return 'gps_handheld';
}

function inferRolePreset(p) {
  if (!p) return 'client';
  const rp = getRolePresets();
  if (p.role_preset && rp[p.role_preset]) return p.role_preset;
  if (p.role === 'ROUTER_LATE') return 'router_late';
  if (p.role === 'CLIENT_BASE') return 'client_base';
  if (p.role === 'CLIENT_MUTE') return p.rebroadcast_mode === 'NONE' ? 'tracker_beacon' : 'client_mute';
  return 'client';
}

function populateCatalogSelects() {
  const hws = getHwPresets();
  const keys = Object.keys(hws);
  if (!keys.length) return;
  const optsHtml = keys.map((k) => `<option value="${esc(k)}">${esc(hws[k].label)}</option>`).join('');
  for (const id of ['prov-hw-class', 'add-dev-hw', 'tg-hw']) {
    const el = $(id);
    if (!el) continue;
    const prev = el.value;
    el.innerHTML = optsHtml;
    if (prev && hws[prev]) el.value = prev;
  }
}

function renderRolePills(containerId, activeKey, onPick) {
  const el = $(containerId);
  if (!el) return;
  const roles = getRolePresets();
  const order = ['client', 'client_mute', 'tracker_beacon', 'client_base', 'router_late'];
  el.innerHTML = order.filter((k) => roles[k]).map((k) => {
    const r = roles[k];
    const cls = `role-pill${k === activeKey ? ' selected' : ''}${r.advanced ? ' advanced' : ''}`;
    return `<button type="button" class="${cls}" data-role-pill="${esc(k)}" title="${esc(r.summary || '')}">${esc(r.label)} (${esc(r.role)})</button>`;
  }).join('');
  el.querySelectorAll('[data-role-pill]').forEach((btn) => {
    btn.addEventListener('click', () => onPick(btn.dataset.rolePill));
  });
}

function formatTuningSummary() {
  const tx = Number($('prov-tx-power').value || 0);
  const txLbl = tx === 0 ? 'TX Auto' : `TX ${tx} dBm`;
  const rxLbl = $('prov-rx-boost').checked ? 'RX Boost ON' : 'RX Boost OFF';
  const gpsLbl = $('prov-gps-mode').value === 'ENABLED' ? 'GPS ON' : 'No GPS';
  const cadLbl = $('prov-cadence').value === 'battery_saver' ? 'Saver' : 'Normal';
  const sfLbl = $('prov-sf-server').checked ? ' • S&F ON' : '';
  return `${txLbl} • ${rxLbl} • ${gpsLbl} • ${cadLbl}${sfLbl}`;
}

function updateTuningSummary() {
  const el = $('rf-tuning-summary');
  if (el) el.textContent = formatTuningSummary();
  syncV4WifiUi();
}

function buildComposedPreviewText(hwKey, rpKey) {
  const hw = getHwPresets()[hwKey];
  const rp = getRolePresets()[rpKey];
  if (!hw || !rp) return '';
  const tx = hw.default_tx_power === 0 ? 'Auto / Region Max' : `${hw.default_tx_power} dBm cap`;
  const rx = rp.rx_boost_override !== null && rp.rx_boost_override !== undefined
    ? (rp.rx_boost_override ? 'ON' : 'OFF')
    : (hw.default_rx_boost ? 'ON' : 'OFF');
  const gps = hw.has_gps ? 'ENABLED' : 'NOT_PRESENT (phone GPS)';
  const sf = (rp.store_forward_server && hw.supports_store_forward) ? 'ON (PSRAM)' : 'OFF';
  const pin = hw.strict_ble_pin ? 'Mandatory non-default Fixed PIN' : 'Group Fixed PIN';
  return `Role: ${rp.role}  |  Rebroadcast: ${rp.rebroadcast_mode}\nTX: ${tx}  |  RX Boost: ${rx}  |  GPS: ${gps}\nCadence: ${rp.cadence}  |  S&F: ${sf}  |  BLE: ${pin}`;
}

function openAddDeviceModal() {
  const modal = $('modal-add-device');
  if (!modal) return;
  populateCatalogSelects();
  const ln = (state.status && state.status.local_node) || {};
  const det = ln.detected_hardware_class || (state.catalog && state.catalog.detected) || null;
  const hws = getHwPresets();
  const banner = $('add-dev-detect-banner');

  if (state.status && state.status.connected && ln.hw_model) {
    const detKey = (det && det.hardware_class && hws[det.hardware_class]) ? det.hardware_class : 'gps_handheld';
    $('add-dev-hw').value = detKey;
    state.addDevRole = hws[detKey].default_role_preset || 'client';
    banner.style.display = '';
    banner.innerHTML = det && det.detected
      ? `Auto-detected connected <strong>${esc(ln.hw_model)}</strong> → <strong>${esc(hws[detKey].label)}</strong> (${esc(ln.node_id || '')})`
      : `Connected <strong>${esc(ln.hw_model)}</strong> — defaulted to <strong>${esc(hws[detKey].label)}</strong>. Adjust below if needed.`;
    $('add-dev-long').value = (ln.long_name && !ln.long_name.startsWith('Meshtastic ')) ? ln.long_name.slice(0, 24) : '';
    $('add-dev-short').value = (ln.short_name && ln.short_name.length <= 4) ? ln.short_name : '';
  } else {
    banner.style.display = 'none';
    const curHw = $('add-dev-hw').value || 'gps_handheld';
    state.addDevRole = (hws[curHw] && hws[curHw].default_role_preset) || 'client';
    $('add-dev-long').value = '';
    $('add-dev-short').value = '';
  }
  $('add-dev-label').value = '';
  syncAddDeviceModal();
  modal.classList.add('open');
}

function syncAddDeviceModal() {
  const hwKey = $('add-dev-hw').value || 'gps_handheld';
  const hw = getHwPresets()[hwKey];
  if (hw) $('add-dev-hw-examples').textContent = `Examples: ${hw.examples}`;
  renderRolePills('add-dev-role-pills', state.addDevRole, (rpKey) => {
    state.addDevRole = rpKey;
    syncAddDeviceModal();
  });
  const rp = getRolePresets()[state.addDevRole];
  if (rp) {
    $('add-dev-role-desc').textContent = rp.summary || '';
    const warnEl = $('add-dev-role-warn');
    if (rp.warning) {
      warnEl.style.display = '';
      warnEl.textContent = `⚠ ${rp.warning}`;
    } else {
      warnEl.style.display = 'none';
    }
  }
  $('add-dev-preview').textContent = buildComposedPreviewText(hwKey, state.addDevRole);
}

function openTailorGuestModal() {
  const modal = $('modal-tailor-guest');
  if (!modal) return;
  populateCatalogSelects();
  const hws = getHwPresets();
  const curHw = $('tg-hw').value || 'gps_handheld';
  state.tgRole = (hws[curHw] && hws[curHw].default_role_preset) || 'client';
  syncTailorGuestModal();
  modal.classList.add('open');
}

function syncTailorGuestModal() {
  const hwKey = $('tg-hw').value || 'gps_handheld';
  renderRolePills('tg-role-pills', state.tgRole, (rpKey) => {
    state.tgRole = rpKey;
    syncTailorGuestModal();
  });
  const rp = getRolePresets()[state.tgRole];
  const warnEl = $('tg-role-warn');
  if (rp && rp.warning) {
    warnEl.style.display = '';
    warnEl.textContent = `⚠ ${rp.warning}`;
  } else {
    warnEl.style.display = 'none';
  }
  $('tg-preview').textContent = buildComposedPreviewText(hwKey, state.tgRole);
}

/* ---------- Flasher UX: Readiness Strip, Progress Bar, Step Pills & Debug Console ---------- */
function guessProfileForHw(hwModel) {
  const hw = String(hwModel || '').toUpperCase();
  if (!hw) return null;
  if (hw.includes('HELTEC_V4') || hw.includes('V4')) return 'lead_v4';
  if (hw.includes('POCKET')) return 'nav_pocket';
  if (hw.includes('WISMESH_TAG') || hw.includes('TAG')) return 'scout_tag';
  if (hw.includes('T114')) return state.selectedProfile === 'veh3_t114' ? 'veh3_t114' : 'veh2_t114';
  return null;
}

function renderTargetStrip() {
  const el = $('setup-target-strip');
  if (!el) return;
  const st = state.status;
  if (!st || !st.connected) {
    el.className = 'target-strip disconnected';
    el.innerHTML = `
      <div class="target-strip-info">
        <span class="badge warn">DISCONNECTED</span>
        <span class="target-strip-meta">Connect a radio over USB Serial, Wi-Fi/TCP, BLE, or Demo Sim before provisioning.</span>
      </div>
    `;
    return;
  }
  const ln = st.local_node || {};
  const tLabel = st.transport === 'demo' ? 'DEMO SIM' : `${st.transport.toUpperCase()} (${st.target})`;
  const profiles = (state.blueprint && state.blueprint.profiles) || {};

  // Check exact bound Node ID match first
  const boundKey = ln.node_id
    ? Object.keys(profiles).find((k) => profiles[k] && profiles[k].bound_node_id === ln.node_id)
    : null;
  if (boundKey && boundKey !== state.selectedProfile) {
    el.className = 'target-strip mismatch';
    el.innerHTML = `
      <div class="target-strip-info">
        <span class="badge err">PROFILE MISMATCH</span>
        <span><strong>${esc(ln.long_name || ln.node_id)}</strong></span>
        <span class="target-strip-meta">Bound to <strong>${esc(profiles[boundKey].label)}</strong> • ${esc(tLabel)}</span>
      </div>
      <button id="btn-automatch-profile" type="button" class="btn btn-sm btn-primary" data-match-profile="${esc(boundKey)}">Switch to Bound Profile</button>
    `;
    const btn = $('btn-automatch-profile');
    if (btn) btn.addEventListener('click', () => {
      state.selectedProfile = btn.dataset.matchProfile;
      renderProfilePicker();
      renderProfileDetail();
      toast(`Switched profile to ${state.selectedProfile}.`, 'ok');
    });
    return;
  }

  // If connected hardware is NOT bound to any saved profile (and not demo), offer quick + Add Connected Radio
  if (!boundKey && st.transport !== 'demo' && ln.node_id) {
    const det = ln.detected_hardware_class || {};
    const hwPresets = getHwPresets();
    const detLabel = (det.hardware_class && hwPresets[det.hardware_class]) ? hwPresets[det.hardware_class].label : 'Standard GPS Radio';
    el.className = 'target-strip';
    el.innerHTML = `
      <div class="target-strip-info">
        <span class="badge info">NEW DEVICE</span>
        <strong>${esc(ln.long_name || ln.node_id)}</strong>
        <span class="target-strip-meta">${esc(ln.node_id)} • ${esc(ln.hw_model || 'hw?')} (${esc(detLabel)}) • fw ${esc(ln.firmware || '?')}</span>
      </div>
      <button id="btn-add-connected-radio" type="button" class="btn btn-sm btn-primary">+ Add Connected Radio</button>
    `;
    const addBtn = $('btn-add-connected-radio');
    if (addBtn) addBtn.addEventListener('click', openAddDeviceModal);
    return;
  }

  const matchedProfile = guessProfileForHw(ln.hw_model);
  const mismatch = matchedProfile && profiles[matchedProfile] && (
    (matchedProfile === 'veh2_t114' && !['veh2_t114', 'veh3_t114'].includes(state.selectedProfile))
    || (matchedProfile === 'veh3_t114' && !['veh2_t114', 'veh3_t114'].includes(state.selectedProfile))
    || (!['veh2_t114', 'veh3_t114'].includes(matchedProfile) && matchedProfile !== state.selectedProfile)
  );
  const targetLabel = (matchedProfile && profiles[matchedProfile]) ? profiles[matchedProfile].label : matchedProfile;

  if (mismatch) {
    el.className = 'target-strip mismatch';
    el.innerHTML = `
      <div class="target-strip-info">
        <span class="badge err">HW MISMATCH</span>
        <span><strong>${esc(ln.long_name || ln.node_id || 'Radio')}</strong></span>
        <span class="target-strip-meta">${esc(ln.hw_model || '?')} detected • fw ${esc(ln.firmware || '?')} • ${esc(tLabel)}</span>
      </div>
      <div class="inline-row">
        <span class="small">Looks like <strong>${esc(targetLabel)}</strong></span>
        <button id="btn-automatch-profile" type="button" class="btn btn-sm btn-primary" data-match-profile="${esc(matchedProfile)}">Auto-Match Profile</button>
      </div>
    `;
    const autoBtn = $('btn-automatch-profile');
    if (autoBtn) {
      autoBtn.addEventListener('click', () => {
        state.selectedProfile = autoBtn.dataset.matchProfile;
        renderProfilePicker();
        renderProfileDetail();
        toast(`Switched profile to ${state.selectedProfile}.`, 'ok');
      });
    }
    return;
  }

  el.className = 'target-strip';
  el.innerHTML = `
    <div class="target-strip-info">
      <span class="badge ok">READY</span>
      <strong>${esc(ln.long_name || ln.node_id || 'Connected Radio')}</strong>
      <span class="target-strip-meta">${esc(ln.node_id || '')} • ${esc(ln.hw_model || 'hw?')} • fw ${esc(ln.firmware || '?')} • ${esc(tLabel)}</span>
    </div>
    <span class="badge accent">${esc(ln.role || 'CLIENT')}</span>
  `;
}

function setWizardBusy(activeBtnId, busyLabel) {
  state.opsBusy = true;
  const ids = ['btn-step-backup', 'btn-step-reset', 'btn-step-provision', 'btn-step-audit'];
  for (const id of ids) {
    const b = $(id);
    if (!b) continue;
    if (!state.btnOrigHtml[id]) state.btnOrigHtml[id] = b.innerHTML;
    b.disabled = true;
    if (id === activeBtnId) {
      b.innerHTML = `<span class="spinner"></span>${esc(busyLabel)}`;
    }
  }
  state.opsStartMs = Date.now();
  if (!state.opsElapsedTimer) {
    state.opsElapsedTimer = setInterval(() => {
      const el = $('ops-elapsed');
      if (el && state.opsStartMs > 0) {
        el.textContent = `${((Date.now() - state.opsStartMs) / 1000).toFixed(1)}s`;
      }
    }, 100);
  }
}

function clearWizardBusy() {
  state.opsBusy = false;
  const ids = ['btn-step-backup', 'btn-step-reset', 'btn-step-provision', 'btn-step-audit'];
  for (const id of ids) {
    const b = $(id);
    if (!b) continue;
    b.disabled = false;
    if (state.btnOrigHtml[id]) b.innerHTML = state.btnOrigHtml[id];
  }
  if (state.opsElapsedTimer) {
    clearInterval(state.opsElapsedTimer);
    state.opsElapsedTimer = null;
  }
}

async function refreshOpsStatus() {
  try {
    const res = await api('/api/ops/status');
    state.opsProgress = res.progress || null;
    state.opsLogs = res.logs || [];
    renderOpsProgress();
    renderOpsConsole();
  } catch {}
}

function renderOpsProgress() {
  const p = state.opsProgress;
  const badge = $('ops-status-badge');
  const bar = $('ops-bar-fill');
  const stageEl = $('ops-stage-text');
  const pctEl = $('ops-percent-text');
  const pillsEl = $('ops-step-pills');
  const elapsedEl = $('ops-elapsed');
  const chipOp = $('chip-op');
  if (!badge || !bar || !stageEl || !pctEl || !pillsEl) return;

  if (!p || p.status === 'idle') {
    badge.textContent = 'IDLE';
    badge.className = 'badge';
    bar.className = 'ops-bar-fill';
    bar.style.width = '0%';
    stageEl.textContent = 'Idle — ready for backup, reset, provision, or audit.';
    pctEl.textContent = '0%';
    pillsEl.innerHTML = '';
    if (elapsedEl && !state.opsBusy) elapsedEl.textContent = '0.0s';
    if (chipOp) chipOp.style.display = 'none';
    return;
  }

  const pct = Math.max(0, Math.min(100, Number(p.percent || 0)));
  const st = p.status || 'idle';
  bar.style.width = `${pct}%`;
  bar.className = `ops-bar-fill ${st}`;
  pctEl.textContent = `${pct}%`;

  const badgeText = st === 'running' ? `RUNNING • ${pct}%` : (st === 'success' ? 'COMPLETE' : st.toUpperCase());
  badge.textContent = badgeText;
  badge.className = `badge ${st === 'success' ? 'ok' : (st === 'warn' ? 'warn' : (st === 'error' ? 'err' : 'accent'))}`;

  if (elapsedEl) {
    elapsedEl.textContent = `${(Number(p.duration_ms || 0) / 1000).toFixed(1)}s`;
  }

  if (chipOp) {
    if (st === 'running') {
      chipOp.style.display = '';
      chipOp.className = 'status-chip busy mono';
      chipOp.textContent = `${(p.operation || 'OPS').toUpperCase()} ${pct}%`;
    } else {
      chipOp.style.display = 'none';
    }
  }

  const activeStep = (p.steps || []).find((s) => s.status === 'running') || (p.steps || []).find((s) => s.key === p.stage);
  if (st === 'running' && activeStep) {
    stageEl.textContent = `Step ${p.step || 0}/${p.total_steps || 0} — ${activeStep.label}${activeStep.detail ? ` (${activeStep.detail})` : ''}`;
  } else {
    stageEl.textContent = p.title || st.toUpperCase();
  }

  const icons = { pending: '○', running: '', done: '✓', warn: '!', error: '✕', skipped: '–' };
  pillsEl.innerHTML = (p.steps || []).map((s) => {
    const ic = s.status === 'running' ? '<span class="pill-icon"></span>' : `<span>${icons[s.status] || '○'}</span>`;
    const tip = [s.label, s.detail, s.duration_ms ? `${s.duration_ms} ms` : ''].filter(Boolean).join(' — ');
    return `<span class="step-pill ${esc(s.status)}" title="${esc(tip)}">${ic}${esc(s.label)}</span>`;
  }).join('');
}

function _opsLineHtml(e) {
  const t = (e.ts || '').slice(11, 19) || '--:--:--';
  const lvl = (e.level || 'info').toLowerCase();
  const lvlTag = (lvl === 'debug' ? 'DBG' : (lvl === 'error' ? 'ERR' : lvl.toUpperCase())).padEnd(4, ' ');
  const det = e.detail ? ` <span class="ops-detail">— ${esc(e.detail)}</span>` : '';
  return `<div class="ops-line lvl-${esc(lvl)}"><span class="ops-ts">${esc(t)}</span><span class="ops-lvl">${esc(lvlTag)}</span><span class="ops-stage">${esc(e.stage || 'ops')}</span><span class="ops-msg">${esc(e.message || '')}${det}</span></div>`;
}

function renderOpsConsole() {
  const el = $('ops-log-console');
  if (!el) return;
  const showVerbose = $('chk-ops-verbose') ? $('chk-ops-verbose').checked : false;
  const visible = state.opsLogs.filter((e) => showVerbose || !e.verbose);
  if (!visible.length) {
    el.innerHTML = '<div class="ops-line lvl-debug"><span class="ops-msg">Connect a radio and run any Fleet Setup action to stream live step progress &amp; debug logs here. Secrets (PSK, Wi-Fi password, private keys) are automatically redacted.</span></div>';
    return;
  }
  el.innerHTML = visible.slice(-300).map(_opsLineHtml).join('');
  if (!$('chk-ops-autoscroll') || $('chk-ops-autoscroll').checked) {
    el.scrollTop = el.scrollHeight;
  }
}

function appendOpsLog(entry) {
  if (state.opsLogs.length && state.opsLogs[state.opsLogs.length - 1].seq === entry.seq) return;
  state.opsLogs.push(entry);
  if (state.opsLogs.length > 500) state.opsLogs.shift();
  const el = $('ops-log-console');
  if (!el) return;
  const showVerbose = $('chk-ops-verbose') ? $('chk-ops-verbose').checked : false;
  if (entry.verbose && !showVerbose) return;
  if (el.children.length === 1 && el.textContent.includes('Connect a radio and run any Fleet Setup action')) {
    el.innerHTML = '';
  }
  el.insertAdjacentHTML('beforeend', _opsLineHtml(entry));
  while (el.children.length > 300) el.removeChild(el.firstChild);
  if (!$('chk-ops-autoscroll') || $('chk-ops-autoscroll').checked) {
    el.scrollTop = el.scrollHeight;
  }
}

function formatOpsLogPlain() {
  const showVerbose = $('chk-ops-verbose') ? $('chk-ops-verbose').checked : true;
  return state.opsLogs
    .filter((e) => showVerbose || !e.verbose)
    .map((e) => `[${e.ts}] ${(e.level || 'info').toUpperCase().padEnd(5)} [${e.stage}] ${e.message}${e.detail ? ` | ${e.detail}` : ''}`)
    .join('\n');
}

function syncV4WifiUi() {
  const panel = $('v4-wifi-panel');
  const creds = $('v4-wifi-creds');
  const chk = $('prov-v4-wifi-enabled');
  const hint = $('v4-wifi-hint');
  if (!panel || !creds || !chk) return;
  const selProf = state.blueprint && state.blueprint.profiles && state.blueprint.profiles[state.selectedProfile];
  const hwClass = ($('prov-hw-class') && $('prov-hw-class').value) || inferHwClass(selProf);
  const isPaBase = state.selectedProfile === 'lead_v4' || hwClass === 'pa_base';
  panel.style.display = isPaBase ? '' : 'none';
  if ($('prov-v4-pins') && $('prov-v4-pins').parentElement) {
    $('prov-v4-pins').parentElement.style.display = isPaBase ? 'flex' : 'none';
  }
  creds.style.display = chk.checked ? '' : 'none';
  if (hint) {
    const isTcp = Boolean(state.status && state.status.connected && state.status.transport === 'tcp');
    hint.style.color = isTcp ? 'var(--warn)' : '';
    hint.textContent = isTcp
      ? 'Connected via Wi-Fi/TCP — keep this enabled while provisioning so the device stays reachable. Leave SSID/password blank to keep saved credentials.'
      : '2.4 GHz only (e.g. Windows Mobile Hotspot). Wi-Fi disables BLE on ESP32-S3; leave SSID/password blank to keep credentials already saved on the radio.';
  }
}

/* ---------- Tab 3: Fleet Setup & Provisioning ---------- */
function renderBlueprintForm() {
  const bp = state.blueprint;
  if (!bp) return;
  $('bp-region').value = bp.region;
  $('bp-slot').value = bp.channel_num;
  $('bp-ch0-name').value = bp.convoy_channel_name;
  $('bp-ch1-name').value = bp.public_channel_name;
  $('bp-pub-preset').value = bp.public_preset;
  $('bp-sec-preset').value = bp.secure_preset;
  $('bp-psk').value = bp.convoy_psk;
  $('bp-pin').value = bp.fixed_ble_pin;
  $('bp-admin-key').value = bp.admin_public_key || '';
  $('bp-aead').checked = Boolean(bp.use_aead);
  const isTcp = Boolean(state.status && state.status.connected && state.status.transport === 'tcp');
  if ($('prov-v4-wifi-enabled')) $('prov-v4-wifi-enabled').checked = Boolean(bp.v4_wifi_enabled) || isTcp;
  if ($('prov-v4-wifi-ssid')) $('prov-v4-wifi-ssid').value = bp.v4_wifi_ssid || '';
  if ($('prov-v4-wifi-psk')) $('prov-v4-wifi-psk').value = bp.v4_wifi_psk || '';
  syncV4WifiUi();
}

function renderChannelQR() {
  const url = state.qrMode === 'secure' ? state.channelUrls.secure : state.channelUrls.public;
  $('channel-url-text').value = url || '';
  $('btn-qr-public').className = `btn btn-sm ${state.qrMode === 'public' ? 'btn-primary' : ''}`;
  $('btn-qr-secure').className = `btn btn-sm ${state.qrMode === 'secure' ? 'btn-primary' : ''}`;

  const qrEl = $('channel-qr');
  qrEl.innerHTML = '';
  if (!url || typeof window.qrcode !== 'function') {
    qrEl.textContent = 'QR unavailable';
    return;
  }
  const qr = window.qrcode(0, 'M');
  qr.addData(url);
  qr.make();
  qrEl.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2, scalable: true });
}

function renderProfilePicker() {
  const bp = state.blueprint;
  if (!bp || !bp.profiles) return;
  const order = ['lead_v4', 'veh2_t114', 'veh3_t114', 'nav_pocket', 'scout_tag'];
  const keys = [
    ...order.filter((k) => bp.profiles[k]),
    ...Object.keys(bp.profiles).filter((k) => !order.includes(k)),
  ];
  if (keys.length && !bp.profiles[state.selectedProfile]) {
    state.selectedProfile = keys[0];
  }
  const canDelete = keys.length > 1;
  const wrap = $('profile-picker');
  wrap.innerHTML = keys.map((k) => {
    const p = bp.profiles[k];
    const sel = k === state.selectedProfile ? 'selected' : '';
    const boundBadge = p.bound_node_id
      ? `<span class="badge ${p.last_audit_ready === false ? 'warn' : 'ok'}">${esc(p.bound_node_id)} • ${p.last_audit_ready === false ? 'CHECK' : 'READY'}</span>`
      : '';
    const delBtn = canDelete
      ? `<button type="button" class="profile-del-btn" data-profile-del="${esc(k)}" title="Remove device profile">×</button>`
      : '';
    return `
      <div class="profile-item ${sel}" data-profile="${esc(k)}">
        <div class="title">
          <span>${esc(p.label)}</span>
          <span class="profile-item-actions"><span class="badge accent">${esc(p.role)}</span>${delBtn}</span>
        </div>
        <div class="hw">${esc(p.hw_summary)}${boundBadge ? ` <span style="margin-left:6px;">${boundBadge}</span>` : ''}</div>
      </div>
    `;
  }).join('');
  wrap.querySelectorAll('.profile-item').forEach((el) => {
    el.addEventListener('click', (e) => {
      if (e.target.closest('[data-profile-del]')) return;
      state.selectedProfile = el.dataset.profile;
      renderProfilePicker();
      renderProfileDetail();
    });
  });
  wrap.querySelectorAll('[data-profile-del]').forEach((btn) => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const k = btn.dataset.profileDel;
      const p = bp.profiles[k];
      if (!confirm(`Remove "${p ? p.label : k}" from the group blueprint?`)) return;
      try {
        const res = await api(`/api/blueprint/profiles/${encodeURIComponent(k)}`, { method: 'DELETE' });
        state.blueprint = res.blueprint;
        renderProfilePicker();
        renderProfileDetail();
        toast(`Removed device profile ${k}.`, 'info');
      } catch (err) {
        toast(`Remove failed: ${err.message}`, 'err');
      }
    });
  });
}

function renderRoleSubProfileInfo(rpKey) {
  const rp = getRolePresets()[rpKey];
  if ($('role-subprofile-desc')) $('role-subprofile-desc').textContent = rp ? (rp.summary || '') : '';
  const warnEl = $('role-warning-banner');
  if (warnEl) {
    if (rp && rp.warning) {
      warnEl.style.display = '';
      warnEl.textContent = `⚠ ${rp.warning}`;
    } else {
      warnEl.style.display = 'none';
    }
  }
}

function applyRolePresetToTuning(rpKey) {
  const rp = getRolePresets()[rpKey];
  const hwKey = ($('prov-hw-class') && $('prov-hw-class').value) || 'gps_handheld';
  const hw = getHwPresets()[hwKey] || {};
  if (!rp) return;
  state.draftRolePreset = rpKey;
  renderRolePills('role-pill-bar', rpKey, applyRolePresetToTuning);
  renderRoleSubProfileInfo(rpKey);
  $('prov-rebroadcast').value = rp.rebroadcast_mode || 'ALL';
  $('prov-cadence').value = rp.cadence || 'normal';
  if (rp.rx_boost_override !== null && rp.rx_boost_override !== undefined) {
    $('prov-rx-boost').checked = Boolean(rp.rx_boost_override);
  } else if (hw.default_rx_boost !== undefined) {
    $('prov-rx-boost').checked = Boolean(hw.default_rx_boost);
  }
  $('prov-sf-server').checked = Boolean(rp.store_forward_server && hw.supports_store_forward);
  $('selected-profile-role').textContent = `${rp.role} • ${$('prov-gps-mode').value === 'ENABLED' ? 'GPS ON' : 'NO GPS'}`;
  updateTuningSummary();
}

function renderProfileDetail() {
  const bp = state.blueprint;
  if (!bp || !bp.profiles[state.selectedProfile]) return;
  const p = bp.profiles[state.selectedProfile];
  const hwClass = inferHwClass(p);
  const rpKey = inferRolePreset(p);
  state.draftRolePreset = rpKey;

  $('selected-profile-title').textContent = p.label;
  $('selected-profile-role').textContent = `${p.role} • ${p.has_gps ? 'GPS ON' : 'NO GPS'}`;
  $('selected-profile-summary').textContent = `${p.vehicle_role} — ${p.hw_summary}`;
  $('prov-long').value = p.long_name;
  $('prov-short').value = p.short_name;

  populateCatalogSelects();
  if ($('prov-hw-class')) $('prov-hw-class').value = hwClass;
  if ($('prov-tx-power')) {
    const txSel = $('prov-tx-power');
    const valStr = String(p.tx_power ?? 0);
    if (!Array.from(txSel.options).some((o) => o.value === valStr)) {
      const opt = document.createElement('option');
      opt.value = valStr;
      opt.textContent = `${valStr} dBm (custom)`;
      txSel.appendChild(opt);
    }
    txSel.value = valStr;
  }
  if ($('prov-gps-mode')) $('prov-gps-mode').value = p.has_gps ? 'ENABLED' : 'NOT_PRESENT';
  if ($('prov-cadence')) $('prov-cadence').value = p.cadence || (p.smart_min_interval >= 120 ? 'battery_saver' : 'normal');
  if ($('prov-rebroadcast')) $('prov-rebroadcast').value = p.rebroadcast_mode || 'ALL';
  if ($('prov-rx-boost')) $('prov-rx-boost').checked = Boolean(p.rx_boosted_gain);
  if ($('prov-sf-server')) $('prov-sf-server').checked = Boolean(p.store_forward_server);

  renderRolePills('role-pill-bar', rpKey, applyRolePresetToTuning);
  renderRoleSubProfileInfo(rpKey);
  updateTuningSummary();

  $('profile-advisories').innerHTML = (p.advisories || []).map((a) => `<li>${esc(a)}</li>`).join('');
  if (p.key === 'lead_v4' || hwClass === 'pa_base') {
    const isTcp = Boolean(state.status && state.status.connected && state.status.transport === 'tcp');
    $('prov-v4-wifi-enabled').checked = Boolean(bp.v4_wifi_enabled) || isTcp;
    $('prov-v4-wifi-ssid').value = bp.v4_wifi_ssid || '';
    $('prov-v4-wifi-psk').value = bp.v4_wifi_psk || '';
  }
  syncV4WifiUi();
  renderTargetStrip();
}

function renderAudit(audit) {
  const badge = $('audit-summary-badge');
  badge.textContent = `${audit.passed}/${audit.total} PASS` + (audit.warned ? ` • ${audit.warned} WARN` : '') + (audit.failed ? ` • ${audit.failed} FAIL` : '');
  badge.className = `badge ${audit.failed ? 'err' : (audit.warned ? 'warn' : 'ok')}`;
  $('audit-tbody').innerHTML = (audit.checks || []).map((c) => {
    const cls = c.status === 'pass' ? 'ok' : (c.status === 'warn' ? 'warn' : 'err');
    return `
      <tr>
        <td><strong>${esc(c.label)}</strong>${c.note ? `<div class="small text-muted">${esc(c.note)}</div>` : ''}</td>
        <td class="mono">${esc(c.expected)}</td>
        <td class="mono">${esc(c.actual)}</td>
        <td><span class="badge ${cls}">${esc(c.status.toUpperCase())}</span></td>
      </tr>
    `;
  }).join('');
}

async function saveBlueprintFromForm() {
  const bp = JSON.parse(JSON.stringify(state.blueprint));
  bp.region = $('bp-region').value;
  bp.channel_num = Number($('bp-slot').value);
  bp.convoy_channel_name = $('bp-ch0-name').value.trim() || 'Convoy';
  bp.public_channel_name = $('bp-ch1-name').value.trim() || 'LongFast';
  bp.public_preset = $('bp-pub-preset').value;
  bp.secure_preset = $('bp-sec-preset').value;
  bp.convoy_psk = $('bp-psk').value.trim();
  bp.fixed_ble_pin = Number($('bp-pin').value);
  bp.admin_public_key = $('bp-admin-key').value.trim();
  bp.use_aead = $('bp-aead').checked;
  if ($('prov-v4-wifi-enabled')) bp.v4_wifi_enabled = $('prov-v4-wifi-enabled').checked;
  if ($('prov-v4-wifi-ssid')) bp.v4_wifi_ssid = $('prov-v4-wifi-ssid').value.trim();
  if ($('prov-v4-wifi-psk')) bp.v4_wifi_psk = $('prov-v4-wifi-psk').value;
  try {
    const res = await api('/api/blueprint', { method: 'PUT', body: JSON.stringify(bp) });
    state.blueprint = res.blueprint;
    state.channelUrls = { public: res.channel_url_public, secure: res.channel_url_secure };
    renderChannelQR();
    toast('Convoy blueprint saved & QR updated.', 'ok');
  } catch (err) {
    toast(`Save failed: ${err.message}`, 'err');
  }
}

/* ---------- Tab 4: Backups & Mode Switch ---------- */
async function refreshBackups() {
  const res = await api('/api/backups');
  state.backups = res.backups || [];
  const tb = $('backups-tbody');
  if (!state.backups.length) {
    tb.innerHTML = '<tr><td colspan="4" class="text-muted">No backups yet. Click <strong>Backup Connected</strong> to snapshot keys + config.</td></tr>';
  } else {
    tb.innerHTML = state.backups.map((b) => `
      <tr>
        <td><strong>${esc(b.short_name || 'NODE')}</strong><div class="mono small text-muted">${esc(b.node_id)}</div></td>
        <td>${esc(b.label)}<div class="mono small text-muted">${esc(b.created_at)}</div></td>
        <td class="mono small">${esc(b.public_key_sha256 || '—')}</td>
        <td>
          <div class="inline-row">
            <button class="btn btn-sm" data-bk-view="${esc(b.filename)}">View</button>
            <button class="btn btn-sm btn-primary" data-bk-restore="${esc(b.filename)}">Restore</button>
          </div>
        </td>
      </tr>
    `).join('');
    tb.querySelectorAll('[data-bk-view]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const d = await api(`/api/backups/file/${encodeURIComponent(btn.dataset.bkView)}`);
        $('backup-viewer').textContent = d.yaml_text;
      });
    });
    tb.querySelectorAll('[data-bk-restore]').forEach((btn) => {
      btn.addEventListener('click', () => openRestoreModal(btn.dataset.bkRestore));
    });
  }

  for (const id of ['diff-a', 'diff-b']) {
    const sel = $(id);
    const prev = sel.value;
    sel.innerHTML = state.backups.map((b) => `<option value="${esc(b.filename)}">${esc(b.short_name)} (${esc(b.label)})</option>`).join('');
    if (prev && state.backups.some((b) => b.filename === prev)) sel.value = prev;
  }
  if (state.backups.length >= 2 && $('diff-a').value === $('diff-b').value) {
    $('diff-b').selectedIndex = 1;
  }
}

function openRestoreModal(filename) {
  state.pendingRestoreFile = filename;
  const bk = state.backups.find((b) => b.filename === filename);
  const local = (state.status && state.status.local_node) || {};
  $('restore-modal-info').innerHTML = `
    Snapshot: <code>${esc(filename)}</code><br/>
    Backup Node: <strong>${esc(bk ? bk.node_id : '')}</strong> • Key SHA: <code>${esc(bk ? bk.public_key_sha256 : '')}</code><br/>
    Connected Node: <strong>${esc(local.node_id || 'none')}</strong>
  `;
  $('restore-mode-select').value = 'settings_only';
  $('restore-confirm-overwrite').checked = false;
  $('restore-confirm-wrap').style.display = 'none';
  $('restore-modal-warning').textContent = '';
  $('modal-restore').classList.add('open');
}

/* ---------- Tab 5: Packet Log, Chat & Tools ---------- */
function renderNodeSelectors() {
  const sel = $('tr-dest');
  const prev = sel.value;
  sel.innerHTML = state.nodes.map((n) => `<option value="${esc(n.node_id)}">${esc(n.long_name || n.node_id)} (${esc(n.node_id)})</option>`).join('');
  if (prev && state.nodes.some((n) => n.node_id === prev)) sel.value = prev;
}

function renderPacketsAndChat() {
  const nameMap = new Map(state.nodes.map((n) => [n.node_id, n.short_name || n.node_id]));
  const tb = $('packets-tbody');
  tb.innerHTML = state.packets.map((p, idx) => {
    const t = (p.ts || '').slice(11, 19);
    const frm = nameMap.get(p.from_id) || p.from_id;
    const snr = p.snr != null ? `${Number(p.snr).toFixed(1)}` : '—';
    const rssi = p.rssi != null ? `/${Math.round(p.rssi)}` : '';
    const hops = p.hops_away != null ? `${p.hops_away}` : '—';
    return `
      <tr class="clickable" data-pidx="${idx}">
        <td class="mono">${esc(t)}</td>
        <td class="mono">${esc(frm)}</td>
        <td class="mono">${p.channel}</td>
        <td><span class="badge">${esc(p.portnum)}</span></td>
        <td class="mono" style="color:${snrColor(p.snr)}">${snr}${rssi}</td>
        <td class="mono">${hops}</td>
        <td>${esc(p.summary)}</td>
      </tr>
    `;
  }).join('');
  tb.querySelectorAll('tr.clickable').forEach((tr) => {
    tr.addEventListener('click', () => {
      const p = state.packets[Number(tr.dataset.pidx)];
      let decoded = p.payload_json;
      try { decoded = JSON.stringify(JSON.parse(p.payload_json), null, 2); } catch {}
      $('packet-inspector').textContent = JSON.stringify({
        ts: p.ts,
        from: p.from_id,
        to: p.to_id,
        channel: p.channel,
        portnum: p.portnum,
        snr: p.snr,
        rssi: p.rssi,
        hops_away: p.hops_away,
        distance_m: p.distance_m,
      }, null, 2) + '\n\n' + decoded;
    });
  });

  const texts = state.packets.filter((p) => p.portnum === 'TEXT_MESSAGE_APP').slice(0, 30).reverse();
  const feedEl = $('chat-feed');
  feedEl.innerHTML = texts.length ? texts.map((m) => `
    <div class="chat-msg">
      <div class="chat-meta">${esc(nameMap.get(m.from_id) || m.from_id)} • Ch ${m.channel} • ${esc((m.ts || '').slice(11, 19))}</div>
      <div>${esc(m.summary)}</div>
    </div>
  `).join('') : '<div class="small text-muted">No messages yet.</div>';
  feedEl.scrollTop = feedEl.scrollHeight;
}

function renderTraceroutes() {
  const nameMap = new Map(state.nodes.map((n) => [n.node_id, n.short_name || n.node_id]));
  const el = $('tr-history');
  if (!state.traceroutes.length) {
    el.innerHTML = '<div class="text-muted">No traceroutes run yet.</div>';
    return;
  }
  el.innerHTML = state.traceroutes.slice(0, 5).map((tr) => {
    const chain = [tr.from_id, ...(tr.route || []), tr.to_id];
    const parts = [];
    for (let i = 0; i < chain.length; i++) {
      parts.push(`<span class="tr-hop">${esc(nameMap.get(chain[i]) || chain[i])}</span>`);
      if (i < (tr.snr_towards || []).length) {
        parts.push(`<span class="mono" style="color:${snrColor(tr.snr_towards[i])}">→ ${tr.snr_towards[i]}dB →</span>`);
      }
    }
    return `<div class="tr-path">${parts.join('')}</div>`;
  }).join('');
}

/* ---------- Event Wiring ---------- */
function wireEvents() {
  $('conn-transport').addEventListener('change', updateTransportInputs);
  $('btn-refresh-ports').addEventListener('click', scanPorts);
  $('btn-connect').addEventListener('click', handleConnectToggle);
  $('btn-convoy-filter').addEventListener('click', () => {
    state.convoyOnly = !state.convoyOnly;
    renderMonitor();
  });
  $('btn-run-exercise').addEventListener('click', async () => {
    const btn = $('btn-run-exercise');
    const panel = $('exercise-result');
    btn.disabled = true;
    panel.style.display = 'block';
    panel.innerHTML = '<div class="small text-muted">Running Convoy RF Exercise (local_stats + Ch 0 DM ACKs + telemetry polls)…</div>';
    try {
      const res = await api('/api/tools/convoy-exercise', { method: 'POST', body: JSON.stringify({}) });
      const rows = (res.targets || []).map((t) => {
        const ackBadge = t.ack_ok
          ? '<span class="badge ok">ACK OK</span>'
          : `<span class="badge err">${esc(t.ack_error || 'FAIL')}</span>`;
        const snr = t.snr != null ? `${Number(t.snr).toFixed(1)} dB` : '—';
        const bat = t.battery_level != null ? `${Math.round(t.battery_level)}%` : '—';
        const air = t.air_util_tx != null ? `${Number(t.air_util_tx).toFixed(2)}%` : '—';
        const gps = t.has_gps_fix ? '<span class="badge ok">FIX</span>' : '<span class="badge warn">NO FIX</span>';
        return `<tr><td class="mono"><strong>${esc(t.short_name)}</strong> <span class="text-muted">${esc(t.node_id)}</span></td><td>${ackBadge}</td><td class="mono">${snr}</td><td class="mono">${bat}</td><td class="mono">${air}</td><td>${gps}</td></tr>`;
      }).join('');
      panel.innerHTML = `
        <div class="panel-title"><span>Convoy RF Exercise Scorecard</span><span class="badge info">${esc(res.summary || '')}</span></div>
        <div class="table-wrap"><table><thead><tr><th>Node</th><th>ACK</th><th>SNR</th><th>Bat</th><th>AirTX</th><th>GPS</th></tr></thead><tbody>${rows || '<tr><td colspan="6" class="text-muted">No bound remote convoy nodes yet.</td></tr>'}</tbody></table></div>
      `;
      toast(`Convoy RF check: ${res.summary}`, 'ok');
      await refreshLiveData();
    } catch (e) {
      panel.innerHTML = `<div class="small" style="color:var(--err);">Exercise failed: ${esc(e.message)}</div>`;
      toast(e.message, 'err');
    } finally {
      btn.disabled = false;
      await refreshOpsStatus();
    }
  });
  $('btn-poll-all').addEventListener('click', async () => {
    try {
      const res = await api('/api/tools/telemetry-poll', { method: 'POST', body: JSON.stringify({ destination: '^local', telemetry_type: 'local_stats' }) });
      toast(res.message, 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });
  $('trend-node-select').addEventListener('change', renderTrendCharts);

  // Map controls
  $('map-base-select').addEventListener('change', (e) => {
    state.preferredBase = e.target.value;
    state.mapBaseApplied = true;
    convoyMap.setBaseLayer(e.target.value);
  });
  ['chk-convoy-only', 'chk-tracks', 'chk-links', 'chk-range', 'chk-follow'].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener('change', renderMap);
  });
  $('btn-fit-fleet').addEventListener('click', () => {
    const pts = state.nodes.filter((n) => n.lat != null && n.lon != null).map((n) => [n.lat, n.lon]);
    convoyMap.fitBounds(pts);
  });

  // Morocco 2027 route sync
  $('btn-sync-morocco').addEventListener('click', async () => {
    const btn = $('btn-sync-morocco');
    btn.disabled = true;
    try {
      const res = await api('/api/tracks/sync-morocco', { method: 'POST' });
      state.routeGeojsonCache = {};
      const trkRes = await api('/api/tracks');
      state.tracks = trkRes.tracks || [];
      for (const t of state.tracks) {
        if (state.routeVisible[t.id] === undefined) {
          state.routeVisible[t.id] = Boolean(t.default_visible);
        }
      }
      renderRoutesList();
      await loadVisibleRouteGeojsons();
      renderMap();
      await updateOtmEstimate();
      toast(`Synced ${res.count} routes from gavin2n/morocco-2027.`, 'ok');
    } catch (e) {
      toast(`Route sync failed: ${e.message}`, 'err');
    } finally {
      btn.disabled = false;
    }
  });

  // Offline OpenTopoMap pack controls
  $('otm-scope').addEventListener('change', updateOtmEstimate);
  $('otm-maxzoom').addEventListener('change', updateOtmEstimate);
  $('btn-otm-download').addEventListener('click', async () => {
    try {
      const res = await api('/api/tiles/opentopo/download', {
        method: 'POST',
        body: JSON.stringify(getOtmPlanPayload()),
      });
      if (res.status) renderOtmStatus(res.status);
      toast(res.message || 'Started OpenTopoMap download.', res.ok ? 'ok' : 'warn');
      if (res.ok) startOtmPolling();
    } catch (e) {
      toast(`Download failed: ${e.message}`, 'err');
    }
  });
  $('btn-otm-cancel').addEventListener('click', async () => {
    try {
      const res = await api('/api/tiles/opentopo/cancel', { method: 'POST' });
      if (res.status) renderOtmStatus(res.status);
      toast(res.message || 'Cancellation requested.', 'warn');
    } catch (e) {
      toast(e.message, 'err');
    }
  });

  // Track drag & drop
  const dz = $('track-dropzone');
  const fi = $('track-file-input');
  dz.addEventListener('click', () => fi.click());
  dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('dragover'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
  dz.addEventListener('drop', async (e) => {
    e.preventDefault();
    dz.classList.remove('dragover');
    if (e.dataTransfer.files.length) await uploadTrack(e.dataTransfer.files[0]);
  });
  fi.addEventListener('change', async () => {
    if (fi.files.length) await uploadTrack(fi.files[0]);
  });

  // Blueprint & Setup
  $('btn-save-blueprint').addEventListener('click', saveBlueprintFromForm);
  $('btn-open-add-device').addEventListener('click', openAddDeviceModal);
  $('btn-add-device-cancel').addEventListener('click', () => $('modal-add-device').classList.remove('open'));
  $('add-dev-hw').addEventListener('change', () => {
    const hw = getHwPresets()[$('add-dev-hw').value];
    if (hw && hw.default_role_preset) state.addDevRole = hw.default_role_preset;
    syncAddDeviceModal();
  });
  $('btn-add-device-confirm').addEventListener('click', async () => {
    const payload = {
      hardware_class: $('add-dev-hw').value,
      role_preset: state.addDevRole,
      label: $('add-dev-label').value.trim() || null,
      long_name: $('add-dev-long').value.trim() || null,
      short_name: $('add-dev-short').value.trim() || null,
    };
    try {
      const res = await api('/api/blueprint/profiles', { method: 'POST', body: JSON.stringify(payload) });
      state.blueprint = res.blueprint;
      state.selectedProfile = res.profile_key;
      renderProfilePicker();
      renderProfileDetail();
      $('modal-add-device').classList.remove('open');
      toast(`Added ${res.profile.label} to group.`, 'ok');
    } catch (e) {
      toast(`Add device failed: ${e.message}`, 'err');
    }
  });

  // RF tuning drawer listeners
  ['prov-hw-class', 'prov-tx-power', 'prov-gps-mode', 'prov-cadence', 'prov-rebroadcast', 'prov-rx-boost', 'prov-sf-server'].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener('change', () => {
      if (id === 'prov-hw-class') {
        const hw = getHwPresets()[el.value];
        if (hw) {
          $('prov-tx-power').value = String(hw.default_tx_power ?? 0);
          $('prov-gps-mode').value = hw.has_gps ? 'ENABLED' : 'NOT_PRESENT';
          $('prov-rx-boost').checked = Boolean(hw.default_rx_boost);
          if (!hw.supports_store_forward) $('prov-sf-server').checked = false;
        }
      }
      updateTuningSummary();
    });
  });

  $('btn-save-device-tuning').addEventListener('click', async () => {
    const payload = {
      hardware_class: $('prov-hw-class').value,
      role_preset: state.draftRolePreset || undefined,
      long_name: $('prov-long').value.trim() || null,
      short_name: $('prov-short').value.trim() || null,
      tx_power: Number($('prov-tx-power').value || 0),
      rx_boosted_gain: $('prov-rx-boost').checked,
      has_gps: $('prov-gps-mode').value === 'ENABLED',
      cadence: $('prov-cadence').value,
      rebroadcast_mode: $('prov-rebroadcast').value,
      store_forward_server: $('prov-sf-server').checked,
    };
    try {
      const res = await api(`/api/blueprint/profiles/${encodeURIComponent(state.selectedProfile)}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      state.blueprint = res.blueprint;
      renderProfilePicker();
      renderProfileDetail();
      toast(`Saved tuning for ${res.profile.label}.`, 'ok');
    } catch (e) {
      toast(`Save device failed: ${e.message}`, 'err');
    }
  });

  // Tailor Guest Invite modal
  $('btn-tailor-guest').addEventListener('click', openTailorGuestModal);
  $('btn-tg-cancel').addEventListener('click', () => $('modal-tailor-guest').classList.remove('open'));
  $('tg-hw').addEventListener('change', () => {
    const hw = getHwPresets()[$('tg-hw').value];
    if (hw && hw.default_role_preset) state.tgRole = hw.default_role_preset;
    syncTailorGuestModal();
  });
  $('btn-tg-download').addEventListener('click', () => {
    const params = new URLSearchParams({
      hardware_class: $('tg-hw').value,
      role_preset: state.tgRole,
      download: 'true',
    });
    const ln = $('tg-long').value.trim();
    const sn = $('tg-short').value.trim();
    if (ln) params.set('long_name', ln);
    if (sn) params.set('short_name', sn);
    window.location.href = `/api/secrets/export-guest?${params.toString()}`;
    $('modal-tailor-guest').classList.remove('open');
    toast('Downloading tailored sahara_guest_invite.json…', 'ok');
  });

  $('btn-gen-psk').addEventListener('click', async () => {
    try {
      const res = await api('/api/blueprint/generate-psk', { method: 'POST' });
      state.blueprint.convoy_psk = res.convoy_psk;
      state.channelUrls = { public: res.channel_url_public, secure: res.channel_url_secure };
      $('bp-psk').value = res.convoy_psk;
      renderChannelQR();
      toast('Generated new random AES-256 convoy PSK.', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-gen-pin').addEventListener('click', async () => {
    const res = await api('/api/blueprint/generate-pin', { method: 'POST' });
    state.blueprint.fixed_ble_pin = res.fixed_ble_pin;
    $('bp-pin').value = res.fixed_ble_pin;
    toast(`Generated Fixed BLE PIN: ${res.fixed_ble_pin}`, 'ok');
  });
  $('btn-grab-admin').addEventListener('click', async () => {
    try {
      const res = await api('/api/blueprint/grab-admin-key', { method: 'POST' });
      state.blueprint.admin_public_key = res.admin_public_key;
      $('bp-admin-key').value = res.admin_public_key;
      toast('Admin public key grabbed from connected radio.', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-qr-public').addEventListener('click', () => { state.qrMode = 'public'; renderChannelQR(); });
  $('btn-qr-secure').addEventListener('click', () => { state.qrMode = 'secure'; renderChannelQR(); });
  $('btn-copy-url').addEventListener('click', () => {
    navigator.clipboard.writeText($('channel-url-text').value).then(() => toast('Channel URL copied.', 'ok')).catch(() => {});
  });

  // V4 Wi-Fi / TCP panel controls
  $('prov-v4-wifi-enabled').addEventListener('change', syncV4WifiUi);
  $('btn-toggle-wifi-psk').addEventListener('click', () => {
    const inp = $('prov-v4-wifi-psk');
    const show = inp.type === 'password';
    inp.type = show ? 'text' : 'password';
    $('btn-toggle-wifi-psk').textContent = show ? 'Hide' : 'Show';
  });

  // Guided Provisioning Buttons
  $('btn-step-backup').addEventListener('click', async () => {
    setWizardBusy('btn-step-backup', 'Backing up…');
    try {
      const res = await api('/api/backups/create', { method: 'POST', body: JSON.stringify({ label: `pre_${state.selectedProfile}` }) });
      toast(`Backup saved: ${res.backup.filename}`, 'ok');
      await refreshBackups();
    } catch (e) {
      toast(e.message, 'err');
    } finally {
      clearWizardBusy();
      await refreshOpsStatus();
    }
  });
  $('btn-step-reset').addEventListener('click', () => {
    $('reset-phrase').value = '';
    $('reset-wipe-keys').checked = false;
    $('modal-reset').classList.add('open');
  });
  $('btn-step-provision').addEventListener('click', async () => {
    setWizardBusy('btn-step-provision', 'Provisioning…');
    try {
      const selProf = state.blueprint && state.blueprint.profiles && state.blueprint.profiles[state.selectedProfile];
      const hwClass = $('prov-hw-class') ? $('prov-hw-class').value : inferHwClass(selProf);
      const rpObj = getRolePresets()[state.draftRolePreset];
      const isPaBase = state.selectedProfile === 'lead_v4' || hwClass === 'pa_base';
      const favIds = (rpObj && rpObj.role === 'CLIENT_BASE') || state.selectedProfile === 'lead_v4'
        ? state.nodes.filter((n) => n.node_id !== (state.status.local_node && state.status.local_node.node_id)).map((n) => n.node_id)
        : [];
      const payload = {
        profile_key: state.selectedProfile,
        override_long_name: $('prov-long').value.trim(),
        override_short_name: $('prov-short').value.trim(),
        auto_backup: $('prov-auto-backup').checked,
        set_admin_key: $('prov-admin-key').checked,
        apply_v4_gps_pins: $('prov-v4-pins').checked,
        favorite_node_ids: favIds,
        hardware_class: hwClass,
        role_preset: state.draftRolePreset || undefined,
        role: rpObj ? rpObj.role : undefined,
        rebroadcast_mode: $('prov-rebroadcast') ? $('prov-rebroadcast').value : undefined,
        tx_power: $('prov-tx-power') ? Number($('prov-tx-power').value || 0) : undefined,
        rx_boosted_gain: $('prov-rx-boost') ? $('prov-rx-boost').checked : undefined,
        has_gps: $('prov-gps-mode') ? ($('prov-gps-mode').value === 'ENABLED') : undefined,
        cadence: $('prov-cadence') ? $('prov-cadence').value : undefined,
        store_forward_server: $('prov-sf-server') ? $('prov-sf-server').checked : undefined,
      };
      if (isPaBase) {
        payload.v4_wifi_enabled = $('prov-v4-wifi-enabled').checked;
        payload.v4_wifi_ssid = $('prov-v4-wifi-ssid').value.trim();
        payload.v4_wifi_psk = $('prov-v4-wifi-psk').value;
      }
      const res = await api('/api/provision', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (res.blueprint) {
        state.blueprint = res.blueprint;
      }
      renderAudit(res.audit);
      toast(`Provisioned ${state.selectedProfile} (${res.audit.passed}/${res.audit.total} checks PASS)`, res.audit.failed ? 'warn' : 'ok');
      if (res.notes && res.notes.length) {
        toast(res.notes[0], 'info');
      }
      await refreshBackups();
      await refreshLiveData();
    } catch (e) {
      toast(`Provision failed: ${e.message}`, 'err');
    } finally {
      clearWizardBusy();
      await refreshOpsStatus();
    }
  });
  $('btn-step-audit').addEventListener('click', async () => {
    setWizardBusy('btn-step-audit', 'Auditing…');
    try {
      const audit = await api('/api/audit', { method: 'POST', body: JSON.stringify({ profile_key: state.selectedProfile }) });
      renderAudit(audit);
      toast(`Audit complete: ${audit.passed}/${audit.total} PASS`, audit.failed ? 'warn' : 'ok');
    } catch (e) {
      toast(e.message, 'err');
    } finally {
      clearWizardBusy();
      await refreshOpsStatus();
    }
  });

  // Flasher Debug Console toolbar
  $('chk-ops-verbose').addEventListener('change', renderOpsConsole);
  $('btn-ops-copy').addEventListener('click', async () => {
    const txt = formatOpsLogPlain();
    if (!txt) {
      toast('No log lines to copy.', 'warn');
      return;
    }
    try {
      await navigator.clipboard.writeText(txt);
      toast('Copied debug log to clipboard.', 'ok');
    } catch {
      toast('Clipboard unavailable — use Download .log instead.', 'warn');
    }
  });
  $('btn-ops-clear').addEventListener('click', async () => {
    try {
      await api('/api/ops/clear', { method: 'POST' });
      state.opsLogs = [];
      await refreshOpsStatus();
      toast('Debug console cleared.', 'info');
    } catch (e) {
      toast(e.message, 'err');
    }
  });

  // Backups & Mode Switch
  $('btn-refresh-backups').addEventListener('click', refreshBackups);
  $('btn-create-backup').addEventListener('click', async () => {
    try {
      const label = $('backup-label-input').value.trim() || 'manual';
      const res = await api('/api/backups/create', { method: 'POST', body: JSON.stringify({ label }) });
      toast(`Saved ${res.backup.filename}`, 'ok');
      await refreshBackups();
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-run-diff').addEventListener('click', async () => {
    const a = $('diff-a').value, b = $('diff-b').value;
    if (!a || !b) return;
    try {
      const res = await api('/api/backups/diff', { method: 'POST', body: JSON.stringify({ file_a: a, file_b: b }) });
      if (!res.has_changes) {
        $('backup-viewer').textContent = 'No differences between selected snapshots (ignoring timestamp).';
        return;
      }
      $('backup-viewer').innerHTML = res.diff.split('\n').map((ln) => {
        if (ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('@@')) return `<span class="diff-hdr">${esc(ln)}</span>`;
        if (ln.startsWith('+')) return `<span class="diff-add">${esc(ln)}</span>`;
        if (ln.startsWith('-')) return `<span class="diff-del">${esc(ln)}</span>`;
        return esc(ln);
      }).join('\n');
    } catch (e) { toast(e.message, 'err'); }
  });

  document.querySelectorAll('[data-mode-switch]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const mode = btn.dataset.modeSwitch;
      const target = btn.dataset.target;
      try {
        const res = await api('/api/mode-switch', {
          method: 'POST',
          body: JSON.stringify({ target, mode }),
        });
        const resEl = $('mode-switch-result');
        resEl.textContent = JSON.stringify(res.results, null, 2);
        resEl.style.display = 'block';
        toast(`Switched ${target} → ${mode === 'offgrid_secure' ? 'Off-Grid Secure' : 'Public + Convoy'}`, 'ok');
        await refreshAllData();
      } catch (e) { toast(e.message, 'err'); }
    });
  });

  // Secrets Bundle (1Password single-file JSON export/import)
  $('btn-copy-secrets').addEventListener('click', async () => {
    try {
      const res = await api('/api/secrets/export');
      await navigator.clipboard.writeText(JSON.stringify(res, null, 2));
      const bCount = Object.keys(res.backups || {}).length;
      toast(`Copied full secrets JSON (blueprint + ${bCount} backup(s)) — paste into 1Password.`, 'ok');
    } catch (e) { toast(`Copy failed: ${e.message}`, 'err'); }
  });
  $('btn-import-secrets').addEventListener('click', () => {
    $('secrets-file-input').value = '';
    $('secrets-json-input').value = '';
    $('modal-import-secrets').classList.add('open');
  });
  $('secrets-file-input').addEventListener('change', async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    $('secrets-json-input').value = await file.text();
  });
  $('btn-secrets-cancel').addEventListener('click', () => $('modal-import-secrets').classList.remove('open'));
  $('btn-secrets-apply').addEventListener('click', async () => {
    const raw = $('secrets-json-input').value.trim();
    if (!raw) { toast('Paste JSON or choose a .json file first.', 'warn'); return; }
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (e) {
      toast(`Invalid JSON: ${e.message}`, 'err');
      return;
    }
    try {
      const res = await api('/api/secrets/import', { method: 'POST', body: JSON.stringify(parsed) });
      state.blueprint = res.blueprint;
      state.channelUrls = { public: res.channel_url_public, secure: res.channel_url_secure };
      renderBlueprintForm();
      renderChannelQR();
      renderProfilePicker();
      renderProfileDetail();
      await refreshBackups();
      renderMonitor();
      $('modal-import-secrets').classList.remove('open');
      toast(`Imported blueprint + ${res.backups_imported} YAML backup(s).`, 'ok');
    } catch (e) { toast(`Import failed: ${e.message}`, 'err'); }
  });

  // Restore Modal
  $('restore-mode-select').addEventListener('change', (e) => {
    $('restore-confirm-wrap').style.display = e.target.value === 'full_with_keys' ? 'flex' : 'none';
  });
  $('btn-restore-cancel').addEventListener('click', () => $('modal-restore').classList.remove('open'));
  $('btn-restore-apply').addEventListener('click', async () => {
    try {
      const res = await api('/api/backups/restore', {
        method: 'POST',
        body: JSON.stringify({
          filename: state.pendingRestoreFile,
          mode: $('restore-mode-select').value,
          confirm_key_overwrite: $('restore-confirm-overwrite').checked,
        }),
      });
      if (res.blocked) {
        $('restore-modal-warning').textContent = res.message;
        $('restore-confirm-wrap').style.display = 'flex';
        toast('Key-Guard blocked identity overwrite.', 'warn');
        return;
      }
      $('modal-restore').classList.remove('open');
      toast(res.message, 'ok');
      await refreshLiveData();
    } catch (e) { toast(e.message, 'err'); }
  });

  // Reset Modal
  $('btn-reset-cancel').addEventListener('click', () => $('modal-reset').classList.remove('open'));
  $('btn-reset-confirm').addEventListener('click', async () => {
    setWizardBusy('btn-step-reset', 'Resetting…');
    try {
      const res = await api('/api/reset', {
        method: 'POST',
        body: JSON.stringify({
          confirm_phrase: $('reset-phrase').value,
          wipe_keys: $('reset-wipe-keys').checked,
        }),
      });
      $('modal-reset').classList.remove('open');
      toast(res.message, res.ok ? 'ok' : 'err');
      await refreshLiveData();
    } catch (e) {
      toast(e.message, 'err');
    } finally {
      clearWizardBusy();
      await refreshOpsStatus();
    }
  });

  // Chat & Field Tools
  $('btn-send-chat').addEventListener('click', sendChat);
  $('chat-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') sendChat(); });
  $('btn-req-nodeinfo').addEventListener('click', async () => {
    const dest = $('tr-dest').value;
    if (!dest) return;
    try {
      await api('/api/tools/request-nodeinfo', { method: 'POST', body: JSON.stringify({ destination: dest }) });
      toast(`NodeInfo requested from ${dest}`, 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-run-tr').addEventListener('click', async () => {
    const dest = $('tr-dest').value;
    if (!dest) return;
    try {
      await api('/api/tools/traceroute', { method: 'POST', body: JSON.stringify({ destination: dest }) });
      toast(`Traceroute sent to ${dest}`, 'ok');
      await refreshLiveData();
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-pull-v4').addEventListener('click', async () => {
    try {
      const res = await api('/api/tools/pull-v4-csv', { method: 'POST', body: JSON.stringify({ host: $('v4-host').value.trim() }) });
      toast(`Imported ${res.imported} range points (${res.saved_file})`, 'ok');
      await refreshLiveData();
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-rt-on').addEventListener('click', async () => {
    try {
      await api('/api/tools/range-test', { method: 'POST', body: JSON.stringify({ enabled: true, save: true, sender_interval: 0 }) });
      toast('RangeTest RX + Flash Save enabled (ESP32 V4).', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-rt-off').addEventListener('click', async () => {
    try {
      await api('/api/tools/range-test', { method: 'POST', body: JSON.stringify({ enabled: false, save: false, sender_interval: 0 }) });
      toast('RangeTest disabled.', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-sf-sync').addEventListener('click', async () => {
    try {
      const res = await api('/api/tools/store-forward', { method: 'POST', body: JSON.stringify({ window_mins: 240 }) });
      toast(res.message, 'ok');
      await refreshLiveData();
    } catch (e) { toast(e.message, 'err'); }
  });

  $('pkt-filter-port').addEventListener('change', refreshLiveData);
  $('pkt-filter-search').addEventListener('input', () => scheduleRefresh());
  $('btn-refresh-pkts').addEventListener('click', refreshLiveData);
}

async function sendChat() {
  const text = $('chat-input').value.trim();
  if (!text) return;
  try {
    await api('/api/messages/send', {
      method: 'POST',
      body: JSON.stringify({ text, channel: Number($('chat-channel').value) }),
    });
    $('chat-input').value = '';
    await refreshLiveData();
  } catch (e) { toast(e.message, 'err'); }
}

async function uploadTrack(file) {
  const fd = new FormData();
  fd.append('file', file);
  try {
    const res = await api('/api/tracks/upload', { method: 'POST', body: fd });
    const id = res.id || res.filename;
    if (res.geojson && id) {
      state.routeGeojsonCache[id] = res.geojson;
      state.routeVisible[id] = true;
    }
    const trkRes = await api('/api/tracks');
    state.tracks = trkRes.tracks || [];
    renderRoutesList();
    renderMap();
    if (res.bbox) convoyMap.fitBbox(res.bbox);
    toast(`Loaded route overlay: ${res.filename}`, 'ok');
  } catch (e) { toast(e.message, 'err'); }
}

/* ---------- Boot ---------- */
async function boot() {
  initThemeAndTabs();
  wireEvents();
  updateTransportInputs();
  await scanPorts();
  await refreshAllData();
  connectWebSocket();
}

boot().catch((e) => toast(`Init error: ${e.message}`, 'err'));
