/* Project the current Leaflet layers onto a globe. Load WebGL only on demand. */
window.attachForgeGlobe = function (map, options) {
  const trigger = document.getElementById('open-globe');
  const dialog = document.createElement('dialog');
  dialog.className = 'forge-globe';
  dialog.setAttribute('aria-labelledby', 'globe-title');
  dialog.innerHTML = '<header><strong id="globe-title">3D globe</strong><span role="status"></span><button type="button">Back to 2D</button></header><div class="globe-surface"></div><section class="globe-selection" hidden aria-label="Selected locations"></section>';
  document.body.append(dialog);
  const surface = dialog.querySelector('.globe-surface');
  const status = dialog.querySelector('[role=status]');
  const selection = dialog.querySelector('section');
  dialog.querySelector('button').onclick = () => dialog.close();
  let globe, library, ready, frame;
  let records = [];
  const version = 'https://cdn.jsdelivr.net/npm/maplibre-gl@5.6.1/dist/';

  function loadLibrary() {
    if (!library) {
      const css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = version + 'maplibre-gl.css';
      document.head.append(css);
      library = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = version + 'maplibre-gl.js';
        script.onload = resolve;
        script.onerror = () => { library = null; script.remove(); css.remove(); reject(); };
        document.head.append(script);
      });
    }
    return library;
  }

  function update() {
    if (!ready) return;
    const features = [];
    records = [];
    function pin(coords, title, color, activate) {
      const id = records.push({title, activate}) - 1;
      features.push({type: 'Feature', geometry: {type: 'Point', coordinates: coords},
        properties: {id, color: color || '#e1a953'}});
    }
    // Cluster groups retain their individual markers even outside the 2D viewport.
    const markers = new Set();
    const heat = [];
    map.eachLayer(layer => {
      if (layer instanceof L.MarkerClusterGroup) layer.eachLayer(marker => markers.add(marker));
      else if (layer instanceof L.Marker && !(layer instanceof L.MarkerCluster)) markers.add(layer);
      else if (L.HeatLayer && layer instanceof L.HeatLayer) {
        for (const item of layer._latlngs) {
          const p = L.latLng(item);
          heat.push({type: 'Feature', geometry: {type: 'Point', coordinates: [p.lng, p.lat]},
            properties: {weight: p.alt ?? 1}});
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
        features.push({type: 'Feature', geometry: {type: 'LineString', coordinates: ring},
          properties: {color: layer.options.color}});
      } else if (layer instanceof L.Polyline || layer instanceof L.CircleMarker) {
        const f = layer.toGeoJSON();
        f.properties = {color: layer.options.color || '#73ced8'};
        features.push(f);
      }
    });
    for (const marker of markers) {
      if (options.skip?.(marker)) continue;
      const point = marker.getLatLng();
      pin([point.lng, point.lat], marker.options.title || 'Map location', options.color?.(marker),
        () => options.activate(marker, trigger));
    }
    options.extra?.(pin);
    globe.getSource('density').setData({type: 'FeatureCollection', features: heat});
    globe.getSource('records').setData({type: 'FeatureCollection', features});
    status.textContent = records.length + (records.length === 1 ? ' pin' : ' pins');
    selection.hidden = true;
  }

  function schedule() {
    if (ready && !frame) frame = requestAnimationFrame(() => { frame = 0; update(); });
  }

  function select(event) {
    const hits = globe.queryRenderedFeatures(event.point, {layers: ['pins']});
    const ids = new Set(hits.map(hit => hit.properties.id).filter(id => records[id]));
    selection.replaceChildren();
    selection.hidden = !ids.size;
    for (const id of ids) {
      const record = records[id];
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = record.title;
      button.onclick = () => { dialog.close(); record.activate(); };
      selection.append(button);
    }
    selection.querySelector('button')?.focus();
  }

  trigger.onclick = async () => {
    dialog.showModal();
    status.textContent = 'Loading globe…';
    try {
      await loadLibrary();
      if (!dialog.open || globe) return;
      const center = map.getCenter();
      globe = new maplibregl.Map({
        container: surface, center: [center.lng, center.lat], zoom: 0.7, maxZoom: 18,
        style: {version: 8, projection: {type: 'globe'},
          sources: {
            tiles: {type: 'raster', tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
              tileSize: 256, maxzoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'},
            density: {type: 'geojson', data: {type: 'FeatureCollection', features: []}},
            records: {type: 'geojson', data: {type: 'FeatureCollection', features: []}}
          },
          layers: [
            {id: 'earth', type: 'raster', source: 'tiles'},
            {id: 'heat', type: 'heatmap', source: 'density',
              paint: {'heatmap-weight': ['get', 'weight'], 'heatmap-opacity': 0.65}},
            {id: 'lines', type: 'line', source: 'records', filter: ['!=', ['geometry-type'], 'Point'],
              paint: {'line-color': ['get', 'color'], 'line-width': 2}},
            {id: 'pins', type: 'circle', source: 'records', filter: ['==', ['geometry-type'], 'Point'],
              paint: {'circle-color': ['get', 'color'], 'circle-radius': 6,
                'circle-stroke-color': '#172630', 'circle-stroke-width': 1.5}}
          ]}
      });
      globe.addControl(new maplibregl.NavigationControl(), 'top-right');
      globe.once('style.load', () => {
        globe.setProjection({type: 'globe'});
        ready = true;
        update();
      });
      globe.on('click', select);
      globe.on('mouseenter', 'pins', () => { globe.getCanvas().style.cursor = 'pointer'; });
      globe.on('mouseleave', 'pins', () => { globe.getCanvas().style.cursor = ''; });
      map.on('layeradd layerremove overlayadd overlayremove', schedule);
      options.watch?.(schedule, true);
    } catch {
      status.textContent = 'Globe unavailable. Check your connection and WebGL support.';
    }
  };
  dialog.addEventListener('close', () => {
    map.off('layeradd layerremove overlayadd overlayremove', schedule);
    options.watch?.(schedule, false);
    cancelAnimationFrame(frame);
    frame = 0;
    ready = false;
    globe?.remove();
    globe = null;
    records = [];
    selection.hidden = true;
  });
};
