// Ocean map: front end.
// Two ways to get data, behind one interface (see `staticSource` and `apiSource`):
//   - API mode: when served by the FastAPI app (docker compose up), it asks /api/...
//     for regions, map colours, a region's values and its history.
//   - Static mode: anywhere else (e.g. a plain file server), it reads the snapshot files
//     in data/ made by pipeline/export_static.py. No history in this mode.
// The rest of the page doesn't know which one it is talking to. Swapping the backend
// without touching the UI is the point of that seam.
{
  // How each variable is coloured and explained. `log` = colour on a log scale.
  const LAYERS = {
    sst: {
      short: 'Temperature', dec: 1, stops: [[0, '#2b3a8c'], [10, '#3f8fc0'], [20, '#f2d76b'], [30, '#c2321f']],
      say: v => v < 5 ? 'Cold polar water.' : v < 18 ? 'Cool temperate water.' : v < 25 ? 'Warm subtropical water.' : 'Tropical water; warm enough for reef-building corals.',
    },
    sst_anomaly: {
      short: 'Anomaly', dec: 2, signed: true, stops: [[-3, '#2166ac'], [-1, '#92c5de'], [0, '#f7f7f7'], [1, '#f4a582'], [3, '#b2182b']],
      say: v => v > 1 ? 'Much warmer than normal for this month. Long warm spells like this stress corals.' : v > 0.3 ? 'A little warmer than normal for this month.' : v < -1 ? 'Much cooler than normal for this month.' : v < -0.3 ? 'A little cooler than normal for this month.' : 'Close to normal for this month.',
    },
    chlorophyll: {
      short: 'Chlorophyll', dec: 3, log: true, stops: [[0.03, '#1d3c7a'], [0.1, '#3f87a6'], [0.3, '#7cbf7a'], [1, '#d7c440'], [5, '#8a5a1b']],
      say: v => v < 0.1 ? 'Very little plant life: clear, nutrient-poor open ocean.' : v < 1 ? 'Moderate plankton growth.' : 'Lots of plankton. Very high values can mean an algal bloom.',
    },
    clarity_kd490: {
      short: 'Clarity', dec: 3, log: true, stops: [[0.02, '#0b2e6b'], [0.04, '#2d7fb8'], [0.1, '#7fc6b5'], [0.3, '#c9b86a'], [1, '#7a4b1c']],
      say: v => `${v < 0.04 ? 'Very clear water' : v < 0.1 ? 'Clear water' : v < 0.3 ? 'Somewhat cloudy water' : 'Murky water'}. Sunlight fades to about a third by ${Math.round(1 / v)} m deep.`,
    },
    salinity: {
      short: 'Salinity', dec: 2, stops: [[32, '#5aa36b'], [33.5, '#9fd3c7'], [34.5, '#f4f1de'], [35.5, '#e9a86b'], [36.5, '#b5482e'], [38, '#6b1f2a']],
      say: v => v < 33 ? 'Fresher than usual seawater: rain, rivers or melting ice.' : v > 36 ? 'Saltier than usual: strong evaporation.' : 'Typical open-ocean salinity.',
    },
    // From the Copernicus model (estimates, monthly).
    oxygen: {
      short: 'Oxygen', dec: 0, stops: [[180, '#2a1a4f'], [220, '#34589c'], [260, '#3f93b5'], [300, '#7fcab8'], [340, '#c9ead2']],
      say: v => v < 180 ? 'Lower oxygen than usual for surface water.' : v < 250 ? 'Normal for warm water. Warm water holds less dissolved oxygen than cold water.' : 'Well oxygenated, typical of cold water.',
    },
    ph: {
      short: 'pH', dec: 3, stops: [[7.95, '#b5482e'], [8.0, '#e9a86b'], [8.05, '#f4f1de'], [8.1, '#7fc6b5'], [8.15, '#2d7fb8']],
      say: v => v < 8.0 ? 'More acidic than the open-ocean average, often from upwelled CO₂-rich water. Lower pH makes shell and reef building harder.' : v > 8.1 ? 'Less acidic than the open-ocean average.' : 'Typical surface pH today, about 8.05 (it was near 8.2 before industrial times).',
    },
    nitrate: {
      short: 'Nitrate', dec: 2, log: true, stops: [[0.01, '#1d3c7a'], [0.1, '#3f87a6'], [1, '#7cbf7a'], [5, '#d7c440'], [20, '#8a5a1b']],
      say: v => v < 0.1 ? 'Almost none: nutrient-starved water where little can grow.' : v < 5 ? 'Some nitrate available for plankton.' : 'Nutrient-rich water, usually from upwelling or mixing with deep water.',
    },
    phosphate: {
      short: 'Phosphate', dec: 2, log: true, stops: [[0.02, '#1d3c7a'], [0.1, '#3f87a6'], [0.3, '#7cbf7a'], [0.8, '#d7c440'], [2, '#8a5a1b']],
      say: v => v < 0.1 ? 'Very little phosphate: nutrient-poor water.' : v < 0.8 ? 'Moderate phosphate.' : 'Phosphate-rich water, usually from upwelling or mixing with deep water.',
    },
  };

  // Zoomed out, the map shows 5° squares. From this zoom on it shows 1° squares, which arrive
  // as map tiles (API mode only): 43,000 squares are too many to send to every browser at once.
  const FINE_ZOOM = 3;
  const BASE = new URL('.', location.href).href;

  const $ = id => document.getElementById(id);
  const esc = s => String(s).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
  const fmt = (v, d, signed) => (signed && v > 0 ? '+' : '') + v.toFixed(d);
  const month = t => t ? new Date(t).toLocaleDateString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' }) : '';
  const isDark = () => {
    const t = document.documentElement.dataset.theme;
    return t ? t === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  };

  let src, regions, active = 'sst', at = '', selected = null, hovered = null, map, shown = null, detailReq = 0, marked = null, tilesUrl = null;

  async function load(path, options) {
    const r = await fetch(path, options);
    if (!r.ok) throw new Error(`${path}: ${r.status}`);
    return r.json();
  }

  // ---- data sources -------------------------------------------------------------------
  async function staticSource() {
    const [rg, st] = await Promise.all([load('data/regions.geojson'), load('data/region_stats.json')]);
    const variables = Object.fromEntries(Object.entries(st.variables).map(([k, v]) => [k, { ...v, times: v.time ? [v.time] : [] }]));
    return {
      mode: 'static', regions: rg, variables,
      values: async key => ({ time: st.variables[key].time, values: Object.fromEntries(Object.entries(st.regions).filter(([, r]) => r[key]).map(([id, r]) => [id, r[key].mean])) }),
      region: async id => ({
        name: rg.features.find(f => f.properties.region_id === id)?.properties.name,
        values: Object.fromEntries(Object.entries(st.regions[id] || {}).map(([k, r]) => [k, { ...r, time: st.variables[k].time }])),
      }),
      history: async (id, key) => (st.regions[id]?.[key] ? [{ time: st.variables[key].time, mean: st.regions[id][key].mean }] : []),
    };
  }

  async function apiSource() {
    const [rg, vars] = await Promise.all([
      load('api/regions', { cache: 'no-cache' }), // always check that our copy is still current
      load('api/variables'),
    ]);
    const q = a => (a ? `?at=${encodeURIComponent(a)}` : '');
    return {
      mode: 'api', regions: rg, variables: Object.fromEntries(vars.map(v => [v.key, v])),
      values: (key, a) => load(`api/map/${encodeURIComponent(key)}${q(a)}`),
      region: (id, a) => load(`api/regions/${encodeURIComponent(id)}${q(a)}`),
      tiles: (key, t) => `${BASE}api/tiles/${encodeURIComponent(key)}/{z}/{x}/{y}.mvt?time=${encodeURIComponent(t)}`,
      // Some sources publish every few days and are refreshed nightly. The chart is monthly,
      // so keep the last point of each month (rows arrive oldest first).
      history: async (id, key) => [...new Map((await load(`api/regions/${encodeURIComponent(id)}/history?variable=${encodeURIComponent(key)}`))
        .map(p => [p.time.slice(0, 7), p])).values()],
      status: () => load('api/status'),
    };
  }

  // ---- drawing --------------------------------------------------------------------------
  function colorExpr(key) {
    const L = LAYERS[key];
    // Models can give tiny or slightly negative nutrient values; clamp before taking a log.
    const input = L.log ? ['ln', ['max', ['get', key], 0.0001]] : ['get', key];
    const stops = L.stops.flatMap(([v, c]) => [L.log ? Math.log(v) : v, c]);
    return ['case', ['has', key], ['interpolate', ['linear'], input, ...stops], 'rgba(110,125,132,.28)'];
  }

  const hasData = k => (src.variables[k]?.times || []).length > 0;

  function drawLayers() {
    $('layers').innerHTML = Object.entries(LAYERS).map(([k, L]) =>
      `<button type="button" role="radio" id="layer-${k}" data-k="${k}" aria-checked="${k === active}" ${hasData(k) ? '' : 'disabled title="No data loaded yet"'}>${L.short}</button>`).join('');
  }

  // Month picker: every month that has data for any variable. Each layer then shows its
  // newest data on or before the end of the chosen month.
  function drawWhen() {
    const months = [...new Set(Object.values(src.variables).flatMap(v => v.times || []).map(t => t.slice(0, 7)))].sort().reverse();
    $('when-row').hidden = src.mode === 'static' || months.length < 2;
    $('when').innerHTML = `<option value="">Newest data</option>` + months.map(m =>
      `<option value="${m}">${esc(month(m + '-15T00:00:00Z'))}</option>`).join('');
    $('when').value = at ? at.slice(0, 7) : '';
  }

  function drawLegend() {
    const L = LAYERS[active], v = src.variables[active];
    const pos = x => L.log ? Math.log(x) : x;
    const lo = pos(L.stops[0][0]), hi = pos(L.stops.at(-1)[0]);
    const grad = L.stops.map(([x, c]) => `${c} ${((pos(x) - lo) / (hi - lo) * 100).toFixed(1)}%`).join(',');
    $('legend').innerHTML =
      `<div class="bar" style="background:linear-gradient(90deg,${grad})"></div>
       <div class="ticks">${L.stops.map(([x]) => `<span>${fmt(x, x < 1 && x > -1 && x !== 0 ? (x < 0.1 ? 2 : 1) : 0, L.signed)}</span>`).join('')}</div>
       <p class="when">${esc(v.label)}${v.units ? ' in ' + esc(v.units) : ''}, ${esc(month(shown?.time))}${v.dataset?.startsWith('cmems_') ? ' (model estimate). Grey squares have no data.' : '. Grey squares have no data (cloud, ice or winter darkness).'}</p>`;
  }

  // History chart for the active variable: one 2px line, a dot per time step, newest
  // value labelled, hover a dot to read it.
  function sparkline(points, L, units) {
    if (points.length < 2) return `<p class="spark-note">History appears here once more than one month is loaded${src.mode === 'static' ? ' (run the API version)' : ''}.</p>`;
    const W = 300, H = 70, P = 6;
    const ys = points.map(p => p.mean), lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
    const x = i => P + i * (W - 2 * P) / (points.length - 1), y = v => H - P - (v - lo) / span * (H - 2 * P);
    const d = points.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.mean).toFixed(1)}`).join('');
    const dots = points.map((p, i) => `<circle cx="${x(i).toFixed(1)}" cy="${y(p.mean).toFixed(1)}" r="${i === points.length - 1 ? 4 : 2.5}" data-i="${i}"></circle>
      <rect x="${(x(i) - (W - 2 * P) / (points.length - 1) / 2).toFixed(1)}" y="0" width="${((W - 2 * P) / (points.length - 1)).toFixed(1)}" height="${H}" data-i="${i}"></rect>`).join('');
    const last = points.at(-1);
    return `<div class="spark" data-points='${esc(JSON.stringify(points.map(p => [p.time, p.mean])))}' data-dec="${L.dec}" data-units="${esc(units)}" data-signed="${L.signed ? 1 : ''}">
      <p class="spark-read">${esc(month(last.time))}: <b>${fmt(last.mean, L.dec, L.signed)} ${esc(units)}</b></p>
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="History over ${points.length} time steps, from ${fmt(lo, L.dec, L.signed)} to ${fmt(hi, L.dec, L.signed)} ${esc(units)}"><path d="${d}"></path>${dots}</svg>
      <p class="spark-axis"><span>${esc(month(points[0].time))}</span><span>low ${fmt(lo, L.dec, L.signed)} · high ${fmt(hi, L.dec, L.signed)}</span></p></div>`;
  }

  async function drawDetail() {
    if (!selected) return;
    const req = ++detailReq; // ignore answers to clicks that were superseded
    const [{ name, values: vals }, hist] = await Promise.all([src.region(selected, at), src.history(selected, active)]);
    if (req !== detailReq) return;
    $('detail').innerHTML = `<h2>${esc(name)}</h2>` + Object.entries(LAYERS).filter(([k]) => src.variables[k]).map(([k, L]) => {
      const v = src.variables[k], s = vals[k], on = k === active ? ' on' : '';
      if (!s) return `<div class="row none${on}"><span class="name">${esc(v.label)}</span><span class="val">no data</span></div>`;
      const range = s.min != null ? ` Range in region: ${fmt(s.min, L.dec, L.signed)} to ${fmt(s.max, L.dec, L.signed)}.` : '';
      return `<div class="row${on}"><span class="name">${esc(v.label)}</span><span class="val">${fmt(s.mean, L.dec, L.signed)} ${esc(v.units)}</span><span class="say">${esc(L.say(s.mean))}${range} ${esc(month(s.time))}.</span></div>` +
        (k === active ? sparkline(hist, L, v.units) : '');
    }).join('');
  }

  function drawSources() {
    const seen = new Map();
    for (const v of Object.values(src.variables)) if (v.times?.length) seen.set(v.source, v.dataset);
    const link = id => id.startsWith('cmems_')
      ? 'https://data.marine.copernicus.eu/product/GLOBAL_ANALYSISFORECAST_BGC_001_028/description'
      : `https://coastwatch.pfeg.noaa.gov/erddap/griddap/${encodeURIComponent(id)}.html`;
    $('sources').innerHTML = 'Data: ' + [...seen].map(([s, id]) => `<a href="${link(id)}">${esc(s)}</a>`).join(' · ') +
      `. Surface values averaged over each region; land and cloud gaps left out. Land: NASA Blue Marble. Coastlines and land relief: Natural Earth. Seafloor relief: ETOPO1 (NOAA). Mode: ${src.mode === 'api' ? 'live API' : 'static snapshot'}.`;
  }

  // One line saying how fresh the data is, or which layers have stopped refreshing.
  async function drawFreshness() {
    if (!src.status) return;
    const { variables } = await src.status();
    const late = Object.keys(variables).filter(k => variables[k].stale);
    const oldest = Object.values(variables).map(v => v.last_success).filter(Boolean).sort()[0];
    const names = late.map(k => LAYERS[k]?.short || k).join(', ');
    $('freshness').classList.toggle('late', late.length > 0);
    $('freshness').textContent = late.length
      ? `Not refreshed in the last 2 days: ${names}. The map shows the newest data it has.`
      : `Last checked for new data ${new Date(oldest).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}.`;
    $('freshness').hidden = false;
  }

  // Fetch the active layer's numbers and paint them onto the region features.
  async function paint() {
    const key = active;
    try { shown = await src.values(key, at); }
    catch { shown = { time: null, values: {} }; }
    if (key !== active) return;
    for (const f of regions.features) {
      for (const k in LAYERS) delete f.properties[k];
      const v = shown.values[f.properties.region_id];
      if (v != null) f.properties[key] = v;
    }
    map.getSource('regions').setData(regions);
    map.setPaintProperty('regions-fill', 'fill-color', colorExpr(key));
    paintFine(key);
    drawLegend();
  }

  // Show the 1° squares for this variable and time. A month that has only been loaded at 5° has
  // no tiles, and then the 5° squares stay at every zoom.
  //
  // Each variable and time gets a new source. Changing the address of an existing one
  // (setTiles) looks simpler, but if the map moves at that moment, tiles still on their way for
  // the old address can stay on screen for good.
  const SQUARE_LAYERS = ['squares-fill', 'squares-line', 'squares-hi'];
  function paintFine(key) {
    const url = src.tiles && shown.tile_time ? src.tiles(key, shown.tile_time) : null;
    if (url !== tilesUrl) {
      for (const id of SQUARE_LAYERS) if (map.getLayer(id)) map.removeLayer(id);
      if (map.getSource('squares')) map.removeSource('squares');
      if (url) {
        const c = mapColors(), from = { source: 'squares', 'source-layer': 'squares', minzoom: FINE_ZOOM };
        // Only zoom 2 and 3 tiles exist. Closer in, the map enlarges those: a square has no more detail to show.
        map.addSource('squares', { type: 'vector', tiles: [url], minzoom: 2, maxzoom: 3, promoteId: 'region_id' });
        map.addLayer({ id: 'squares-fill', type: 'fill', ...from, paint: { 'fill-color': colorExpr(key), 'fill-opacity': 0.9 } }, 'sea-relief');
        map.addLayer({ id: 'squares-line', type: 'line', ...from, paint: { 'line-color': c.grid, 'line-width': 0.5 } }, 'land');
        map.addLayer({ id: 'squares-hi', type: 'line', ...from, paint: outline(c) });
        if (marked?.source === 'squares') mark(marked, { selected: true });   // a new source forgets the selection
      }
      tilesUrl = url;
    }
    for (const id of ['regions-fill', 'regions-line']) map.setLayerZoomRange(id, 0, url ? FINE_ZOOM : 24);
    drawGridNote();
  }

  // Turn the outline of a square on or off.
  function mark(f, state) {
    if (f && map.getSource(f.source)) map.setFeatureState(f, state);
  }

  function drawGridNote() {
    $('grid').textContent = !tilesUrl ? 'Squares are 5° wide, about 550 km at the equator.'
      : map.getZoom() < FINE_ZOOM ? 'Squares are 5° wide, about 550 km at the equator. Zoom in for 1° squares.'
        : 'Squares are 1° wide, about 110 km at the equator.';
  }

  function setActive(k) {
    active = k;
    drawLayers(); paint(); drawDetail();
  }

  function setAt(m) {
    // End of the chosen month, so "on or before" includes the whole month.
    at = m ? new Date(Date.UTC(+m.slice(0, 4), +m.slice(5, 7), 0, 23, 59, 59)).toISOString() : '';
    paint(); drawDetail();
  }

  function mapColors() {
    // Same colours as style.css (CSS light-dark() values can't be handed to MapLibre).
    // The land colour only shows for a moment, until the satellite tiles have loaded.
    return isDark()
      ? { sea: '#0d1c24', land: '#5c6850', landLight: 0.8, coast: '#e08a4f', grid: 'rgba(255,255,255,.12)', ink: '#e6eef1' }
      : { sea: '#bfe3ee', land: '#505c50', landLight: 1, coast: '#a8551b', grid: 'rgba(19,36,46,.15)', ink: '#13242e' };
  }

  // Outline of the square under the pointer, and of the selected one.
  const outline = c => ({
    'line-color': ['case', ['boolean', ['feature-state', 'selected'], false], '#d6127e', c.ink],
    'line-width': ['case', ['boolean', ['feature-state', 'selected'], false], 3, ['boolean', ['feature-state', 'hover'], false], 1.5, 0],
  });

  function restyle() {
    const c = mapColors();
    map.setPaintProperty('sea', 'background-color', c.sea);
    map.setPaintProperty('land', 'fill-color', c.land);
    map.setPaintProperty('land-picture', 'raster-brightness-max', c.landLight);
    map.setPaintProperty('coast', 'line-color', c.coast);
    for (const s of ['regions', 'squares']) {
      if (!map.getSource(s)) continue;
      map.setPaintProperty(`${s}-line`, 'line-color', c.grid);
      map.setPaintProperty(`${s}-hi`, 'line-color', outline(c)['line-color']);
    }
  }

  async function start() {
    // Use the API if this page is being served by it; otherwise fall back to static files.
    src = await fetch('api/health').then(r => (r.ok ? apiSource() : staticSource())).catch(() => staticSource());
    regions = src.regions;
    const land = await load('data/land.geojson');
    const c = mapColors();
    map = new maplibregl.Map({
      container: 'map',
      // Start the world at 20°E (southern Africa) so no ocean is cut in half by the map's edge.
      bounds: [[20, -76], [380, 82]], fitBoundsOptions: { padding: 8 }, minZoom: 0, maxZoom: 6,
      attributionControl: { compact: true },
      style: {
        version: 8,
        sources: {
          land: { type: 'geojson', data: land, attribution: 'Natural Earth' },
          // Satellite picture of the land, clear over the sea. Built by pipeline/land_texture.py.
          'land-tiles': { type: 'raster', tiles: [new URL('data/land-tiles/', document.baseURI).href + '{z}/{x}/{y}.webp'], tileSize: 512, maxzoom: 3, attribution: 'NASA Blue Marble' },
          // Light and shadow of the seafloor, clear elsewhere. Built by pipeline/sea_relief.py.
          'sea-relief': { type: 'raster', tiles: [new URL('data/sea-relief/', document.baseURI).href + '{z}/{x}/{y}.webp'], tileSize: 512, maxzoom: 3, attribution: 'Seafloor: ETOPO1, NOAA' },
          regions: { type: 'geojson', data: regions, attribution: 'NOAA CoastWatch ERDDAP · E.U. Copernicus Marine Service Information' },
        },
        layers: [
          { id: 'sea', type: 'background', paint: { 'background-color': c.sea } },
          { id: 'regions-fill', type: 'fill', source: 'regions', paint: { 'fill-color': colorExpr(active), 'fill-opacity': 0.9 } },
          // On top of the colours, under the grid lines: it shades whichever layer is showing.
          { id: 'sea-relief', type: 'raster', source: 'sea-relief', paint: { 'raster-opacity': 0.75 } },
          { id: 'regions-line', type: 'line', source: 'regions', paint: { 'line-color': c.grid, 'line-width': 0.5 } },
          { id: 'land', type: 'fill', source: 'land', filter: ['==', ['get', 'kind'], 'land'], paint: { 'fill-color': c.land } },
          { id: 'land-picture', type: 'raster', source: 'land-tiles', paint: { 'raster-brightness-max': c.landLight } },
          { id: 'coast', type: 'line', source: 'land', filter: ['==', ['get', 'kind'], 'coast'], paint: { 'line-color': c.coast, 'line-width': 1 } },
          { id: 'regions-hi', type: 'line', source: 'regions', paint: outline(c) },
        ],
      },
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-left');
    // The flat map stretches the polar seas enormously; the globe shows true sizes.
    map.addControl(new maplibregl.GlobeControl(), 'top-left');

    // A globe is much smaller than a flat world at the same zoom, so zoom in until it fills the space.
    map.on('projectiontransition', e => {
      if (e.newProjection !== 'globe') return;
      const { clientWidth: w, clientHeight: h } = map.getContainer();
      const zoom = Math.log2(0.9 * Math.min(w, h) * Math.PI / 512); // globe diameter = 512 * 2^zoom / pi
      if (map.getZoom() < zoom) map.easeTo({ zoom });
    });

    // Hover and click work the same on both grids.
    for (const layer of ['regions-fill', 'squares-fill']) {
      const target = e => ({ source: e.features[0].source, sourceLayer: e.features[0].sourceLayer, id: e.features[0].id });
      map.on('mousemove', layer, e => {
        mark(hovered, { hover: false });
        mark(hovered = target(e), { hover: true });
        map.getCanvas().style.cursor = 'pointer';
      });
      map.on('mouseleave', layer, () => {
        mark(hovered, { hover: false });
        hovered = null;
        map.getCanvas().style.cursor = '';
      });
      map.on('click', layer, e => {
        mark(marked, { selected: false });
        mark(marked = target(e), { selected: true });
        selected = e.features[0].properties.region_id;
        drawDetail();
      });
    }
    map.on('zoom', drawGridNote);
    map.on('load', () => { $('status').textContent = ''; paint(); });

    $('layers').addEventListener('click', e => {
      const b = e.target.closest('button[data-k]');
      if (b && !b.disabled) setActive(b.dataset.k);
    });
    $('layers').addEventListener('keydown', e => {
      if (!['ArrowRight', 'ArrowLeft'].includes(e.key)) return;
      const keys = Object.keys(LAYERS).filter(hasData);
      const i = keys.indexOf(active), n = keys[(i + (e.key === 'ArrowRight' ? 1 : keys.length - 1)) % keys.length];
      setActive(n); $(`layer-${n}`).focus();
    });
    new MutationObserver(() => map.isStyleLoaded() && restyle()).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => map.isStyleLoaded() && restyle());

    $('when').addEventListener('change', e => setAt(e.target.value));
    $('detail').addEventListener('pointerover', e => {
      const i = e.target.dataset?.i, box = e.target.closest('.spark');
      if (i === undefined || !box) return;
      const [t, v] = JSON.parse(box.dataset.points)[i];
      box.querySelector('.spark-read').innerHTML = `${esc(month(t))}: <b>${fmt(v, +box.dataset.dec, !!box.dataset.signed)} ${esc(box.dataset.units)}</b>`;
      box.querySelectorAll('circle').forEach(c => c.classList.toggle('hot', c.dataset.i === i));
    });

    if (!hasData(active)) active = Object.keys(LAYERS).find(hasData) || active;
    drawLayers(); drawWhen(); drawSources();
    drawFreshness().catch(() => {}); // nice to have; the map works without it
  }

  start().catch(err => { $('status').textContent = 'Could not load the map data: ' + err.message; });
}
