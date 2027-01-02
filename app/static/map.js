/* Offline-capable Leaflet Convoy Map module for Sahara Mesh Ops */

const NODE_COLORS = {
  CLIENT_BASE: '#d9913b',
  ROUTER_LATE: '#b45309',
  TAK: '#3b82f6',
  TAK_TRACKER: '#d4a135',
  CLIENT_MUTE: '#46a36b',
  CLIENT: '#4e90c2',
};

const SAHARA_LANDMARKS = [
  { name: 'Merzouga / Erg Chebbi', lat: 31.0994, lon: -4.0127 },
  { name: 'Taouz', lat: 30.9225, lon: -3.9908 },
  { name: 'Ouzina Dunes', lat: 30.7830, lon: -4.1150 },
  { name: 'Ramlia Crossing', lat: 30.6540, lon: -4.3820 },
  { name: 'Tafraoute Sidi Ali', lat: 30.6630, lon: -4.7620 },
  { name: 'Zagora', lat: 30.3324, lon: -5.8384 },
  { name: "M'Hamid El Ghizlane", lat: 29.8260, lon: -5.7240 },
  { name: 'Erg Chigaga', lat: 29.8450, lon: -6.1650 },
  { name: 'Erfoud', lat: 31.4314, lon: -4.2328 },
  { name: 'Ouarzazate', lat: 30.9335, lon: -6.9370 },
  { name: 'Foum Zguid', lat: 30.0810, lon: -6.8720 },
  { name: 'Tata', lat: 29.7420, lon: -7.9720 },
  { name: 'Tindouf', lat: 27.6711, lon: -8.1474 },
  { name: 'Dakhla', lat: 23.6848, lon: -15.9570 },
  { name: 'Douz (Tunisia)', lat: 33.4663, lon: 9.0203 },
  { name: 'Djanet (Algeria)', lat: 24.5535, lon: 9.4844 },
];

export function snrColor(snr) {
  if (snr === null || snr === undefined) return '#4e90c2';
  if (snr > 5) return '#46a36b';
  if (snr >= -5) return '#d4a135';
  return '#d2574c';
}

export class ConvoyMap {
  constructor(containerId, opts = {}) {
    this.containerId = containerId;
    this.onCursorMove = opts.onCursorMove || null;
    this.map = null;
    this.baseLayer = null;
    this.offlineGridLayer = null;
    this.markersLayer = null;
    this.markersByNodeId = new Map();
    this.tracksLayer = null;
    this.linksLayer = null;
    this.rangeLayer = null;
    this.overlayLayer = null;
    this.tileSources = [];
    this.hasFittedOnce = false;
    this.plottedCount = 0;
  }

  init() {
    if (this.map) return;
    this.map = L.map(this.containerId, {
      center: [30.65, -4.55],
      zoom: 9,
      zoomControl: true,
      attributionControl: true,
    });

    this.offlineGridLayer = this._buildOfflineSaharaLayer();
    this.offlineGridLayer.addTo(this.map);

    this.tracksLayer = L.layerGroup().addTo(this.map);
    this.linksLayer = L.layerGroup().addTo(this.map);
    this.rangeLayer = L.layerGroup().addTo(this.map);
    this.overlayLayer = L.layerGroup().addTo(this.map);
    this.markersLayer = L.layerGroup().addTo(this.map);

    L.control.scale({ imperial: false, position: 'bottomright' }).addTo(this.map);

    if (typeof this.onCursorMove === 'function') {
      this.map.on('mousemove', (e) => {
        this.onCursorMove(e.latlng.lat, e.latlng.lng, this.plottedCount);
      });
      this.map.on('mouseout', () => {
        this.onCursorMove(null, null, this.plottedCount);
      });
    }
  }

  invalidate() {
    if (this.map) {
      setTimeout(() => this.map.invalidateSize(), 60);
    }
  }

