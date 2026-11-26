//setting bounds of the map, adding padding for panning, creating map and setting bounds for zoom
//numbers for Latitude/Longitude: https://epsg.io/2898-area
const berlinBounds = L.latLngBounds([52.33, 13.09], [52.65, 13.76]);
const panBounds = berlinBounds.pad(0.15)
const map = L.map('map', {maxBounds: panBounds, maxBoundsViscosity: 1.0});
map.setMinZoom(map.getBoundsZoom(berlinBounds));
map.fitBounds(berlinBounds);

L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '&copy; OpenStreetMap contributors',
    maxZoom: 19,
}).addTo(map);

let drawMode = false, drawStart = null, drawnRect = null;

const themeBtn = document.getElementById('theme-toggle');

function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    themeBtn.textContent = theme === 'dark' ? '☀️' : '🌙';
    themeBtn.title = theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode';
}

let theme = null;
try { theme = localStorage.getItem('theme'); } catch {}
if (!theme) theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
applyTheme(theme);

themeBtn.onclick = () => {
    theme = theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('theme', theme); } catch {}
    applyTheme(theme);
};

const DrawControl = L.Control.extend({
    onAdd() {
        const btn = L.DomUtil.create('button', 'draw-btn');
        btn.textContent = '▭';
        btn.title = 'Draw a region';
        L.DomEvent.disableClickPropagation(btn);
        btn.onclick = () => {
            drawMode = !drawMode;
            btn.classList.toggle('active', drawMode);
            map.getContainer().style.cursor = drawMode ? 'crosshair' : '';
            drawMode ? map.dragging.disable() : map.dragging.enable();
        };
        return btn;
    }
});
new DrawControl({ position: 'topleft' }).addTo(map);

map.on('mousedown', e => {
    if (!drawMode) return;
    drawStart = e.latlng;
    if (drawnRect) map.removeLayer(drawnRect);
    drawnRect = L.rectangle([drawStart, drawStart], { color: '#e67e22', weight: 2 }).addTo(map);
});

map.on('mousemove', e => {
    if (drawStart) drawnRect.setBounds([drawStart, e.latlng]);
});

map.on('mouseup', async () => {
    if (!drawStart) return;
    drawStart = null;
    const b = drawnRect.getBounds();
    const region = { west: b.getWest(), east: b.getEast(), south: b.getSouth(), north: b.getNorth() };
    try {
        const res = await fetch('/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ region })
        });
        if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
        console.log('Saved settings:', await res.json());
    } catch (err) {
        console.error('Could not save region:', err);
    }
});

let layer, region;
async function display(load) {
    const status = document.getElementById('status');
    if (layer) { map.removeLayer(layer); layer = null; }
    if (region) { map.removeLayer(region); region = null; }
    try {
        const data = await load();
        if (!data.metadata.query_result_counts) throw new Error('Missing NebulaStream results');

        const [west, east, south, north] = data.metadata.bbox;
        region = L.rectangle([[south, west], [north, east]], {
            color: '#2463eb', weight: 2, dashArray: '8 6', fillOpacity: 0.04
        }).addTo(map).bindTooltip('NES query region');
        region.bringToBack();
        layer = L.geoJSON(data, {
            pointToLayer: (feature, latlng) => L.circleMarker(latlng, {
                radius: 8, color: feature.properties.delay_s == null ? '#666' :
                    feature.properties.nes_late ? '#c62828' : '#16734b',
                fillOpacity: 0.8, weight: feature.properties.nes_in_region ? 5 : 2
            }),
            onEachFeature: (feature, marker) => {
                const p = feature.properties, popup = document.createElement('div');
                popup.textContent = `${p.line} trip ${p.trip_id} (${p.service_date}) → ${p.next_stop} | delay: ${p.delay_s == null ? 'unknown' : p.delay_s + ' s'} | update age at snapshot: ${p.update_age_s} s | ESTIMATED`;
                if ('nes_in_region' in p) popup.textContent += ` | NES region: ${p.nes_in_region ? 'inside' : 'outside'} | NES late + region: ${p.nes_late_in_region}`;
                marker.bindPopup(popup);
            }
        }).addTo(map);

        const age = Math.round(Date.now() / 1000 - data.metadata.feed_timestamp);
        status.textContent = `${age > 300 || age < -60 ? 'STALE / CLOCK MISMATCH' : 'AUTO-REFRESH'}: ${new Date(data.metadata.feed_timestamp * 1000).toISOString()} — ${data.features.length} estimated positions; feed age ${age} s. Incomplete coverage.`;
        if (data.metadata.query_result_counts) {
            const c = data.metadata.query_result_counts;
            const outside = data.features.length - c.nes_in_region;
            status.textContent += ` | NebulaStream: ${c.nes_late} late, ${c.nes_in_region} in region (thick outline), ${outside} outside region, ${c.nes_late_in_region} late and in region.`;
        }
        if (data.metadata.state_counts) {
            status.textContent += ' | Trip states: ' + Object.entries(data.metadata.state_counts).map(([key, count]) => `${count} ${key}`).join(', ');
        }
        if (data.metadata.query_id) {
            status.textContent += ` | Continuous NES query: ${data.metadata.query_id} (LatestByKey).`;
        }
    } catch (error) { status.textContent = `Cannot load snapshot: ${error.message}`; }
}
async function poll() {
    await display(async () => {
        const response = await fetch('/latest.geojson', {cache: 'no-store'});
        if (!response.ok) throw new Error('Refresh unavailable; no current positions shown');
        return response.json();
    });
    setTimeout(poll, 2000);
}
poll();

async function loadSettings() {
    try {
        const res = await fetch('/settings', { cache: 'no-store' });
        if (!res.ok) return;
        const { region } = await res.json();
        if (region) {
            drawnRect = L.rectangle(
                [[region.south, region.west], [region.north, region.east]],
                { color: '#e67e22', weight: 2 }
            ).addTo(map);
        }
    } catch (err) {
        console.error('Could not load settings:', err);
    }
}
loadSettings();