// Pacific ocean map: front end.
// Loads three static files made by the pipeline and draws them with MapLibre:
//   data/regions.geojson    the region shapes (one 5° square each)
//   data/region_stats.json  per-region numbers, keyed by region_id
//   data/land.geojson       coastlines (Natural Earth, public domain)
// Clicking a region is a lookup in region_stats; no server is involved yet.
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
      short: 'Salinity', dec: 2, stops: [[32, '#5aa36b'], [33.5, '#9fd3c7'], [34.5, '#f4f1de'], [35.5, '#e9a86b'], [36.5, '#b5482e']],
      say: v => v < 33 ? 'Fresher than usual seawater: rain, rivers or melting ice.' : v > 36 ? 'Saltier than usual: strong evaporation.' : 'Typical open-ocean salinity.',
    },
  };

  const $ = id => document.getElementById(id);
  const esc = s => String(s).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
  const fmt = (v, d, signed) => (signed && v > 0 ? '+' : '') + v.toFixed(d);
  const month = t => t ? new Date(t).toLocaleDateString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' }) : '';
  const isDark = () => {
    const t = document.documentElement.dataset.theme;
    return t ? t === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  };

  let stats, regions, active = 'sst', selected = null, hovered = null, map;

  function colorExpr(key) {
    const L = LAYERS[key];
    const input = L.log ? ['ln', ['get', key]] : ['get', key];
    const stops = L.stops.flatMap(([v, c]) => [L.log ? Math.log(v) : v, c]);
    return ['case', ['has', key], ['interpolate', ['linear'], input, ...stops], 'rgba(110,125,132,.28)'];
  }

  function drawLayers() {
    $('layers').innerHTML = Object.entries(LAYERS).map(([k, L]) => {
      const has = !!stats.variables[k]?.time;
      return `<button type="button" role="radio" id="layer-${k}" data-k="${k}" aria-checked="${k === active}" ${has ? '' : 'disabled title="Not in this data snapshot yet"'}>${L.short}</button>`;
    }).join('');
  }

  function drawLegend() {
    const L = LAYERS[active], v = stats.variables[active];
    const pos = x => L.log ? Math.log(x) : x;
    const lo = pos(L.stops[0][0]), hi = pos(L.stops.at(-1)[0]);
    const grad = L.stops.map(([x, c]) => `${c} ${((pos(x) - lo) / (hi - lo) * 100).toFixed(1)}%`).join(',');
    $('legend').innerHTML =
      `<div class="bar" style="background:linear-gradient(90deg,${grad})"></div>
       <div class="ticks">${L.stops.map(([x]) => `<span>${fmt(x, x < 1 && x > -1 && x !== 0 ? (x < 0.1 ? 2 : 1) : 0, L.signed)}</span>`).join('')}</div>
       <p class="when">${esc(v.label)} in ${esc(v.units)}, ${esc(month(v.time))}. Grey squares have no data (cloud, ice or winter darkness).</p>`;
  }

  function drawDetail() {
    if (!selected) return;
    const f = regions.features.find(x => x.properties.region_id === selected);
    const s = stats.regions[selected] || {};
    $('detail').innerHTML = `<h2>${esc(f.properties.name)}</h2>` + Object.entries(LAYERS).map(([k, L]) => {
      const v = stats.variables[k], m = s[k]?.mean;
      if (m === undefined) return `<div class="row none${k === active ? ' on' : ''}"><span class="name">${esc(v.label)}</span><span class="val">no data</span></div>`;
      const range = s[k].min !== undefined ? ` Range in region: ${fmt(s[k].min, L.dec, L.signed)} to ${fmt(s[k].max, L.dec, L.signed)}.` : '';
      return `<div class="row${k === active ? ' on' : ''}"><span class="name">${esc(v.label)}</span><span class="val">${fmt(m, L.dec, L.signed)} ${esc(v.units)}</span><span class="say">${esc(L.say(m))}${range} ${esc(month(v.time))}.</span></div>`;
    }).join('');
  }

  function drawSources() {
    const seen = new Map();
    for (const v of Object.values(stats.variables)) if (v.time) seen.set(v.dataset, v.source);
    $('sources').innerHTML = 'Data: ' + [...seen].map(([id, src]) =>
      `<a href="https://coastwatch.pfeg.noaa.gov/erddap/griddap/${encodeURIComponent(id)}.html">${esc(src)}</a>`).join(' · ') +
      '. Surface values averaged over each region; land and cloud gaps left out. Coastlines: Natural Earth.';
  }

  function setActive(k) {
    active = k;
    map.setPaintProperty('regions-fill', 'fill-color', colorExpr(k));
    drawLayers(); drawLegend(); drawDetail();
  }

  function mapColors() {
    // Same colours as style.css (CSS light-dark() values can't be handed to MapLibre).
    return isDark()
      ? { sea: '#0d1c24', land: '#1f2c33', coast: '#e08a4f', grid: 'rgba(255,255,255,.12)', ink: '#e6eef1' }
      : { sea: '#bfe3ee', land: '#fbfbf2', coast: '#a8551b', grid: 'rgba(19,36,46,.15)', ink: '#13242e' };
  }

  function restyle() {
    const c = mapColors();
    map.setPaintProperty('sea', 'background-color', c.sea);
    map.setPaintProperty('land', 'fill-color', c.land);
    map.setPaintProperty('coast', 'line-color', c.coast);
    map.setPaintProperty('regions-line', 'line-color', c.grid);
    map.setPaintProperty('regions-hi', 'line-color', ['case', ['boolean', ['feature-state', 'selected'], false], '#d6127e', c.ink]);
  }

  async function load(path) {
    const r = await fetch(path);
    if (!r.ok) throw new Error(`${path}: ${r.status}`);
    return r.json();
  }

  async function start() {
    const [rg, st, land] = await Promise.all(['data/regions.geojson', 'data/region_stats.json', 'data/land.geojson'].map(load));
    regions = rg; stats = st;
    // Copy each region's means onto its feature so MapLibre can colour by them.
    for (const f of regions.features) {
      const s = stats.regions[f.properties.region_id] || {};
      for (const k in s) f.properties[k] = s[k].mean;
    }
    const c = mapColors();
    map = new maplibregl.Map({
      container: 'map',
      bounds: [[120, -58], [290, 60]], fitBoundsOptions: { padding: 8 }, minZoom: 0, maxZoom: 6,
      attributionControl: { compact: true },
      style: {
        version: 8,
        sources: {
          land: { type: 'geojson', data: land, attribution: 'Natural Earth' },
          regions: { type: 'geojson', data: regions, attribution: 'NOAA CoastWatch ERDDAP' },
        },
        layers: [
          { id: 'sea', type: 'background', paint: { 'background-color': c.sea } },
          { id: 'regions-fill', type: 'fill', source: 'regions', paint: { 'fill-color': colorExpr(active), 'fill-opacity': 0.9 } },
          { id: 'regions-line', type: 'line', source: 'regions', paint: { 'line-color': c.grid, 'line-width': 0.5 } },
          { id: 'land', type: 'fill', source: 'land', paint: { 'fill-color': c.land } },
          { id: 'coast', type: 'line', source: 'land', paint: { 'line-color': c.coast, 'line-width': 1 } },
          { id: 'regions-hi', type: 'line', source: 'regions', paint: {
            'line-color': ['case', ['boolean', ['feature-state', 'selected'], false], '#d6127e', c.ink],
            'line-width': ['case', ['boolean', ['feature-state', 'selected'], false], 3, ['boolean', ['feature-state', 'hover'], false], 1.5, 0],
          } },
        ],
      },
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-left');

    map.on('mousemove', 'regions-fill', e => {
      const id = e.features[0].id;
      if (hovered !== null && hovered !== id) map.setFeatureState({ source: 'regions', id: hovered }, { hover: false });
      hovered = id;
      map.setFeatureState({ source: 'regions', id }, { hover: true });
      map.getCanvas().style.cursor = 'pointer';
    });
    map.on('mouseleave', 'regions-fill', () => {
      if (hovered !== null) map.setFeatureState({ source: 'regions', id: hovered }, { hover: false });
      hovered = null;
      map.getCanvas().style.cursor = '';
    });
    map.on('click', 'regions-fill', e => {
      const f = e.features[0];
      const prev = regions.features.find(x => x.properties.region_id === selected);
      if (prev) map.setFeatureState({ source: 'regions', id: prev.id }, { selected: false });
      selected = f.properties.region_id;
      map.setFeatureState({ source: 'regions', id: f.id }, { selected: true });
      drawDetail();
    });
    map.on('load', () => { $('status').textContent = ''; });

    $('layers').addEventListener('click', e => {
      const b = e.target.closest('button[data-k]');
      if (b && !b.disabled) setActive(b.dataset.k);
    });
    $('layers').addEventListener('keydown', e => {
      if (!['ArrowRight', 'ArrowLeft'].includes(e.key)) return;
      const keys = Object.keys(LAYERS).filter(k => stats.variables[k]?.time);
      const i = keys.indexOf(active), n = keys[(i + (e.key === 'ArrowRight' ? 1 : keys.length - 1)) % keys.length];
      setActive(n); $(`layer-${n}`).focus();
    });
    new MutationObserver(() => map.isStyleLoaded() && restyle()).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => map.isStyleLoaded() && restyle());

    drawLayers(); drawLegend(); drawSources();
  }

  start().catch(err => { $('status').textContent = 'Could not load the map data: ' + err.message; });
}