  _buildOfflineSaharaLayer() {
    const grp = L.layerGroup();

    // Subtle 0.5-degree lat/lon graticule covering North-West Sahara
    for (let lat = 20; lat <= 36; lat += 0.5) {
      const isMajor = Math.abs(lat % 1) < 0.01;
      L.polyline([[lat, -17], [lat, 12]], {
        color: isMajor ? '#8a7d65' : '#6c6252',
        weight: isMajor ? 1 : 0.5,
        opacity: isMajor ? 0.42 : 0.22,
        dashArray: isMajor ? null : '3 5',
        interactive: false,
      }).addTo(grp);
    }
    for (let lon = -17; lon <= 12; lon += 0.5) {
      const isMajor = Math.abs(lon % 1) < 0.01;
      L.polyline([[20, lon], [36, lon]], {
        color: isMajor ? '#8a7d65' : '#6c6252',
        weight: isMajor ? 1 : 0.5,
        opacity: isMajor ? 0.42 : 0.22,
        dashArray: isMajor ? null : '3 5',
        interactive: false,
      }).addTo(grp);
    }

    // Subtle Erg Chebbi -> Erg Chigaga desert piste reference line
    const piste = [
      [31.0994, -4.0127],
      [30.9225, -3.9908],
      [30.7830, -4.1150],
      [30.6540, -4.3820],
      [30.6630, -4.7620],
      [30.3324, -5.8384],
      [29.8260, -5.7240],
      [29.8450, -6.1650],
    ];
    L.polyline(piste, {
      color: '#a38960',
      weight: 2,
      opacity: 0.45,
      dashArray: '6 6',
      interactive: false,
    }).addTo(grp);

    // Offline Sahara landmark references (themed for both Night & Daylight)
    for (const lm of SAHARA_LANDMARKS) {
      L.circleMarker([lm.lat, lm.lon], {
        radius: 3.5,
        color: '#8a7d65',
        fillColor: '#c2a878',
        fillOpacity: 0.78,
        weight: 1,
        interactive: false,
      }).addTo(grp);
      L.marker([lm.lat, lm.lon], {
        interactive: false,
        icon: L.divIcon({
          className: '',
          html: `<span class="map-landmark-lbl">${escapeHtml(lm.name)}</span>`,
        }),
      }).addTo(grp);
    }
    return grp;
  }

  registerTileSources(sources, selectEl) {
    this.tileSources = sources || [];
    if (!selectEl) return null;
    Array.from(selectEl.querySelectorAll('option[data-local="1"]')).forEach((o) => o.remove());
    const first = selectEl.querySelector('option');
    let preferred = null;
    for (const src of this.tileSources) {
      const opt = document.createElement('option');
      opt.value = `local:${src.id}`;
      const label = src.id === 'morocco_opentopo'
        ? `Offline: OpenTopoMap (z${src.minzoom}-${src.maxzoom})`
        : `Offline: ${src.name} (${src.type.toUpperCase()})`;
      opt.textContent = label;
      opt.dataset.local = '1';
      selectEl.insertBefore(opt, first ? first.nextSibling : null);
      if (src.id === 'morocco_opentopo') preferred = opt.value;
    }
    return preferred;
  }

