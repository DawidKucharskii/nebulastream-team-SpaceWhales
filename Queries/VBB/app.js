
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

//Functionality for the dashboard button
const dashButton = document.getElementById('dash-toggle');
let dashOpen = false;
try { dashOpen = localStorage.getItem('dash') === 'open'; } catch {}

function applyDash() {
    document.body.classList.toggle('dash-open', dashOpen);
    dashButton.setAttribute('aria-pressed', String(dashOpen));
    map.invalidateSize();
}
dashButton.onclick = () => {
    dashOpen = !dashOpen;
    try { localStorage.setItem('dash', dashOpen ? 'open' : 'closed'); } catch {}
    applyDash();
};
applyDash();

//format the delay in seconds into readable format
function formatDelay(s) {
    if (s == null) return '–';
    const sign = s < 0 ? '−' : '+';
    const a = Math.abs(Math.round(s));
    return a < 60 ? `${sign}${a} s` : `${sign}${Math.floor(a / 60)}:${String(a % 60).padStart(2, '0')} min`;
}

//sets color of the status dot in top bar
function setLive(state) {
    document.getElementById('live-dot').className = 'live-dot ' + state;
}

//functionality of the elements of the dashboard:
function updateDashboard(features) {
    //getting the different numbers:
    const inside = features.filter(f => f.properties.nes_in_region);
    const known  = inside.filter(f => f.properties.delay_s != null);
    const delays = known.map(f => f.properties.delay_s);
    const late   = inside.filter(f => f.properties.nes_late).length;
    const avg    = delays.length ? delays.reduce((a, b) => a + b, 0) / delays.length : null;
    const max    = delays.length ? Math.max(...delays) : null;

    document.getElementById('kpi-count').textContent = inside.length;
    document.getElementById('kpi-late').textContent  = late;
    document.getElementById('kpi-avg').textContent   = formatDelay(avg);
    document.getElementById('kpi-max').textContent   = formatDelay(max);

    // Delay bar: on time / late / unknown as shares of all vehicles inside
    const total = inside.length || 1;
    const shares = { 'on-time': known.length - late, 'late': late, 'unknown': inside.length - known.length };
    for (const [cls, n] of Object.entries(shares)) {
        document.querySelector(`#delay-bar .${cls}`).style.width = `${n / total * 100}%`;
    }

    //table per line
    const byLine = {};
    for (const f of inside) {
        const p = f.properties;
        const g = byLine[p.line] ??= { count: 0, late: 0, sum: 0, known: 0 };
        g.count++;
        if (p.nes_late) g.late++;
        if (p.delay_s != null) { g.sum += p.delay_s; g.known++; }
    }
    const rows = Object.entries(byLine).sort(([a], [b]) => a.localeCompare(b)).map(([line, g]) => {
        const tr = document.createElement('tr');
        for (const [text, cls] of [[line, ''], [g.count, 'num'], [g.late, 'num'],
            [formatDelay(g.known ? g.sum / g.known : null), 'num']]) {
            const td = document.createElement('td');
            td.textContent = text;
            if (cls) td.className = cls;
            tr.append(td);
        }
        return tr;
    });
    if (!rows.length) {
        const tr = document.createElement('tr'), td = document.createElement('td');
        td.colSpan = 4;
        td.textContent = t('dashEmpty');
        tr.append(td);
        rows.push(tr);
    }
    document.querySelector('#line-table tbody').replaceChildren(...rows);
}

// determining translations based on value (de/en)
let T = {};
let lang = null;
let statusIsPlaceholder = true;
try { lang = localStorage.getItem('lang'); } catch {}
if (lang !== 'de' && lang !== 'en') lang = navigator.language.startsWith('de') ? 'de' : 'en';

//loading the respective language json
async function loadTranslations() {
    const [en, de] = await Promise.all(['en', 'de'].map(async l => {
        const res = await fetch(`/i18n/${l}.json`, { cache: 'no-store' });
        if (!res.ok) throw new Error(`/i18n/${l}.json: ${res.status}`);
        return res.json();
    }));
    T = { en, de };
}

//function for translating
function t(key, params = {}) {
    const text = T[lang]?.[key] ?? T.en?.[key] ?? key;
    return text.replace(/\{(\w+)\}/g, (_, k) => params[k] ?? `{${k}}`);
}

//finding button in HTML
const langBtn = document.getElementById('lang-toggle');

// function for setting the current page into the language the user wants
function applyLanguage() {
    dashButton.title = t('dashToggle');
    document.documentElement.lang = lang;
    document.title = t('title');
    document.querySelectorAll('[data-i18n]').forEach(el => el.textContent = t(el.dataset.i18n));
    langBtn.textContent = t('otherLang');
    langBtn.title = t('switchLang');
    const drawBtn = document.querySelector('.draw-btn');
    if (statusIsPlaceholder) document.getElementById('status').textContent = t('noSnapshot');
    if (drawBtn) drawBtn.title = t('drawRegion');
    applyTheme(theme);
}

//functionality for clicking the language button
langBtn.onclick = () => {
    lang = lang === 'de' ? 'en' : 'de';
    try { localStorage.setItem('lang', lang); } catch {}
    applyLanguage();
};


let drawMode = false, drawStart = null, drawnRect = null;

//finding dark mode button
const themeBtn = document.getElementById('theme-toggle');

