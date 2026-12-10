/* ForgeMap 3D globe. It replaces the 2D map in place and reuses its pins, filters and detail drawer.
   MapLibre loads only when the globe is first opened. */
window.attachForgeGlobe = function (map, options) {
  options = options || {};
  const trigger = document.getElementById('open-globe');
  if (!trigger) return;
  trigger.removeAttribute('aria-haspopup');
  trigger.setAttribute('aria-pressed', 'false');
  const label = trigger.querySelector('.md-ctrl__label');
  const wrap = document.createElement('div');
  wrap.className = 'forge-globe-wrap';
  wrap.innerHTML = '<div class="fg-surface"></div><div class="fg-status" role="status" aria-live="polite"></div><div class="fg-pick" hidden></div>';
  map.getContainer().append(wrap);
  const surface = wrap.children[0];
  const status = wrap.children[1];
  const pick = wrap.children[2];
  ['wheel', 'mousedown', 'pointerdown', 'touchstart', 'dblclick', 'click', 'keydown', 'contextmenu'].forEach(function (name) {
    wrap.addEventListener(name, function (e) { e.stopPropagation(); }, {passive: true});
  });
  const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const version = 'https://cdn.jsdelivr.net/npm/maplibre-gl@5.6.1/dist/';
  let globe = null, library = null, ready = false, opened = false, frame = 0, popup = null;
  let records = [];

  function loadLibrary() {
    if (window.maplibregl) return Promise.resolve();
    if (!library) {
      const css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = version + 'maplibre-gl.css';
      document.head.append(css);
      library = new Promise(function (resolve, reject) {
        const script = document.createElement('script');
        script.src = version + 'maplibre-gl.js';
        script.onload = resolve;
        script.onerror = function () { library = null; script.remove(); css.remove(); reject(new Error('load')); };
        document.head.append(script);
      });
    }
    return library;
  }

  function setButton(on) {
    trigger.setAttribute('aria-pressed', on ? 'true' : 'false');
    const text = on ? 'Back to 2D map' : 'Open 3D globe';
    trigger.setAttribute('aria-label', text);
    trigger.title = text;
    if (label) label.textContent = on ? ' Map' : ' Globe';
  }

  function drawerShift() { return window.innerWidth > 900 ? -210 : 0; }

  function target() {
    const c = map.getCenter();
    return {center: [c.lng, c.lat], zoom: Math.min(Math.max(map.getZoom() - 1, 1.6), 12)};
  }

  function fly(first) {
    const t = target();
    if (first) globe.jumpTo({center: t.center, zoom: 1.1});
    globe.flyTo({center: t.center, zoom: t.zoom, duration: reduce ? 0 : 2400, essential: true});
  }

  function update() {
    if (!globe || !ready || !opened) return;
    const pins = [], stationPins = [], shapes = [], heat = [];
    records = [];
    function pin(coords, title, color, activate, kind) {
      const isStation = kind === 'station';
      const label = isStation ? 'Police station · ' + (title || 'Unnamed mapped facility') : (title || 'Map location');
      const id = records.push({title: label, coords: coords, activate: activate}) - 1;
      const feature = {type: 'Feature', geometry: {type: 'Point', coordinates: coords},
        properties: {id: id, color: color || '#e1a953', title: label, kind: isStation ? 'station' : 'event'}};
      (isStation ? stationPins : pins).push(feature);
    }
    const markers = new Set();
    map.eachLayer(function (layer) {
      if (L.MarkerClusterGroup && layer instanceof L.MarkerClusterGroup) {
        layer.eachLayer(function (m) { markers.add(m); });
      } else if (layer instanceof L.Marker && !(L.MarkerCluster && layer instanceof L.MarkerCluster)) {
        markers.add(layer);
      } else if (L.HeatLayer && layer instanceof L.HeatLayer) {
        for (const item of layer._latlngs) {
          const p = L.latLng(item);
          heat.push({type: 'Feature', geometry: {type: 'Point', coordinates: [p.lng, p.lat]},
            properties: {weight: p.alt == null ? 1 : p.alt}});
        }
      } else if (layer instanceof L.Circle) {
        const center = layer.getLatLng();
        const rad = Math.PI / 180;
        const lat = center.lat * rad;
        const distance = layer.getRadius() / 6371000;
        const ring = [];
        for (let i = 0; i <= 72; i++) {
          const bearing = (i % 72) * 5 * rad;
          const y = Math.asin(Math.sin(lat) * Math.cos(distance) +
            Math.cos(lat) * Math.sin(distance) * Math.cos(bearing));
          const x = Math.atan2(Math.sin(bearing) * Math.sin(distance) * Math.cos(lat),
            Math.cos(distance) - Math.sin(lat) * Math.sin(y));
          ring.push([center.lng + x / rad, y / rad]);
        }
        shapes.push({type: 'Feature', geometry: {type: 'LineString', coordinates: ring},
          properties: {color: layer.options.color || '#73ced8'}});
      } else if (layer instanceof L.CircleMarker) {
        const p = layer.getLatLng();
        pin([p.lng, p.lat], layer.options.title, layer.options.color, null);
      } else if (layer instanceof L.Polyline) {
        const f = layer.toGeoJSON();
        f.properties = {color: layer.options.color || '#73ced8'};
        shapes.push(f);
      }
    });
    markers.forEach(function (marker) {
      if (options.skip && options.skip(marker)) return;
      const point = marker.getLatLng();
      const isStation = marker._forgeType === 'police_station';
      pin([point.lng, point.lat], marker.options.title,
        options.color ? options.color(marker) : null,
        options.activate ? function () { options.activate(marker, trigger); } : null,
        isStation ? 'station' : 'event');
    });
    if (options.extra) options.extra(pin);
    globe.getSource('density').setData({type: 'FeatureCollection', features: heat});
    globe.getSource('shapes').setData({type: 'FeatureCollection', features: shapes});
    globe.getSource('records').setData({type: 'FeatureCollection', features: pins});
    globe.getSource('stations').setData({type: 'FeatureCollection', features: stationPins});
    status.textContent = pins.length + ' events · ' + stationPins.length + ' stations';
    pick.hidden = true;
  }

  function schedule() {
    if (ready && opened && !frame) frame = requestAnimationFrame(function () { frame = 0; update(); });
  }

  function choose(id) {
    const rec = records[id];
    if (!rec) return;
    pick.hidden = true;
    if (rec.activate) rec.activate();
    globe.flyTo({center: rec.coords, zoom: Math.max(globe.getZoom(), 6.5),
      offset: [drawerShift(), 0], duration: reduce ? 0 : 1400, essential: true});
  }

  function onClick(e) {
    const hit = globe.queryRenderedFeatures(e.point, {layers: ['clusters', 'pins', 'station-clusters', 'station-pins']});
    if (!hit.length) { pick.hidden = true; return; }
    const cl = hit.find(function (h) { return h.properties.cluster; });
    if (cl) {
      const source = cl.layer.id === 'station-clusters' ? 'stations' : 'records';
      globe.getSource(source).getClusterExpansionZoom(cl.properties.cluster_id).then(function (z) {
        globe.easeTo({center: cl.geometry.coordinates, zoom: z + 0.4, duration: reduce ? 0 : 700});
      });
      return;
    }
    const ids = [];
    hit.forEach(function (h) { if (records[h.properties.id] && ids.indexOf(h.properties.id) < 0) ids.push(h.properties.id); });
    if (ids.length === 1) { choose(ids[0]); return; }
    pick.replaceChildren();
    ids.forEach(function (id) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = records[id].title;
      button.onclick = function () { choose(id); };
      pick.append(button);
    });
    pick.hidden = !ids.length;
    const first = pick.querySelector('button');
    if (first) first.focus();
  }

  function build() {
    const empty = {type: 'FeatureCollection', features: []};
    try {
      globe = new maplibregl.Map({
        container: surface, center: [24, -29], zoom: 1.1, maxZoom: 17,
        attributionControl: {compact: true, customAttribution: 'Police station data &copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a> · <a href="https://opendatacommons.org/licenses/odbl/1-0/" target="_blank" rel="license noopener">ODbL</a>'},
        style: {
          version: 8,
          projection: {type: 'globe'},
          glyphs: 'https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf',
          sources: {
            imagery: {type: 'raster', tileSize: 256, maxzoom: 18,
              tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'],
              attribution: 'Imagery &copy; Esri, Maxar, Earthstar Geographics'},
            labels: {type: 'raster', tileSize: 256, maxzoom: 13,
              tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}'],
              attribution: 'Labels &copy; Esri'},
            density: {type: 'geojson', data: empty},
            shapes: {type: 'geojson', data: empty},
            records: {type: 'geojson', data: empty, cluster: true, clusterRadius: 42, clusterMaxZoom: 11},
            stations: {type: 'geojson', data: empty, cluster: true, clusterRadius: 56, clusterMaxZoom: 11}
          },
          layers: [
            {id: 'imagery', type: 'raster', source: 'imagery',
              paint: {'raster-brightness-max': 0.8, 'raster-saturation': -0.25, 'raster-contrast': 0.1}},
            {id: 'labels', type: 'raster', source: 'labels', minzoom: 3, paint: {'raster-opacity': 0.9}},
            {id: 'heat', type: 'heatmap', source: 'density',
              paint: {'heatmap-weight': ['get', 'weight'], 'heatmap-opacity': 0.6,
                'heatmap-color': ['interpolate', ['linear'], ['heatmap-density'],
                  0, 'rgba(200,148,58,0)', 0.3, 'rgba(200,148,58,0.35)', 0.6, 'rgba(230,120,50,0.6)', 1, 'rgba(192,57,43,0.85)']}},
            {id: 'lines', type: 'line', source: 'shapes',
              paint: {'line-color': ['get', 'color'], 'line-width': 2}},
            // Stations are reference context, drawn under the events and kept
            // quiet (muted slate-teal, small, no glow, translucent) so the orange
            // and red event pins stay the first thing the eye finds.
            {id: 'station-clusters', type: 'circle', source: 'stations', filter: ['has', 'point_count'],
              paint: {'circle-color': '#1d4a50', 'circle-opacity': 0.72, 'circle-stroke-width': 1,
                'circle-stroke-color': '#6f9fa2', 'circle-stroke-opacity': 0.6,
                'circle-radius': ['step', ['get', 'point_count'], 8, 5, 10, 15, 13, 60, 15]}},
            {id: 'station-cluster-count', type: 'symbol', source: 'stations', filter: ['has', 'point_count'],
              layout: {'text-field': ['get', 'point_count_abbreviated'], 'text-font': ['Open Sans Semibold'],
                'text-size': 9, 'text-allow-overlap': true},
              paint: {'text-color': '#b7d3d5', 'text-opacity': 0.85}},
            {id: 'station-pins', type: 'circle', source: 'stations', filter: ['!', ['has', 'point_count']],
              paint: {'circle-color': '#1d4a50', 'circle-opacity': 0.8, 'circle-stroke-color': '#8fb9bb',
                'circle-stroke-width': 0.75, 'circle-stroke-opacity': 0.7,
                'circle-radius': ['interpolate', ['linear'], ['zoom'], 0, 2.5, 6, 3.5, 12, 6]}},
            {id: 'station-symbol', type: 'symbol', source: 'stations', filter: ['!', ['has', 'point_count']], minzoom: 9,
              layout: {'text-field': '★', 'text-font': ['Open Sans Semibold'], 'text-size': 8,
                'text-allow-overlap': true, 'text-ignore-placement': true},
              paint: {'text-color': '#cfe5e6', 'text-opacity': 0.8}},
            {id: 'cluster-glow', type: 'circle', source: 'records', filter: ['has', 'point_count'],
              paint: {'circle-color': '#c8943a', 'circle-opacity': 0.25, 'circle-blur': 0.7,
                'circle-radius': ['step', ['get', 'point_count'], 26, 5, 32, 15, 40]}},
            {id: 'clusters', type: 'circle', source: 'records', filter: ['has', 'point_count'],
              paint: {'circle-color': '#c8943a', 'circle-stroke-width': 2, 'circle-stroke-color': '#fff0d2',
                'circle-radius': ['step', ['get', 'point_count'], 13, 5, 17, 15, 22]}},
            {id: 'cluster-count', type: 'symbol', source: 'records', filter: ['has', 'point_count'],
              layout: {'text-field': ['get', 'point_count_abbreviated'], 'text-font': ['Open Sans Semibold'],
                'text-size': 12, 'text-allow-overlap': true},
              paint: {'text-color': '#0b1117'}},
            {id: 'pin-glow', type: 'circle', source: 'records', filter: ['!', ['has', 'point_count']],
              paint: {'circle-color': ['get', 'color'], 'circle-opacity': 0.3, 'circle-blur': 0.8,
                'circle-radius': ['interpolate', ['linear'], ['zoom'], 0, 9, 6, 14, 12, 20]}},
            {id: 'pins', type: 'circle', source: 'records', filter: ['!', ['has', 'point_count']],
              paint: {'circle-color': ['get', 'color'], 'circle-stroke-color': '#f4f8fa', 'circle-stroke-width': 1.5,
                'circle-radius': ['interpolate', ['linear'], ['zoom'], 0, 4, 6, 6, 12, 9]}}
          ]
        }
      });
    } catch (e) {
      globe = null;
      status.textContent = 'Globe unavailable. Check WebGL support.';
      return;
    }
    globe.addControl(new maplibregl.NavigationControl({visualizePitch: true}), 'bottom-left');
    globe.on('style.load', function () {
      try { globe.setProjection({type: 'globe'}); } catch (e) {}
      try {
        globe.setSky({'sky-color': '#1b3a52', 'horizon-color': '#4a86b0', 'sky-horizon-blend': 0.5,
          'atmosphere-blend': ['interpolate', ['linear'], ['zoom'], 0, 1, 5, 1, 7, 0]});
      } catch (e) {}
      ready = true;
      collapseCredits();
      update();
      fly(true);
    });
    popup = new maplibregl.Popup({closeButton: false, closeOnClick: false, offset: 14, className: 'fg-popup'});
    globe.on('click', onClick);
    ['pins', 'clusters', 'station-pins', 'station-clusters'].forEach(function (layer) {
      globe.on('mouseenter', layer, function () { globe.getCanvas().style.cursor = 'pointer'; });
      globe.on('mouseleave', layer, function () { globe.getCanvas().style.cursor = ''; });
    });
    ['pins', 'station-pins'].forEach(function (layer) {
      globe.on('mousemove', layer, function (e) {
        const f = e.features && e.features[0];
        if (!f) return;
        const node = document.createElement('div');
        node.textContent = f.properties.title;
        popup.setLngLat(f.geometry.coordinates).setDOMContent(node).addTo(globe);
      });
      globe.on('mouseleave', layer, function () { popup.remove(); });
    });
  }

  // On a phone the expanded credits run across the bottom of the globe, over
  // the status line and the zoom buttons. Start them folded into the (i)
  // button there; a tap still opens them.
  function collapseCredits() {
    if (!window.matchMedia || !window.matchMedia('(max-width: 640px)').matches) return;
    const attrib = wrap.querySelector('.maplibregl-ctrl-attrib');
    if (attrib) attrib.classList.remove('maplibregl-compact-show');
  }

  async function open() {
    opened = true;
    wrap.style.display = 'block';
    setButton(true);
    if (options.watch) options.watch(schedule, true);
    status.textContent = globe ? '' : 'Loading globe...';
    try {
      await loadLibrary();
      if (!opened) return;
      if (!globe) build();
      else { globe.resize(); update(); fly(false); }
    } catch (e) {
      status.textContent = 'Globe unavailable. Check your connection and WebGL support.';
    }
  }

  function close() {
    opened = false;
    if (frame) { cancelAnimationFrame(frame); frame = 0; }
    if (options.watch) options.watch(schedule, false);
    if (popup) popup.remove();
    pick.hidden = true;
    if (globe && ready) {
      const c = globe.getCenter();
      map.setView([c.lat, c.lng], Math.min(Math.max(Math.round(globe.getZoom() + 1), 3), 18), {animate: false});
    }
    wrap.style.display = 'none';
    setButton(false);
    map.invalidateSize({pan: false});
  }

  function resetGlobe() {
    if (!globe || !ready) return;
    const box = map.getContainer().getBoundingClientRect();
    const side = document.querySelector('.md-sidebar');
    const ctrl = document.querySelector('.md-controls');
    const phone = window.matchMedia('(max-width: 768px)').matches;
    const left = Math.min(phone || !side ? 28 : side.getBoundingClientRect().right - box.left + 24, box.width * 0.35);
    const right = Math.min(ctrl ? box.right - ctrl.getBoundingClientRect().left + 24 : 28, box.width * 0.3);
    const bounds = new maplibregl.LngLatBounds();
    records.forEach(function (r) { bounds.extend(r.coords); });
    if (bounds.isEmpty()) { bounds.extend([16, -35]); bounds.extend([33, -22]); }
    globe.fitBounds(bounds, {
      padding: {top: Math.min(60, box.height * 0.2), bottom: Math.min(64, box.height * 0.2), left: left, right: right},
      maxZoom: 8, pitch: 0, bearing: 0, duration: reduce ? 0 : 1200, essential: true
    });
  }

  document.addEventListener('click', function (e) {
    if (!opened || !e.target.closest) return;
    const btn = e.target.closest('#ctrl-reset, #ctrl-zoomin, #ctrl-zoomout');
    if (!btn) return;
    e.stopPropagation();
    if (!globe || !ready) return;
    if (btn.id === 'ctrl-reset') resetGlobe();
    else if (btn.id === 'ctrl-zoomin') globe.zoomIn();
    else globe.zoomOut();
  }, true);
  trigger.addEventListener('click', function () { if (opened) close(); else open(); });
};