  setBaseLayer(choice) {
    if (!this.map) return;
    if (this.baseLayer) {
      this.map.removeLayer(this.baseLayer);
      this.baseLayer = null;
    }
    const emptyPng = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=';

    if (choice === 'offline_graticule') {
      if (!this.map.hasLayer(this.offlineGridLayer)) this.offlineGridLayer.addTo(this.map);
      return;
    }
    if (choice.startsWith('local:')) {
      const id = choice.slice(6);
      const src = this.tileSources.find((s) => s.id === id);
      // Keep Sahara graticule underneath transparent gaps outside the corridor
      if (!this.map.hasLayer(this.offlineGridLayer)) this.offlineGridLayer.addTo(this.map);
      this.baseLayer = L.tileLayer(`/api/tiles/${encodeURIComponent(id)}/{z}/{x}/{y}`, {
        minZoom: src ? Math.max(0, src.minzoom - 1) : 0,
        maxNativeZoom: src ? src.maxzoom : 10,
        maxZoom: 16,
        errorTileUrl: emptyPng,
        attribution: '© OpenStreetMap, SRTM | © OpenTopoMap (CC-BY-SA)',
      }).addTo(this.map);
      return;
    }
    if (choice === 'opentopo_live') {
      if (!this.map.hasLayer(this.offlineGridLayer)) this.offlineGridLayer.addTo(this.map);
      this.baseLayer = L.tileLayer('/api/tiles/opentopo-live/{z}/{x}/{y}', {
        minZoom: 4,
        maxZoom: 16,
        errorTileUrl: emptyPng,
        attribution: '© OpenStreetMap, SRTM | © OpenTopoMap (Auto-Cached)',
      }).addTo(this.map);
      return;
    }
    if (choice === 'online_osm') {
      this.baseLayer = L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 18,
        attribution: '© OpenStreetMap',
      }).addTo(this.map);
    } else if (choice === 'online_sat') {
      this.baseLayer = L.tileLayer(
        'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
        { maxZoom: 18, attribution: 'Esri Satellite' }
      ).addTo(this.map);
    }
    if (this.map.hasLayer(this.offlineGridLayer)) this.map.removeLayer(this.offlineGridLayer);
  }

  _buildNodeIcon(n) {
    const color = NODE_COLORS[n.role] || '#4e90c2';
    const lbl = escapeHtml(n.long_name || n.short_name || n.node_id);
    const short = escapeHtml((n.short_name || 'N').slice(0, 4));
    return L.divIcon({
      className: '',
      html: `
        <div class="convoy-marker">
          <div class="marker-dot" style="background:${color};" title="${lbl}">${short.slice(0, 2)}</div>
          <div class="marker-lbl">${lbl}</div>
        </div>
      `,
      iconSize: [0, 0],
      popupAnchor: [0, -14],
    });
  }

  _buildNodePopup(n) {
    const lbl = escapeHtml(n.long_name || n.short_name || n.node_id);
    const bat = n.battery_level !== null && n.battery_level !== undefined ? `${Math.round(n.battery_level)}%` : '—';
    const volt = n.voltage !== null && n.voltage !== undefined ? `${Number(n.voltage).toFixed(2)}V` : '—';
    const air = n.air_util_tx !== null && n.air_util_tx !== undefined ? `${Number(n.air_util_tx).toFixed(1)}%` : '—';
    const snr = n.snr !== null && n.snr !== undefined ? `${Number(n.snr).toFixed(1)} dB` : 'Local';
    const spd = n.speed !== null && n.speed !== undefined ? `${Number(n.speed).toFixed(0)} km/h` : '—';
    const sats = n.sats !== null && n.sats !== undefined ? n.sats : '—';
    const alt = n.alt !== null && n.alt !== undefined ? `${Math.round(n.alt)} m` : '—';
    return `
      <div style="font-family:monospace;font-size:11.5px;min-width:195px;line-height:1.5;">
        <strong>${lbl}</strong> (${escapeHtml(n.node_id)})<br/>
        HW: ${escapeHtml(n.hw_model || '—')} • ${escapeHtml(n.role || 'CLIENT')}<br/>
        Bat: ${bat} (${volt}) • AirTX: ${air}<br/>
        SNR: ${snr} • RSSI: ${n.rssi ?? '—'} dBm<br/>
        Pos: ${Number(n.lat).toFixed(5)}, ${Number(n.lon).toFixed(5)}<br/>
        Alt: ${alt} • Spd: ${spd} • Sats: ${sats}
      </div>
    `;
  }

  renderData({ nodes, positions, neighbors, rangePoints, showTracks, showLinks, showRange, autoFollow }) {
    if (!this.map) return;
    const nodeMap = new Map();
    const bounds = [];
    const seenIds = new Set();

    // 1. Breadcrumb trails colored by SNR
    this.tracksLayer.clearLayers();
    if (showTracks && positions && positions.length) {
      const grouped = new Map();
      for (const p of positions) {
        if (!grouped.has(p.node_id)) grouped.set(p.node_id, []);
        grouped.get(p.node_id).push(p);
      }
      for (const [, pts] of grouped.entries()) {
        for (let i = 1; i < pts.length; i++) {
          const a = pts[i - 1];
          const b = pts[i];
          L.polyline([[a.lat, a.lon], [b.lat, b.lon]], {
            color: snrColor(b.snr),
            weight: 3,
            opacity: 0.8,
          }).addTo(this.tracksLayer);
        }
      }
    }

    // 2. Convoy markers — updated in place so open popups never slam shut on refresh
    for (const n of nodes || []) {
      nodeMap.set(n.node_id, n);
      if (n.lat === null || n.lat === undefined || n.lon === null || n.lon === undefined) continue;
      if (Math.abs(n.lat) < 1e-6 && Math.abs(n.lon) < 1e-6) continue;
      seenIds.add(n.node_id);
      bounds.push([n.lat, n.lon]);

      const icon = this._buildNodeIcon(n);
      const popupHtml = this._buildNodePopup(n);
      const existing = this.markersByNodeId.get(n.node_id);
      if (existing) {
        existing.setLatLng([n.lat, n.lon]);
        existing.setIcon(icon);
        const pop = existing.getPopup();
        if (pop) pop.setContent(popupHtml);
        else existing.bindPopup(popupHtml);
      } else {
        const marker = L.marker([n.lat, n.lon], { icon }).bindPopup(popupHtml).addTo(this.markersLayer);
        this.markersByNodeId.set(n.node_id, marker);
      }
    }
    for (const [id, marker] of Array.from(this.markersByNodeId.entries())) {
      if (!seenIds.has(id)) {
        this.markersLayer.removeLayer(marker);
        this.markersByNodeId.delete(id);
      }
    }
    this.plottedCount = seenIds.size;

    // 3. Neighbor SNR link lines
    this.linksLayer.clearLayers();
    if (showLinks && neighbors && neighbors.length) {
      const drawn = new Set();
      for (const nb of neighbors) {
        const pairKey = [nb.node_id, nb.neighbor_id].sort().join('|');
        if (drawn.has(pairKey)) continue;
        const a = nodeMap.get(nb.node_id);
        const b = nodeMap.get(nb.neighbor_id);
        if (!a || !b || a.lat == null || b.lat == null) continue;
        drawn.add(pairKey);
        const c = snrColor(nb.snr);
        L.polyline([[a.lat, a.lon], [b.lat, b.lon]], {
          color: c,
          weight: 1.5,
          dashArray: '5 5',
          opacity: 0.72,
        }).bindTooltip(`${nb.snr} dB`, { sticky: true }).addTo(this.linksLayer);
      }
    }

    // 4. RangeTest / V4 CSV signal dots
    this.rangeLayer.clearLayers();
    if (showRange && rangePoints && rangePoints.length) {
      for (const rp of rangePoints) {
        if (rp.rx_lat == null || rp.rx_lon == null) continue;
        const c = snrColor(rp.snr);
        L.circleMarker([rp.rx_lat, rp.rx_lon], {
          radius: 5,
          color: '#111418',
          weight: 1,
          fillColor: c,
          fillOpacity: 0.85,
        }).bindPopup(
          `<div style="font-family:monospace;font-size:11px;">` +
          `<strong>RangeTest Dot</strong><br/>` +
          `SNR: ${rp.snr ?? '—'} dB • RSSI: ${rp.rssi ?? '—'} dBm<br/>` +
          `Dist: ${rp.distance_m ? (rp.distance_m / 1000).toFixed(2) + ' km' : '—'}<br/>` +
          `Src: ${escapeHtml(rp.source || 'mesh')}<br/>` +
          `${escapeHtml(rp.payload || '')}</div>`
        ).addTo(this.rangeLayer);
      }
    }

    if (bounds.length > 0 && (!this.hasFittedOnce || autoFollow)) {
      this.hasFittedOnce = true;
      this.fitBounds(bounds);
    }
  }

  focusNode(nodeId) {
    if (!this.map) return false;
    const marker = this.markersByNodeId.get(nodeId);
    if (!marker) return false;
    const latlng = marker.getLatLng();
    this.map.setView(latlng, Math.max(this.map.getZoom(), 12), { animate: true });
    marker.openPopup();
    return true;
  }

  fitBounds(coords) {
    if (!this.map || !coords || !coords.length) return false;
    if (coords.length === 1) {
      this.map.setView(coords[0], 12);
    } else {
      this.map.fitBounds(L.latLngBounds(coords).pad(0.28), { maxZoom: 14 });
    }
    return true;
  }

  fitBbox(bbox) {
    if (!this.map || !bbox || bbox.length !== 4) return;
    const [south, west, north, east] = bbox;
    this.map.fitBounds([[south, west], [north, east]], { padding: [24, 24], maxZoom: 13 });
  }

  renderTrackOverlays(tracks) {
    if (!this.map) return;
    this.overlayLayer.clearLayers();
    for (const tr of tracks || []) {
      if (!tr.geojson || !tr.visible) continue;
      const color = tr.color || '#e09f3e';
      const weight = tr.tier === 'Primary' ? 3.2 : (tr.tier === 'Atlas' ? 1.8 : 2.5);
      L.geoJSON(tr.geojson, {
        style: { color, weight, opacity: tr.tier === 'Atlas' ? 0.65 : 0.88 },
        pointToLayer: (feat, latlng) => L.circleMarker(latlng, {
          radius: tr.tier === 'Atlas' ? 3.5 : 4.5,
          color: '#111418',
          fillColor: color,
          fillOpacity: 0.9,
          weight: 1,
        }),
        onEachFeature: (feat, layer) => {
          const n = (feat.properties && feat.properties.name) || tr.label || tr.filename;
          layer.bindPopup(
            `<div style="font-size:11.5px;"><strong>${escapeHtml(n)}</strong><br/>` +
            `<span style="font-family:monospace;opacity:0.8;">${escapeHtml(tr.short_label || tr.filename)}</span></div>`
          );
        },
      }).addTo(this.overlayLayer);
    }
  }
}

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