//applying the dark / light theme/mode onto the website
function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    /* Emojis are from https://emojipedia.org/sun and https://emojipedia.org/crescent-moon*/
    themeBtn.textContent = theme === 'dark' ? '☀️' : '🌙';
    themeBtn.title = theme === 'dark' ? t('themeToLight') : t('themeToDark');
}

//setting start-theme of the website
let theme = null;
try { theme = localStorage.getItem('theme'); } catch {}
if (!theme) theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
applyTheme(theme);

//functionality for clicking the dark-mode button:
themeBtn.onclick = () => {
    theme = theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('theme', theme); } catch {}
    applyTheme(theme);
};

//creating draw button and functionality for drawing
const DrawControl = L.Control.extend({
    onAdd() {
        const btn = L.DomUtil.create('button', 'draw-btn');
        btn.innerHTML = `<svg width="18" height="14" viewBox="0 0 18 14" aria-hidden="true">
                        <rect x="1" y="1" width="16" height="12" fill="none" stroke="currentColor" stroke-width="2"/>
                        </svg>`;
        btn.setAttribute('aria-label', t('drawRegion'));
        btn.title = t('drawRegion');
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

//functionality when clicking in the map
map.on('mousedown', e => {
    if (!drawMode) return;
    drawStart = e.latlng;
    if (drawnRect) map.removeLayer(drawnRect);
    drawnRect = L.rectangle([drawStart, drawStart], { color: '#11796d', weight: 2 }).addTo(map);
});

//functionality when moving the mouse while clicking
map.on('mousemove', e => {
    if (drawStart) drawnRect.setBounds([drawStart, e.latlng]);
});

//functionality when letting go of clicking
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

//main functionality; clears old drawings, loading data and checking it;
// drawing vehicles and updating live dots
let layer, region;
async function display(load) {
    const status = document.getElementById('status');
    if (layer) { map.removeLayer(layer); layer = null; }
    if (region) { map.removeLayer(region); region = null; }
    try {
        const data = await load();
        statusIsPlaceholder = false;
        if (!data.metadata.query_result_counts) throw new Error(t('missingNes'));

        const [west, east, south, north] = data.metadata.bbox;
        region = L.rectangle([[south, west], [north, east]], {
            color: '#2463eb', weight: 2, dashArray: '8 6', fillOpacity: 0.04
        }).addTo(map).bindTooltip(t('nesRegion'));
        region.bringToBack();
        layer = L.geoJSON(data, {
            pointToLayer: (feature, latlng) => L.circleMarker(latlng, {
                radius: 8, color: feature.properties.delay_s == null ? '#666' :
                    feature.properties.nes_late ? '#c62828' : '#16734b',
                fillOpacity: 0.8, weight: feature.properties.nes_in_region ? 5 : 2
            }),
            onEachFeature: (feature, marker) => {
                const p = feature.properties, popup = document.createElement('div');
                popup.textContent = t('popup', {
                    line: p.line, trip: p.trip_id, date: p.service_date, stop: p.next_stop,
                    delay: p.delay_s == null ? t('unknown') : `${p.delay_s} s`,
                    age: p.update_age_s
                });
                if ('nes_in_region' in p) popup.textContent += t('popupNes', {
                    where: p.nes_in_region ? t('inside') : t('outside'),
                    lateInRegion: p.nes_late_in_region
                });
                marker.bindPopup(popup);
            }
        }).addTo(map);

        const age = Math.round(Date.now() / 1000 - data.metadata.feed_timestamp);
        setLive(age > 300 || age < -60 ? 'stale' : 'live');
        updateDashboard(data.features);
        status.textContent = `${age > 300 || age < -60 ? t('stale') : t('live')}: ${new Date(data.metadata.feed_timestamp * 1000).toISOString()} — ${t('summary', { n: data.features.length, age })}`;
        if (data.metadata.query_result_counts) {
            const c = data.metadata.query_result_counts;
            const outside = data.features.length - c.nes_in_region;
            status.textContent += ' | ' + t('nes', { late: c.nes_late, inRegion: c.nes_in_region, outside, lateInRegion: c.nes_late_in_region });
        }
        if (data.metadata.state_counts) {
            status.textContent += ` | ${t('states')}: ` + Object.entries(data.metadata.state_counts).map(([key, count]) => `${count} ${key}`).join(', ');
        }
        if (data.metadata.query_id) {
            status.textContent += ' | ' + t('query', { id: data.metadata.query_id });
        }
    } catch (error) {
        setLive('error');
        statusIsPlaceholder = false;
        status.textContent = t('cannotLoad', { msg: error.message });
    }
}

//loading data from the /settings file
async function loadSettings() {
    try {
        const res = await fetch('/settings', { cache: 'no-store' });
        if (!res.ok) return;
        const { region: saved } = await res.json();
        if (saved) {
            if (drawnRect) map.removeLayer(drawnRect);
            drawnRect = L.rectangle(
                [[saved.south, saved.west], [saved.north, saved.east]],
                { color: '#11796d', weight: 2 }
            ).addTo(map);
        }
    } catch (err) {
        console.error('Could not load settings:', err);
    }
}

//fetching newest data from the server and letting diplay draw it
async function poll() {
    await display(async () => {
        const response = await fetch('/latest.geojson', { cache: 'no-store' });
        if (!response.ok) throw new Error(t('refreshDown'));
        return response.json();
    });
    setTimeout(poll, 2000);
}

//runs, when page loads and starts everything in the right order
async function init() {
    try {
        await loadTranslations();
    } catch (err) {
        console.error('Could not load translations:', err);
    }
    applyLanguage();
    loadSettings();
    poll();
}
init();