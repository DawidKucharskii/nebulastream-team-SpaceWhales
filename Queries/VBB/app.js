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

// ── Translations ──
let T = {};
let lang = null;
try { lang = localStorage.getItem('lang'); } catch {}
if (lang !== 'de' && lang !== 'en') lang = navigator.language.startsWith('de') ? 'de' : 'en';

async function loadTranslations() {
    const [en, de] = await Promise.all(['en', 'de'].map(async l => {
        const res = await fetch(`/i18n/${l}.json`, { cache: 'no-store' });
        if (!res.ok) throw new Error(`/i18n/${l}.json: ${res.status}`);
        return res.json();
    }));
    T = { en, de };
}

// t('summary', {n: 12, age: 5}) → "12 estimated positions; feed age 5 s. …"
function t(key, params = {}) {
    const text = T[lang]?.[key] ?? T.en?.[key] ?? key;
    return text.replace(/\{(\w+)\}/g, (_, k) => params[k] ?? `{${k}}`);
}

const langBtn = document.getElementById('lang-toggle');

function applyLanguage() {
    document.documentElement.lang = lang;
    document.title = t('title');
    document.querySelectorAll('[data-i18n]').forEach(el => el.textContent = t(el.dataset.i18n));
    langBtn.textContent = t('otherLang');
    langBtn.title = t('switchLang');
    const drawBtn = document.querySelector('.draw-btn');
    if (drawBtn) drawBtn.title = t('drawRegion');
    applyTheme(theme);   // so the theme button's tooltip switches language too
}

langBtn.onclick = () => {
    lang = lang === 'de' ? 'en' : 'de';
    try { localStorage.setItem('lang', lang); } catch {}
    applyLanguage();
};

let drawMode = false, drawStart = null, drawnRect = null;

const themeBtn = document.getElementById('theme-toggle');

function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    /* Emojis are from https://emojipedia.org/sun and https://emojipedia.org/crescent-moon*/
    themeBtn.textContent = theme === 'dark' ? '☀️' : '🌙';
    themeBtn.title = theme === 'dark' ? t('themeToLight') : t('themeToDark');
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

map.on('mousedown', e => {
    if (!drawMode) return;
    drawStart = e.latlng;
    if (drawnRect) map.removeLayer(drawnRect);
    drawnRect = L.rectangle([drawStart, drawStart], { color: '#11796d', weight: 2 }).addTo(map);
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
        if (!data.metadata.query_result_counts) throw new Error(t('missingNes'));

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
        }).addTo(map).bindTooltip(t('nesRegion'));

        const age = Math.round(Date.now() / 1000 - data.metadata.feed_timestamp);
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
    } catch (error) { status.textContent = t('cannotLoad', { msg: error.message }); }
}
async function init() {
    try {
        await loadTranslations();
    } catch (err) {
        console.error('Could not load translations:', err);   // the page still works, showing key names
    }
    applyLanguage();
    document.getElementById('status').textContent = t('noSnapshot');
    loadSettings();
    poll();
}
init();