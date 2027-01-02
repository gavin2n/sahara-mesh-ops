/* Convoy Mesh Ops — Main ES6 Frontend Controller */
import { ConvoyMap, snrColor } from './map.js';
import { renderMarkdown } from './markdown.js';

const state = {
  status: null,
  blueprint: null,
  catalog: null,
  channelUrls: { public: '', secure: '' },
  qrMode: 'public',
  selectedProfile: 'lead_base',
  draftUseCase: null,
  addDevUseCase: 'phone_client',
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
    let detail = data.detail;
    if (Array.isArray(detail)) {
      // FastAPI 422: show field and message only, never the submitted value
      detail = detail
        .map((d) => `${(d.loc || []).filter((p) => p !== 'body').join('.')}: ${d.msg}`)
        .join('; ');
    }
    const err = new Error(detail || data.message || `HTTP ${resp.status}`);
    err.status = resp.status;
    throw err;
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
  if (state.connecting || st.connecting) {
    chip.className = 'status-chip';
    chip.innerHTML = '<span class="dot"></span>Connecting…';
    $('btn-connect').innerHTML = '<span class="spinner"></span>Cancel';
    $('btn-connect').className = 'btn btn-sm';
  } else if (st.reconnecting) {
    chip.className = 'status-chip';
    chip.innerHTML = '<span class="dot"></span>Reconnecting…';
    $('btn-connect').textContent = 'Disconnect';
    $('btn-connect').className = 'btn btn-sm';
  } else if (st.connected) {
    chip.className = 'status-chip live';
    const label = st.transport === 'demo' ? 'DEMO SIM' : `${st.transport.toUpperCase()} (${st.target})`;
    chip.innerHTML = `<span class="dot"></span>${esc(label)}`;
    $('btn-connect').textContent = 'Disconnect';
    $('btn-connect').className = 'btn btn-sm';
    $('conn-transport').value = st.transport;
    updateTransportInputs();
  } else {
    chip.className = 'status-chip';
    chip.innerHTML = `<span class="dot"></span>${st.link_lost ? 'Connection lost' : 'Disconnected'}`;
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
  const pe = st.packet_errors || {};
  const notes = [];
  if (pe.count) notes.push(`${pe.count} errors`);
  if (pe.jsonl_failed) notes.push(`${pe.jsonl_failed} not in JSONL`);
  $('chip-db').textContent = [`${pkts} pkts`, ...notes].join(' • ');
  $('chip-db').title = pe.last ? `${pe.last.message}: ${pe.last.error}` : '';
  updateRegionUi();
  renderTargetStrip();
}

async function handleConnectToggle() {
  const btn = $('btn-connect');
  if (state.connecting || (state.status && state.status.connecting)) {
    btn.disabled = true;
    try {
      state.status = await api('/api/disconnect', { method: 'POST' });
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      btn.disabled = false;
      renderStatus();
    }
    return;
  }
  if (state.status && (state.status.connected || state.status.reconnecting)) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span>Disconnecting…';
    try {
      state.status = await api('/api/disconnect', { method: 'POST' });
      renderStatus();
      syncV4WifiUi();
      toast('Disconnected from radio.', 'warn');
      await refreshLiveData();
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
  state.connecting = true;
  renderStatus();
  try {
    state.status = await api('/api/connect', { method: 'POST', body: JSON.stringify(body) });
    state.connecting = false;
    renderStatus();
    if (transport === 'tcp') {
      const chk = $('prov-v4-wifi-enabled');
      if (chk) chk.checked = true;
      syncV4WifiUi();
      toast("Connected over Wi-Fi/TCP — 'Enable / Keep Wi-Fi ON' enabled in Fleet Setup.", 'ok');
    } else {
      syncV4WifiUi();
      toast(`Connected via ${transport.toUpperCase()}`, 'ok');
    }
    await refreshAllData();
  } catch (err) {
    if (err.status === 409) toast(err.message, 'info');
    else toast(`Connect failed: ${err.message}`, 'err');
    state.connecting = false;
    try { state.status = await api('/api/status'); } catch {}
  } finally {
    state.connecting = false;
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
        scheduleRefresh(); // the data source may have changed (demo vs. real)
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
  $('chip-mode').title = st.blueprint_warning || '';
  if (st.blueprint_warning && !state.blueprintWarned) {
    state.blueprintWarned = true;
    toast(st.blueprint_warning, 'warn');
  }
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
  const regInfo = getActiveRegionInfo();
  const dutyLimit = regInfo.duty_cycle_pct || null;
  wrap.innerHTML = visibleNodes.map((n) => {
    const bat = n.battery_level != null ? `${Math.round(n.battery_level)}%` : '—';
    const volt = n.voltage != null ? `${Number(n.voltage).toFixed(2)}V` : '';
    const snr = n.snr != null ? `${Number(n.snr).toFixed(1)} dB` : 'LOCAL';
    const rssi = n.rssi != null ? `${Math.round(n.rssi)} dBm` : '';
    const sats = n.sats != null ? `${n.sats} sat` : 'no fix';
    const spd = n.speed != null ? `${Number(n.speed).toFixed(0)} km/h` : '—';
    const airTx = Number(n.air_util_tx || 0);
    const chUtil = Number(n.ch_util || 0);
    const barMax = dutyLimit || 25;
    const dutyPct = Math.min(100, (airTx / barMax) * 100);
    const dutyCls = dutyLimit
      ? (airTx >= dutyLimit * 0.85 ? 'err' : (airTx >= dutyLimit * 0.65 ? 'warn' : ''))
      : (airTx >= 15 ? 'warn' : '');
    const roleCls = n.role === 'CLIENT_BASE' ? 'accent' : (n.role === 'ROUTER_LATE' ? 'warn' : (n.role === 'TAK' || n.role === 'TAK_TRACKER' ? 'info' : 'ok'));

    const alerts = [];
    if (dutyLimit) {
      if (airTx >= dutyLimit * 0.85) alerts.push(`<span class="badge err">Near ${dutyLimit}% Lockout</span>`);
      else if (airTx >= dutyLimit * 0.65) alerts.push('<span class="badge warn">High AirTX</span>');
    } else if (airTx >= 15) {
      alerts.push('<span class="badge warn">High AirTX</span>');
    }
    const prof = boundMap.get(n.node_id);
    if (prof && prof.has_gps && n.lat == null) alerts.push('<span class="badge warn">No GPS Fix</span>');

    const snrHist = state.positions
      .filter((p) => p.node_id === n.node_id && p.snr != null)
      .slice(-20)
      .map((p) => Number(p.snr));

    const dutyLbl = dutyLimit ? `Duty TX (${dutyLimit}% cap)` : 'Air TX Util';
    const dutyVal = dutyLimit
      ? `${airTx.toFixed(1)}% / ${dutyLimit}% (Ch ${chUtil.toFixed(0)}%)`
      : `${airTx.toFixed(1)}% (Ch ${chUtil.toFixed(0)}%)`;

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
          <div class="duty-head"><span>${dutyLbl}</span><span>${dutyVal}</span></div>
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

/* ---------- 3-Axis Device x Use-Case x Region Catalog Helpers ---------- */
function getDevices() {
  return (state.catalog && state.catalog.devices) || {};
}

function getUseCases() {
  return (state.catalog && state.catalog.use_cases) || {};
}

function getRegions() {
  return (state.catalog && state.catalog.regions) || {};
}

function getActiveRegionCode() {
  return (state.blueprint && state.blueprint.region) || 'EU_868';
}

function getActiveRegionInfo() {
  const regs = getRegions();
  const code = getActiveRegionCode();
  return regs[code] || regs.EU_868 || {
    label: 'EU_868 — Europe / UK / North Africa (869.525 MHz)',
    default_slot: 1,
    default_freq_mhz: 869.525,
    duty_cycle_pct: 10,
    max_erp_dbm: 27,
    pa_tx_cap_dbm: 22,
  };
}

function updateRegionUi() {
  const code = getActiveRegionCode();
  const reg = getActiveRegionInfo();
  const slot = (state.blueprint && state.blueprint.channel_num != null) ? state.blueprint.channel_num : reg.default_slot;
  const sub = $('brand-sub');
  if (sub) sub.textContent = `${code} • Meshtastic 2.8 + ATAK V2 • Offline Ready`;
  const mon = $('monitor-meta');
  if (mon) {
    const dutyTxt = reg.duty_cycle_pct ? ` • ${reg.duty_cycle_pct}% Hourly Duty Limit` : ' • No Duty-Cycle Cap';
    mon.textContent = `${code} • Slot ${slot} (${reg.default_freq_mhz} MHz)${dutyTxt}`;
  }
  const modeA = $('mode-a-desc');
  if (modeA) {
    modeA.textContent = `Ch 0 Private Convoy (exact GPS) + Ch 1 Public LongFast (precision=0, muted) • Rebroadcast ALL • ${code} Slot ${slot}`;
  }
}

function inferDeviceId(p) {
  if (!p) return 'generic_gps';
  const devs = getDevices();
  if (p.device_id && devs[p.device_id]) return p.device_id;
  const legacyMap = {
    lead_v4: 'heltec_v4',
    lead_base: 'heltec_v4',
    veh2_t114: 'heltec_t114',
    veh3_t114: 'heltec_t114',
    battery_handheld: 'heltec_t114',
    nav_pocket: 'heltec_mesh_pocket',
    scout_tag: 'rak_wismesh_tag',
    standalone_beacon: 'rak_wismesh_tag',
    wio_l1_pro: 'wio_tracker_l1_pro',
    mobile_gps: 'wio_tracker_l1_pro',
    camp_solar: 'seeed_solar_node',
  };
  if (p.key && legacyMap[p.key] && devs[legacyMap[p.key]]) return legacyMap[p.key];
  const hwMap = {
    gps_handheld: 'generic_gps',
    pa_base: 'generic_pa_base',
    no_gps: 'generic_no_gps',
    compact_tracker: 'generic_tracker',
    solar_relay: 'seeed_solar_node',
  };
  return (p.hardware_class && hwMap[p.hardware_class]) || 'generic_gps';
}

function inferUseCase(p) {
  if (!p) return 'phone_client';
  const ucs = getUseCases();
  if (p.use_case && ucs[p.use_case]) return p.use_case;
  if (p.role === 'ROUTER_LATE') return 'solar';
  if (p.role === 'CLIENT_BASE' || p.store_forward_server) return 'car_powered';
  if (p.role === 'CLIENT_MUTE') {
    if (p.rebroadcast_mode === 'NONE') return p.screen_on_secs === 0 ? 'standalone_tracker' : 'battery_saving';
    return 'phone_client';
  }
  return ['veh2_t114', 'veh3_t114'].includes(p.key) ? 'car_powered' : 'phone_client';
}

function computeDeviceUseCaseDefaults(devId, useCase) {
  const dev = getDevices()[devId] || getDevices().generic_gps;
  const reg = getActiveRegionInfo();
  if (!dev) return null;
  const isEsp32 = ['esp32', 'esp32s3'].includes(String(dev.mcu || '').toLowerCase());
  const hasPa = Boolean(dev.has_external_pa);
  const hasPsram = Boolean(dev.has_psram);
  const hasGps = Boolean(dev.has_gps);
  const supportsRx = dev.supports_rx_boost !== false;
  const display = dev.display || 'none';
  const hasScreen = display !== 'none';
  const paCap = Number(reg.pa_tx_cap_dbm || 22);

  if (useCase === 'car_powered') {
    const role = (hasPa || hasPsram) ? 'CLIENT_BASE' : 'CLIENT';
    return {
      role, rebroadcast_mode: 'ALL', tx_power: hasPa ? paCap : 0,
      rx_boosted_gain: supportsRx, has_gps: hasGps, fixed_position: false,
      cadence: 'normal', gps_attempt_time: hasGps ? 120 : 0,
      store_forward_server: Boolean(hasPsram && role === 'CLIENT_BASE'),
      is_power_saving: false, on_battery_shutdown_after_secs: 0,
      screen_on_secs: hasScreen ? 60 : 0, led_heartbeat_disabled: false,
    };
  }
  if (useCase === 'solar') {
    return {
      role: 'ROUTER_LATE', rebroadcast_mode: 'ALL', tx_power: hasPa ? Math.min(paCap, 22) : 0,
      rx_boosted_gain: Boolean(supportsRx && !isEsp32), has_gps: hasGps, fixed_position: true,
      cadence: 'solar_stationary', gps_attempt_time: hasGps ? 60 : 0,
      store_forward_server: false, is_power_saving: isEsp32, on_battery_shutdown_after_secs: 0,
      screen_on_secs: hasScreen ? 15 : 0, led_heartbeat_disabled: true,
    };
  }
  if (useCase === 'battery_saving') {
    return {
      role: 'CLIENT_MUTE', rebroadcast_mode: 'NONE', tx_power: hasPa ? Math.min(paCap, 20) : 0,
      rx_boosted_gain: false, has_gps: hasGps, fixed_position: false,
      cadence: 'battery_saver', gps_attempt_time: hasGps ? 60 : 0,
      store_forward_server: false, is_power_saving: isEsp32, on_battery_shutdown_after_secs: 0,
      screen_on_secs: hasScreen ? (display === 'eink' ? 60 : 30) : 0, led_heartbeat_disabled: true,
    };
  }
  if (useCase === 'standalone_tracker') {
    return {
      role: 'CLIENT_MUTE', rebroadcast_mode: 'NONE', tx_power: hasPa ? Math.min(paCap, 20) : 0,
      rx_boosted_gain: false, has_gps: hasGps, fixed_position: false,
      cadence: 'battery_saver', gps_attempt_time: hasGps ? 90 : 0,
      store_forward_server: false, is_power_saving: isEsp32, on_battery_shutdown_after_secs: 0,
      screen_on_secs: hasScreen ? 15 : 0, led_heartbeat_disabled: true,
    };
  }
  const role = hasGps ? 'CLIENT' : 'CLIENT_MUTE';
  return {
    role, rebroadcast_mode: 'ALL', tx_power: hasPa ? paCap : 0,
    rx_boosted_gain: supportsRx, has_gps: hasGps, fixed_position: false,
    cadence: 'normal', gps_attempt_time: hasGps ? 120 : 0,
    store_forward_server: false, is_power_saving: false, on_battery_shutdown_after_secs: 0,
    screen_on_secs: hasScreen ? 60 : 0, led_heartbeat_disabled: false,
  };
}

function computeCompatWarnings(devId, useCase, roleOverride, hasGpsOverride) {
  const dev = getDevices()[devId];
  if (!dev) return [];
  const warns = [];
  const effGps = hasGpsOverride !== undefined ? Boolean(hasGpsOverride) : Boolean(dev.has_gps);
  const isEsp32 = ['esp32', 'esp32s3'].includes(String(dev.mcu || '').toLowerCase());
  const effRole = roleOverride || '';

  if (!effGps && useCase === 'standalone_tracker') {
    warns.push('No onboard GPS: cannot track unattended without a paired phone. Switch to Phone Client or add GNSS.');
  }
  if (isEsp32 && ['solar', 'battery_saving', 'standalone_tracker'].includes(useCase)) {
    warns.push('ESP32 draws ~8–10× more idle current than nRF52840. Power Saving Sleep is enabled automatically — prefer nRF52840 for multi-day/solar autonomy.');
  }
  if (dev.has_external_pa && ['battery_saving', 'standalone_tracker'].includes(useCase)) {
    const cap = Math.min(Number(getActiveRegionInfo().pa_tx_cap_dbm || 22), 20);
    warns.push(`External PA draws heavy TX peak current — TX capped at ${cap} dBm. Never power on without an antenna.`);
  }
  if (useCase === 'solar' && ['ROUTER_LATE', 'ROUTER'].includes(effRole)) {
    warns.push('Stationary high-elevation camp/ridge relay ONLY — never leave ROUTER_LATE inside a moving vehicle.');
  }
  if (!effGps && useCase === 'solar') {
    warns.push('No onboard GPS: configure Fixed Position coordinates once mounted on site.');
  }
  return warns;
}

function renderCompatBanner(containerId, warnings) {
  const el = $(containerId);
  if (!el) return;
  if (!warnings || !warnings.length) {
    el.style.display = 'none';
    el.innerHTML = '';
    return;
  }
  el.style.display = 'flex';
  el.innerHTML = warnings.map((w) => `<div>⚠ ${esc(w)}</div>`).join('');
}

function populateCatalogSelects() {
  const devs = getDevices();
  const keys = Object.keys(devs);
  if (keys.length) {
    const groups = new Map();
    for (const k of keys) {
      const d = devs[k];
      const g = d.group || 'Other';
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(d);
    }
    const optsHtml = Array.from(groups.entries()).map(([gName, items]) => {
      const inner = items.map((d) => `<option value="${esc(d.id)}">${esc(d.label)}</option>`).join('');
      return `<optgroup label="${esc(gName)}">${inner}</optgroup>`;
    }).join('');
    for (const id of ['prov-device-id', 'add-dev-device']) {
      const el = $(id);
      if (!el) continue;
      const prev = el.value;
      el.innerHTML = optsHtml;
      if (prev && devs[prev]) el.value = prev;
    }
  }

  const regs = getRegions();
  const regSel = $('bp-region');
  if (regSel && Object.keys(regs).length) {
    const prev = (state.blueprint && state.blueprint.region) || regSel.value || 'EU_868';
    regSel.innerHTML = Object.entries(regs).map(([code, info]) =>
      `<option value="${esc(code)}">${esc(info.label)}</option>`
    ).join('');
    if (regs[prev]) regSel.value = prev;
  }
}

function renderUseCasePills(containerId, activeKey, onPick) {
  const el = $(containerId);
  if (!el) return;
  const ucs = getUseCases();
  const order = ['car_powered', 'solar', 'battery_saving', 'phone_client', 'standalone_tracker'];
  el.innerHTML = order.filter((k) => ucs[k]).map((k) => {
    const u = ucs[k];
    const cls = `role-pill${k === activeKey ? ' selected' : ''}${u.advanced ? ' advanced' : ''}`;
    return `<button type="button" class="${cls}" data-uc-pill="${esc(k)}" title="${esc(u.summary || '')}">${esc(u.short_label || u.label)}</button>`;
  }).join('');
  el.querySelectorAll('[data-uc-pill]').forEach((btn) => {
    btn.addEventListener('click', () => onPick(btn.dataset.ucPill));
  });
}

function setSelectWithCustom(el, value, labelSuffix = ' (custom)') {
  if (!el) return;
  const valStr = String(value ?? 0);
  if (!Array.from(el.options).some((o) => o.value === valStr)) {
    const opt = document.createElement('option');
    opt.value = valStr;
    opt.textContent = `${valStr}${labelSuffix}`;
    el.appendChild(opt);
  }
  el.value = valStr;
}

function formatTuningSummary() {
  const role = $('prov-role') ? $('prov-role').value : 'CLIENT';
  const tx = Number($('prov-tx-power').value || 0);
  const txLbl = tx === 0 ? 'TX Auto' : `TX ${tx} dBm`;
  const rxLbl = $('prov-rx-boost').checked ? 'RX+' : 'RX std';
  const gpsLbl = $('prov-fixed-pos') && $('prov-fixed-pos').checked
    ? 'Fixed Pos'
    : ($('prov-gps-mode').value === 'ENABLED' ? 'GPS ON' : 'No GPS');
  const psLbl = $('prov-power-saving') && $('prov-power-saving').checked ? ' • Sleep ON' : '';
  const sfLbl = $('prov-sf-server').checked ? ' • S&F' : '';
  return `${role} • ${txLbl} • ${rxLbl} • ${gpsLbl}${psLbl}${sfLbl}`;
}

function updateTuningSummary() {
  const el = $('rf-tuning-summary');
  if (el) el.textContent = formatTuningSummary();
  syncV4WifiUi();
}

function buildComposedPreviewText(devId, useCase) {
  const dev = getDevices()[devId];
  const d = computeDeviceUseCaseDefaults(devId, useCase);
  if (!dev || !d) return '';
  const tx = d.tx_power === 0 ? 'Auto / Region Max' : `${d.tx_power} dBm cap`;
  const gps = d.fixed_position ? 'FIXED_POS (no poll)' : (d.has_gps ? `ENABLED (${d.gps_attempt_time}s cap)` : 'NOT_PRESENT (phone GPS)');
  const sf = d.store_forward_server ? 'ON (PSRAM)' : 'OFF';
  const ps = d.is_power_saving ? 'ON (ESP32 sleep)' : 'OFF';
  const strictPin = ['solar', 'standalone_tracker'].includes(useCase) || dev.display === 'none';
  return `Role: ${d.role}  |  Rebroadcast: ${d.rebroadcast_mode}  |  TX: ${tx}\nRX Boost: ${d.rx_boosted_gain ? 'ON' : 'OFF'}  |  GPS: ${gps}\nSleep: ${ps}  |  Screen: ${d.screen_on_secs}s  |  LED Off: ${d.led_heartbeat_disabled ? 'YES' : 'NO'}\nS&F: ${sf}  |  BLE: ${strictPin ? 'Mandatory non-default PIN' : 'Group Fixed PIN'}`;
}

function openAddDeviceModal() {
  const modal = $('modal-add-device');
  if (!modal) return;
  populateCatalogSelects();
  const ln = (state.status && state.status.local_node) || {};
  const det = ln.detected_hardware_class || (state.catalog && state.catalog.detected) || null;
  const devs = getDevices();
  const banner = $('add-dev-detect-banner');

  if (state.status && state.status.connected && ln.hw_model) {
    const devId = (det && det.device_id && devs[det.device_id]) ? det.device_id : 'generic_gps';
    $('add-dev-device').value = devId;
    state.addDevUseCase = (devs[devId] && devs[devId].default_use_case) || 'phone_client';
    banner.style.display = '';
    banner.innerHTML = det && det.detected
      ? `Auto-detected connected <strong>${esc(ln.hw_model)}</strong> → <strong>${esc(devs[devId].label)}</strong> (${esc(ln.node_id || '')})`
      : `Connected <strong>${esc(ln.hw_model)}</strong> — defaulted to <strong>${esc(devs[devId].label)}</strong>. Adjust below if needed.`;
    $('add-dev-long').value = (ln.long_name && !ln.long_name.startsWith('Meshtastic ')) ? ln.long_name.slice(0, 24) : '';
    $('add-dev-short').value = (ln.short_name && ln.short_name.length <= 4) ? ln.short_name : '';
  } else {
    banner.style.display = 'none';
    const curDev = $('add-dev-device').value || 'wio_tracker_l1_pro';
    if (devs[curDev]) $('add-dev-device').value = curDev;
    state.addDevUseCase = (devs[curDev] && devs[curDev].default_use_case) || 'phone_client';
    $('add-dev-long').value = '';
    $('add-dev-short').value = '';
  }
  $('add-dev-label').value = '';
  syncAddDeviceModal();
  modal.classList.add('open');
}

function syncAddDeviceModal() {
  const devId = $('add-dev-device').value || 'generic_gps';
  const dev = getDevices()[devId];
  if (dev) $('add-dev-hw-summary').textContent = dev.hw_summary;
  renderUseCasePills('add-dev-usecase-pills', state.addDevUseCase, (ucKey) => {
    state.addDevUseCase = ucKey;
    syncAddDeviceModal();
  });
  const uc = getUseCases()[state.addDevUseCase];
  const d = computeDeviceUseCaseDefaults(devId, state.addDevUseCase);
  if (uc) {
    $('add-dev-role-desc').textContent = uc.summary || '';
    const warnEl = $('add-dev-role-warn');
    if (uc.warning) {
      warnEl.style.display = '';
      warnEl.textContent = `⚠ ${uc.warning}`;
    } else {
      warnEl.style.display = 'none';
    }
  }
  const compat = computeCompatWarnings(devId, state.addDevUseCase, d && d.role, dev && dev.has_gps)
    .filter((w) => !(uc && uc.warning && w.toLowerCase().includes('router_late')));
  renderCompatBanner('add-dev-compat-warn', compat);
  $('add-dev-preview').textContent = buildComposedPreviewText(devId, state.addDevUseCase);
}

/* ---------- Flasher UX: Readiness Strip, Progress Bar, Step Pills & Debug Console ---------- */
function renderTargetStrip() {
  const el = $('setup-target-strip');
  if (!el) return;
  const st = state.status;
  if (!st || !st.connected) {
    el.className = 'target-strip disconnected';
    el.innerHTML = `
      <div class="target-strip-info">
        <span class="badge warn">DISCONNECTED</span>
        <span class="target-strip-meta">${esc(st && st.link_lost && st.last_error
          ? st.last_error
          : 'Connect a radio over USB Serial, Wi-Fi/TCP, BLE, or Demo Sim before provisioning.')}</span>
      </div>
    `;
    return;
  }
  const ln = st.local_node || {};
  const tLabel = st.transport === 'demo' ? 'DEMO SIM' : `${st.transport.toUpperCase()} (${st.target})`;
  const profiles = (state.blueprint && state.blueprint.profiles) || {};
  const det = ln.detected_hardware_class || {};
  const detDevId = det.device_id || null;
  const detLabel = det.device_label || (detDevId && getDevices()[detDevId] ? getDevices()[detDevId].label : 'Meshtastic');

  // 1. Exact bound Node ID match always wins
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

  // 2. Unbound real radio: offer 1-click Auto-Configure on neutral my_device slot, or match/add
  const selProf = profiles[state.selectedProfile];
  if (!boundKey && st.transport !== 'demo' && ln.node_id) {
    if (state.selectedProfile === 'my_device' && det.detected && detDevId && getDevices()[detDevId]) {
      el.className = 'target-strip';
      el.innerHTML = `
        <div class="target-strip-info">
          <span class="badge info">DETECTED</span>
          <strong>${esc(ln.long_name || ln.node_id)}</strong>
          <span class="target-strip-meta">${esc(ln.node_id)} • ${esc(ln.hw_model || 'hw?')} → <strong>${esc(detLabel)}</strong> • fw ${esc(ln.firmware || '?')}</span>
        </div>
        <button id="btn-autoconfig-mydevice" type="button" class="btn btn-sm btn-primary">Auto-Configure for ${esc(detLabel)}</button>
      `;
      const acBtn = $('btn-autoconfig-mydevice');
      if (acBtn) acBtn.addEventListener('click', () => {
        const dev = getDevices()[detDevId];
        const ucKey = (dev && dev.default_use_case) || 'phone_client';
        $('prov-device-id').value = detDevId;
        state.draftUseCase = ucKey;
        if ($('prov-device-meta') && dev) {
          $('prov-device-meta').textContent = `${dev.mcu.toUpperCase()} • ${dev.radio.toUpperCase()} • Display: ${dev.display} • Flasher target: ${dev.flasher_target}`;
        }
        renderUseCasePills('use-case-pill-bar', ucKey, applyUseCaseToTuning);
        applyDefaultsToTuningForm(detDevId, ucKey);
        if (ln.long_name && !ln.long_name.startsWith('Meshtastic ') && ($('prov-long').value === 'My Radio' || !$('prov-long').value.trim())) {
          $('prov-long').value = ln.long_name.slice(0, 24);
        }
        if (ln.short_name && ln.short_name.length <= 4 && ($('prov-short').value === 'RAD1' || !$('prov-short').value.trim())) {
          $('prov-short').value = ln.short_name;
        }
        renderUseCaseInfo(ucKey, detDevId, $('prov-role').value, $('prov-gps-mode').value === 'ENABLED');
        updateTuningSummary();
        toast(`Applied defaults for ${detLabel} (${ucKey}). Review your callsign and click 3. Provision Profile.`, 'ok');
      });
      return;
    }

    const selMatches = det.detected && detDevId && selProf && inferDeviceId(selProf) === detDevId;
    if (selMatches) {
      el.className = 'target-strip';
      el.innerHTML = `
        <div class="target-strip-info">
          <span class="badge ok">MATCH (UNBOUND)</span>
          <strong>${esc(ln.long_name || ln.node_id)}</strong>
          <span class="target-strip-meta">${esc(ln.node_id)} • ${esc(ln.hw_model || 'hw?')} (${esc(detLabel)}) • fw ${esc(ln.firmware || '?')}</span>
        </div>
        <div class="inline-row">
          <button id="btn-bind-profile" type="button" class="btn btn-sm btn-primary">Bind to This Profile</button>
          <button id="btn-add-connected-radio" type="button" class="btn btn-sm">+ Add as New</button>
        </div>
      `;
      const addBtn = $('btn-add-connected-radio');
      if (addBtn) addBtn.addEventListener('click', openAddDeviceModal);
      const bindBtn = $('btn-bind-profile');
      if (bindBtn) bindBtn.addEventListener('click', async () => {
        try {
          const res = await api('/api/blueprint/bind-node', {
            method: 'POST',
            body: JSON.stringify({ profile_key: state.selectedProfile, node_id: ln.node_id }),
          });
          state.blueprint = res.blueprint;
          renderProfilePicker();
          renderProfileDetail();
          toast(`Bound ${ln.node_id} to ${state.selectedProfile}.`, 'ok');
        } catch (e) { toast(e.message, 'err'); }
      });
      return;
    }

    const otherMatch = (det.detected && detDevId)
      ? Object.keys(profiles).find((k) => !profiles[k].bound_node_id && inferDeviceId(profiles[k]) === detDevId)
      : null;
    if (otherMatch) {
      el.className = 'target-strip mismatch';
      el.innerHTML = `
        <div class="target-strip-info">
          <span class="badge info">HW MATCH</span>
          <strong>${esc(ln.long_name || ln.node_id)}</strong>
          <span class="target-strip-meta">${esc(detLabel)} matches <strong>${esc(profiles[otherMatch].label)}</strong> • ${esc(tLabel)}</span>
        </div>
        <div class="inline-row">
          <button id="btn-automatch-profile" type="button" class="btn btn-sm btn-primary" data-match-profile="${esc(otherMatch)}">Switch Profile</button>
          <button id="btn-add-connected-radio" type="button" class="btn btn-sm">+ Add New</button>
        </div>
      `;
      const autoBtn = $('btn-automatch-profile');
      if (autoBtn) autoBtn.addEventListener('click', () => {
        state.selectedProfile = autoBtn.dataset.matchProfile;
        renderProfilePicker();
        renderProfileDetail();
        toast(`Switched profile to ${state.selectedProfile}.`, 'ok');
      });
      const addBtn = $('btn-add-connected-radio');
      if (addBtn) addBtn.addEventListener('click', openAddDeviceModal);
      return;
    }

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

  // 3. Demo mode or bound profile: check device_id compatibility with selected profile
  const mismatch = det.detected && detDevId && selProf && inferDeviceId(selProf) !== detDevId && st.transport === 'demo' && boundKey;
  if (mismatch) {
    el.className = 'target-strip mismatch';
    el.innerHTML = `
      <div class="target-strip-info">
        <span class="badge err">HW MISMATCH</span>
        <span><strong>${esc(ln.long_name || ln.node_id || 'Radio')}</strong></span>
        <span class="target-strip-meta">${esc(ln.hw_model || '?')} (${esc(detLabel)}) • fw ${esc(ln.firmware || '?')} • ${esc(tLabel)}</span>
      </div>
      <span class="small">Selected profile expects <strong>${esc(getDevices()[inferDeviceId(selProf)]?.label || selProf.label)}</strong></span>
    `;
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
  const devId = ($('prov-device-id') && $('prov-device-id').value) || inferDeviceId(selProf);
  const dev = getDevices()[devId] || {};
  const hasWifi = Boolean(dev.has_wifi) || state.selectedProfile === 'lead_v4';
  const hasV4Pins = Boolean(dev.optional_gps_pins) || state.selectedProfile === 'lead_v4';
  panel.style.display = hasWifi ? '' : 'none';
  if ($('prov-v4-pins') && $('prov-v4-pins').parentElement) {
    $('prov-v4-pins').parentElement.style.display = hasV4Pins ? 'flex' : 'none';
  }
  creds.style.display = chk.checked ? '' : 'none';
  if (hint) {
    const isTcp = Boolean(state.status && state.status.connected && state.status.transport === 'tcp');
    hint.style.color = isTcp ? 'var(--warn)' : '';
    hint.textContent = isTcp
      ? 'Connected via Wi-Fi/TCP — keep this enabled while provisioning so the device stays reachable. Leave SSID/password blank to keep saved credentials.'
      : '2.4 GHz only (e.g. mobile hotspot). Wi-Fi disables BLE on ESP32; leave SSID/password blank to keep credentials already saved on the radio.';
  }
}

/* ---------- Tab 3: Fleet Setup & Provisioning ---------- */
function renderBlueprintForm() {
  const bp = state.blueprint;
  if (!bp) return;
  populateCatalogSelects();
  if ($('bp-region')) $('bp-region').value = bp.region;
  $('bp-slot').value = bp.channel_num;
  $('bp-ch0-name').value = bp.convoy_channel_name;
  $('bp-ch1-name').value = bp.public_channel_name;
  $('bp-pub-preset').value = bp.public_preset;
  $('bp-sec-preset').value = bp.secure_preset;
  $('bp-psk').value = bp.convoy_psk;
  $('bp-pin').value = bp.fixed_ble_pin;
  $('bp-admin-key').value = bp.admin_public_key || '';
  $('bp-aead').checked = Boolean(bp.use_aead);
  updateRegionUi();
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
  const order = [
    'my_device',
    'lead_base', 'mobile_gps', 'battery_handheld', 'standalone_beacon', 'camp_solar',
    'lead_v4', 'veh2_t114', 'veh3_t114', 'nav_pocket', 'scout_tag', 'wio_l1_pro',
  ];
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
    const ucKey = inferUseCase(p);
    const ucLbl = (getUseCases()[ucKey] && getUseCases()[ucKey].short_label) || '';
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
        <div class="hw">${ucLbl ? `<strong>${esc(ucLbl)}</strong> • ` : ''}${esc(p.hw_summary)}${boundBadge ? ` <span style="margin-left:6px;">${boundBadge}</span>` : ''}</div>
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

function renderUseCaseInfo(ucKey, devId, roleOverride, hasGpsOverride) {
  const uc = getUseCases()[ucKey];
  if ($('use-case-desc')) $('use-case-desc').textContent = uc ? (uc.summary || '') : '';
  const warnEl = $('role-warning-banner');
  if (warnEl) {
    if (uc && uc.warning) {
      warnEl.style.display = '';
      warnEl.textContent = `⚠ ${uc.warning}`;
    } else {
      warnEl.style.display = 'none';
    }
  }
  const compat = computeCompatWarnings(devId, ucKey, roleOverride, hasGpsOverride)
    .filter((w) => !(uc && uc.warning && w.toLowerCase().includes('router_late')));
  renderCompatBanner('compat-warning-banner', compat);
}

function syncFixedCoordsUi() {
  $('prov-fixed-coords').style.display = $('prov-fixed-pos').checked ? 'flex' : 'none';
}

function readFixedCoords() {
  const raw = (id) => $(id).value.trim();
  // A number input reports '' for unparsable text, so check validity before treating it as blank
  if (['prov-fixed-lat', 'prov-fixed-lon', 'prov-fixed-alt'].some((id) => $(id).validity.badInput)) {
    throw new Error('Fixed position coordinates must be numbers.');
  }
  const lat = raw('prov-fixed-lat');
  const lon = raw('prov-fixed-lon');
  if (!lat && !lon) return { fixed_latitude: null, fixed_longitude: null };
  if (!lat || !lon) throw new Error('Enter both latitude and longitude, or leave both blank.');
  return {
    fixed_latitude: Number(lat),
    fixed_longitude: Number(lon),
    fixed_altitude: Math.round(Number(raw('prov-fixed-alt') || 0)),
  };
}

function applyDefaultsToTuningForm(devId, ucKey) {
  const d = computeDeviceUseCaseDefaults(devId, ucKey);
  if (!d) return;
  setSelectWithCustom($('prov-role'), d.role, '');
  setSelectWithCustom($('prov-tx-power'), d.tx_power, ' dBm (custom)');
  $('prov-gps-mode').value = d.has_gps ? 'ENABLED' : 'NOT_PRESENT';
  setSelectWithCustom($('prov-gps-attempt'), d.gps_attempt_time, 's (custom)');
  setSelectWithCustom($('prov-cadence'), d.cadence, '');
  $('prov-rebroadcast').value = d.rebroadcast_mode;
  setSelectWithCustom($('prov-screen-on'), d.screen_on_secs, 's (custom)');
  setSelectWithCustom($('prov-shutdown-secs'), d.on_battery_shutdown_after_secs, 's (custom)');
  $('prov-rx-boost').checked = Boolean(d.rx_boosted_gain);
  $('prov-sf-server').checked = Boolean(d.store_forward_server);
  $('prov-power-saving').checked = Boolean(d.is_power_saving);
  $('prov-fixed-pos').checked = Boolean(d.fixed_position);
  syncFixedCoordsUi();
  $('prov-led-off').checked = Boolean(d.led_heartbeat_disabled);
  $('selected-profile-role').textContent = `${d.role} • ${d.fixed_position ? 'FIXED POS' : (d.has_gps ? 'GPS ON' : 'NO GPS')}`;
}

function applyUseCaseToTuning(ucKey) {
  const devId = ($('prov-device-id') && $('prov-device-id').value) || 'generic_gps';
  state.draftUseCase = ucKey;
  renderUseCasePills('use-case-pill-bar', ucKey, applyUseCaseToTuning);
  applyDefaultsToTuningForm(devId, ucKey);
  renderUseCaseInfo(ucKey, devId, $('prov-role').value, $('prov-gps-mode').value === 'ENABLED');
  updateTuningSummary();
}

function renderProfileDetail() {
  const bp = state.blueprint;
  if (!bp || !bp.profiles[state.selectedProfile]) return;
  const p = bp.profiles[state.selectedProfile];
  const devId = inferDeviceId(p);
  const ucKey = inferUseCase(p);
  state.draftUseCase = ucKey;

  $('selected-profile-title').textContent = p.label;
  $('selected-profile-role').textContent = `${p.role} • ${p.fixed_position ? 'FIXED POS' : (p.has_gps ? 'GPS ON' : 'NO GPS')}`;
  $('selected-profile-summary').textContent = `${p.vehicle_role} — ${p.hw_summary}`;
  $('prov-long').value = p.long_name;
  $('prov-short').value = p.short_name;

  populateCatalogSelects();
  if ($('prov-device-id')) $('prov-device-id').value = devId;
  const dev = getDevices()[devId];
  if ($('prov-device-meta') && dev) {
    $('prov-device-meta').textContent = `${dev.mcu.toUpperCase()} • ${dev.radio.toUpperCase()} • Display: ${dev.display} • Flasher target: ${dev.flasher_target}`;
  }
  setSelectWithCustom($('prov-role'), p.role || 'CLIENT', '');
  setSelectWithCustom($('prov-tx-power'), p.tx_power ?? 0, ' dBm (custom)');
  if ($('prov-gps-mode')) $('prov-gps-mode').value = p.has_gps ? 'ENABLED' : 'NOT_PRESENT';
  setSelectWithCustom($('prov-gps-attempt'), p.gps_attempt_time ?? (p.has_gps ? 120 : 0), 's (custom)');
  setSelectWithCustom($('prov-cadence'), p.cadence || (p.smart_min_interval >= 120 ? 'battery_saver' : 'normal'), '');
  if ($('prov-rebroadcast')) $('prov-rebroadcast').value = p.rebroadcast_mode || 'ALL';
  setSelectWithCustom($('prov-screen-on'), p.screen_on_secs ?? 60, 's (custom)');
  setSelectWithCustom($('prov-shutdown-secs'), p.on_battery_shutdown_after_secs ?? 0, 's (custom)');
  if ($('prov-rx-boost')) $('prov-rx-boost').checked = Boolean(p.rx_boosted_gain);
  if ($('prov-sf-server')) $('prov-sf-server').checked = Boolean(p.store_forward_server);
  if ($('prov-power-saving')) $('prov-power-saving').checked = Boolean(p.is_power_saving);
  if ($('prov-fixed-pos')) $('prov-fixed-pos').checked = Boolean(p.fixed_position);
  $('prov-fixed-lat').value = p.fixed_latitude ?? '';
  $('prov-fixed-lon').value = p.fixed_longitude ?? '';
  $('prov-fixed-alt').value = p.fixed_latitude == null ? '' : (p.fixed_altitude ?? 0);
  syncFixedCoordsUi();
  if ($('prov-led-off')) $('prov-led-off').checked = Boolean(p.led_heartbeat_disabled);

  renderUseCasePills('use-case-pill-bar', ucKey, applyUseCaseToTuning);
  renderUseCaseInfo(ucKey, devId, p.role, p.has_gps);
  updateTuningSummary();

  $('profile-advisories').innerHTML = (p.advisories || []).map((a) => `<li>${esc(a)}</li>`).join('');
  if (dev && (dev.has_wifi || p.key === 'lead_v4')) {
    const isTcp = Boolean(state.status && state.status.connected && state.status.transport === 'tcp');
    const isLegacyPa = p.key === 'lead_v4' || p.hardware_class === 'pa_base';
    $('prov-v4-wifi-enabled').checked = Boolean(p.wifi_enabled_default || (isLegacyPa && bp.v4_wifi_enabled)) || isTcp;
    $('prov-v4-wifi-ssid').value = p.wifi_ssid || (isLegacyPa ? (bp.v4_wifi_ssid || '') : '');
    $('prov-v4-wifi-psk').value = p.wifi_psk || (isLegacyPa ? (bp.v4_wifi_psk || '') : '');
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
  // Only save Wi-Fi fields when the selected profile actually exposes the Wi-Fi panel
  const wifiPanel = $('v4-wifi-panel');
  if (wifiPanel && wifiPanel.style.display !== 'none' && bp.profiles && bp.profiles[state.selectedProfile]) {
    const sp = bp.profiles[state.selectedProfile];
    sp.wifi_enabled_default = $('prov-v4-wifi-enabled').checked;
    sp.wifi_ssid = $('prov-v4-wifi-ssid').value.trim();
    sp.wifi_psk = $('prov-v4-wifi-psk').value;
    if (state.selectedProfile === 'lead_v4' || sp.hardware_class === 'pa_base') {
      bp.v4_wifi_enabled = sp.wifi_enabled_default;
      bp.v4_wifi_ssid = sp.wifi_ssid;
      bp.v4_wifi_psk = sp.wifi_psk;
    }
  }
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
  if ($('btn-load-starter')) {
    $('btn-load-starter').addEventListener('click', async () => {
      const pack = ($('starter-pack-select') && $('starter-pack-select').value) || 'generic';
      const label = pack === 'sahara' ? 'Sahara 5-Radio Starter Pack' : 'Generic 5-Use-Case Starter Fleet';
      if (!confirm(`Replace current device profiles with the ${label}? (Convoy PSK, BLE PIN, region, and slot will be kept.)`)) return;
      try {
        const res = await api(`/api/blueprint/load-starter/${encodeURIComponent(pack)}?keep_secrets=true`, { method: 'POST' });
        state.blueprint = res.blueprint;
        state.channelUrls = { public: res.channel_url_public, secure: res.channel_url_secure };
        state.selectedProfile = Object.keys(res.blueprint.profiles || {})[0] || '';
        renderBlueprintForm();
        renderChannelQR();
        renderProfilePicker();
        renderProfileDetail();
        renderMonitor();
        renderStatus();
        toast(`Loaded ${label}.`, 'ok');
      } catch (e) {
        toast(`Load starter pack failed: ${e.message}`, 'err');
      }
    });
  }
  if ($('bp-region')) {
    $('bp-region').addEventListener('change', () => {
      const code = $('bp-region').value;
      const reg = getRegions()[code];
      if (reg && $('bp-slot')) {
        $('bp-slot').value = String(reg.default_slot);
        toast(`Updated default slot to ${reg.default_slot} (${reg.default_freq_mhz} MHz) for ${code}. Click Save Blueprint to persist.`, 'info');
      }
    });
  }
  $('btn-open-add-device').addEventListener('click', openAddDeviceModal);
  $('btn-add-device-cancel').addEventListener('click', () => $('modal-add-device').classList.remove('open'));
  $('add-dev-device').addEventListener('change', () => {
    const dev = getDevices()[$('add-dev-device').value];
    if (dev && dev.default_use_case) state.addDevUseCase = dev.default_use_case;
    syncAddDeviceModal();
  });
  $('btn-add-device-confirm').addEventListener('click', async () => {
    const devId = $('add-dev-device').value;
    const dev = getDevices()[devId];
    const payload = {
      device_id: devId,
      use_case: state.addDevUseCase || (dev && dev.default_use_case) || 'phone_client',
      hardware_class: (dev && dev.hardware_class) || 'gps_handheld',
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
  [
    'prov-device-id', 'prov-role', 'prov-tx-power', 'prov-gps-mode', 'prov-gps-attempt',
    'prov-cadence', 'prov-rebroadcast', 'prov-screen-on', 'prov-shutdown-secs',
    'prov-rx-boost', 'prov-sf-server', 'prov-power-saving', 'prov-fixed-pos', 'prov-led-off',
  ].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener('change', () => {
      if (id === 'prov-device-id') {
        const devId = el.value;
        const dev = getDevices()[devId];
        const ucKey = state.draftUseCase || (dev && dev.default_use_case) || 'phone_client';
        applyDefaultsToTuningForm(devId, ucKey);
        if ($('prov-device-meta') && dev) {
          $('prov-device-meta').textContent = `${dev.mcu.toUpperCase()} • ${dev.radio.toUpperCase()} • Display: ${dev.display} • Flasher target: ${dev.flasher_target}`;
        }
        renderUseCaseInfo(ucKey, devId, $('prov-role').value, $('prov-gps-mode').value === 'ENABLED');
      } else if (id === 'prov-role' || id === 'prov-gps-mode') {
        const devId = ($('prov-device-id') && $('prov-device-id').value) || 'generic_gps';
        const roleVal = $('prov-role') ? $('prov-role').value : 'CLIENT';
        const hasGps = $('prov-gps-mode') ? ($('prov-gps-mode').value === 'ENABLED') : false;
        const fixedPos = $('prov-fixed-pos') ? $('prov-fixed-pos').checked : false;
        renderUseCaseInfo(state.draftUseCase, devId, roleVal, hasGps);
        $('selected-profile-role').textContent = `${roleVal} • ${fixedPos ? 'FIXED POS' : (hasGps ? 'GPS ON' : 'NO GPS')}`;
      } else if (id === 'prov-fixed-pos') {
        syncFixedCoordsUi();
        const roleVal = $('prov-role') ? $('prov-role').value : 'CLIENT';
        const hasGps = $('prov-gps-mode') ? ($('prov-gps-mode').value === 'ENABLED') : false;
        $('selected-profile-role').textContent = `${roleVal} • ${el.checked ? 'FIXED POS' : (hasGps ? 'GPS ON' : 'NO GPS')}`;
      }
      updateTuningSummary();
    });
  });

  $('btn-save-device-tuning').addEventListener('click', async () => {
    const devId = $('prov-device-id').value;
    const dev = getDevices()[devId];
    const payload = {
      device_id: devId,
      use_case: state.draftUseCase || (dev && dev.default_use_case) || 'phone_client',
      hardware_class: (dev && dev.hardware_class) || 'gps_handheld',
      role: $('prov-role') ? $('prov-role').value : undefined,
      long_name: $('prov-long').value.trim() || null,
      short_name: $('prov-short').value.trim() || null,
      tx_power: Number($('prov-tx-power').value || 0),
      rx_boosted_gain: $('prov-rx-boost').checked,
      has_gps: $('prov-gps-mode').value === 'ENABLED',
      fixed_position: $('prov-fixed-pos') ? $('prov-fixed-pos').checked : false,
      gps_attempt_time: $('prov-gps-attempt') ? Number($('prov-gps-attempt').value || 0) : undefined,
      cadence: $('prov-cadence').value,
      rebroadcast_mode: $('prov-rebroadcast').value,
      store_forward_server: $('prov-sf-server').checked,
      is_power_saving: $('prov-power-saving') ? $('prov-power-saving').checked : false,
      on_battery_shutdown_after_secs: $('prov-shutdown-secs') ? Number($('prov-shutdown-secs').value || 0) : 0,
      screen_on_secs: $('prov-screen-on') ? Number($('prov-screen-on').value || 60) : 60,
      led_heartbeat_disabled: $('prov-led-off') ? $('prov-led-off').checked : false,
    };
    try {
      Object.assign(payload, readFixedCoords());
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

  if ($('btn-import-invite-setup')) {
    $('btn-import-invite-setup').addEventListener('click', () => {
      $('secrets-file-input').value = '';
      $('secrets-json-input').value = '';
      $('modal-import-secrets').classList.add('open');
    });
  }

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

  // Wi-Fi / TCP panel controls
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
      const devId = $('prov-device-id') ? $('prov-device-id').value : inferDeviceId(selProf);
      const dev = getDevices()[devId];
      const roleVal = $('prov-role') ? $('prov-role').value : (selProf && selProf.role) || 'CLIENT';
      const hasWifi = Boolean((dev && dev.has_wifi) || state.selectedProfile === 'lead_v4');
      const favIds = (roleVal === 'CLIENT_BASE' || state.selectedProfile === 'lead_v4')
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
        device_id: devId,
        use_case: state.draftUseCase || (dev && dev.default_use_case) || 'phone_client',
        hardware_class: (dev && dev.hardware_class) || 'gps_handheld',
        role: roleVal,
        rebroadcast_mode: $('prov-rebroadcast') ? $('prov-rebroadcast').value : undefined,
        tx_power: $('prov-tx-power') ? Number($('prov-tx-power').value || 0) : undefined,
        rx_boosted_gain: $('prov-rx-boost') ? $('prov-rx-boost').checked : undefined,
        has_gps: $('prov-gps-mode') ? ($('prov-gps-mode').value === 'ENABLED') : undefined,
        fixed_position: $('prov-fixed-pos') ? $('prov-fixed-pos').checked : undefined,
        gps_attempt_time: $('prov-gps-attempt') ? Number($('prov-gps-attempt').value || 0) : undefined,
        cadence: $('prov-cadence') ? $('prov-cadence').value : undefined,
        store_forward_server: $('prov-sf-server') ? $('prov-sf-server').checked : undefined,
        is_power_saving: $('prov-power-saving') ? $('prov-power-saving').checked : undefined,
        on_battery_shutdown_after_secs: $('prov-shutdown-secs') ? Number($('prov-shutdown-secs').value || 0) : undefined,
        screen_on_secs: $('prov-screen-on') ? Number($('prov-screen-on').value || 60) : undefined,
        led_heartbeat_disabled: $('prov-led-off') ? $('prov-led-off').checked : undefined,
      };
      if (hasWifi) {
        payload.v4_wifi_enabled = $('prov-v4-wifi-enabled').checked;
        payload.v4_wifi_ssid = $('prov-v4-wifi-ssid').value.trim();
        payload.v4_wifi_psk = $('prov-v4-wifi-psk').value;
      }
      Object.assign(payload, readFixedCoords());
      const res = await api('/api/provision', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (res.blueprint) {
        state.blueprint = res.blueprint;
        renderProfilePicker();
        renderProfileDetail();
      }
      renderAudit(res.audit);
      if (res.verified === false) {
        toast(`Sent ${state.selectedProfile} but NOT verified — reconnect and run Verify.`, 'warn');
      } else {
        toast(`Provisioned ${state.selectedProfile} (${res.audit.passed}/${res.audit.total} checks PASS)`, res.audit.failed ? 'warn' : 'ok');
      }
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
      if (audit.verified === false) {
        toast('Audit NOT verified — reconnect and run Verify again.', 'warn');
      } else {
        toast(`Audit complete: ${audit.passed}/${audit.total} PASS`, audit.failed ? 'warn' : 'ok');
      }
      if (audit.binding === 'mismatch') {
        toast('This radio and profile are not bound to each other. Bindings were not changed.', 'warn');
      }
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
      const label = mode === 'offgrid_secure' ? 'Off-Grid Secure' : 'Public + Convoy';
      const buttons = document.querySelectorAll('[data-mode-switch]');
      let nodeIds = null;
      let retry = true;
      while (retry) {
        retry = false;
        buttons.forEach((b) => { b.disabled = true; });
        try {
          const res = await api('/api/mode-switch', {
            method: 'POST',
            body: JSON.stringify(nodeIds ? { target, mode, node_ids: nodeIds } : { target, mode }),
          });
          const resEl = $('mode-switch-result');
          resEl.textContent = JSON.stringify(res.results, null, 2);
          resEl.style.display = 'block';
          const total = res.results.length;
          const confirmed = res.results.filter((r) => r.ok).length;
          const warned = res.aead_applied === false || res.results.some((r) => r.verified === false);
          if (res.ok && !warned) {
            toast(`Switched ${target} → ${label} (${confirmed}/${total} confirmed)`, 'ok');
          } else if (res.ok) {
            toast(`Switched ${target} → ${label} with warnings (AEAD not applied or write unverified) — see results`, 'warn');
          } else {
            toast(`${label}: only ${confirmed}/${total} confirmed — fleet mode not changed`, res.partial ? 'warn' : 'err');
          }
          await refreshAllData();
          if (!res.ok && target === 'ota_fleet'
              && confirm(`${confirmed}/${total} node(s) confirmed. Retry the ${res.failed_node_ids.length} pending node(s)?`)) {
            nodeIds = res.failed_node_ids;
            retry = true;
          }
        } catch (e) {
          toast(e.message, 'err');
          await refreshAllData();
        } finally {
          buttons.forEach((b) => { b.disabled = false; });
        }
      }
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
      const kept = res.previous_blueprint_file ? ` Previous blueprint kept as ${res.previous_blueprint_file}.` : '';
      toast(`Imported blueprint + ${res.backups_imported} YAML backup(s).${kept}`, 'ok');
      if (parsed.bundle_type === 'guest_invite' && parsed.blueprint && parsed.blueprint.admin_public_key) {
        toast("This invite has a remote-admin key: provisioning with 'Write Admin Key' ticked lets its owner change your radio remotely.", 'warn');
      }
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
      toast(res.message, res.verified === false ? 'warn' : 'ok');
      (res.notes || []).forEach((n) => toast(n, 'warn'));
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
      const skipped = res.skipped ? `, skipped ${res.skipped} unreadable row(s)` : '';
      toast(`Imported ${res.imported} range points${skipped} (${res.saved_file})`, res.skipped ? 'warn' : 'ok');
      await refreshLiveData();
    } catch (e) { toast(e.message, 'err'); }
  });
  $('btn-rt-on').addEventListener('click', async () => {
    try {
      await api('/api/tools/range-test', { method: 'POST', body: JSON.stringify({ enabled: true, save: true, sender_interval: 0 }) });
      toast('RangeTest RX + Flash Save enabled (ESP32).', 'ok');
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
  const tooLarge = 'Track file is too large (20 MB limit).';
  if (file.size > 20 * 1024 * 1024) {
    toast(tooLarge, 'err');
    return;
  }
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
  } catch (e) { toast(e.status === 413 ? tooLarge : e.message, 'err'); }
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
