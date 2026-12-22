'use strict';
/* Shared by every ReadyRoute screen: live state, clock, map and small helpers. */
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const btn = (act, label, data = {}, cls = '') => `<button data-act="${act}" class="${cls}" ${Object.entries(data).map(([k,v]) => `data-${k}="${esc(v)}"`).join(' ')}>${label}</button>`;
const STATUS = {live:'Live offer', unknown:'Unknown', notready:'Not ready'};
const pill = s => `<span class="pill ${s}">${STATUS[s]}</span>`;
const MOVING = ['matched','asking','bypass'];

const RR = {
  s:null, at:0, offline:false, onchange:() => {}, ontick:() => {},
  now() { return this.s ? this.s.now + (performance.now() - this.at) / 1000 * this.s.speed : 0; },
  hm(t) { return new Date(t * 1000).toLocaleTimeString('en-GB', {hour:'2-digit', minute:'2-digit', timeZone:'Asia/Kolkata'}); },
  hosp(id) { return this.s.hospitals.find(h => h.id === id); },
  trip(id) { return this.s.trips.find(t => t.id === id); },
  mins(t) { return t.eta ? Math.max(0, Math.ceil((t.eta - this.now()) / 60)) : 0; },
  left(h, type, at = this.now()) {
    const o = h.offers[type]; if (!o || o.paused || o.expires <= at) return 0;
    const n = o.count - o.used; return Math.max(0, this.s.types[type].icu ? Math.min(n, h.icu - h.icuUsed) : n);
  },
  status(h, type, at) { const o = h.offers[type]; return o && o.paused ? 'notready' : this.left(h, type, at) > 0 ? 'live' : 'unknown'; },
  pos(t) {                                                   // where the ambulance is now, along its real route
    const r = t.route; if (!MOVING.includes(t.state) || !r.length) return {at:t.at, ahead:[]};
    const s = this.now() - t.start; let i = 1; while (i < r.length && r[i][2] <= s) i++;
    if (i >= r.length) return {at:r[r.length-1].slice(0,2), ahead:[]};
    const a = r[i-1], b = r[i], f = Math.max(0, (s - a[2]) / Math.max(b[2] - a[2], 1e-6)), at = [a[0]+(b[0]-a[0])*f, a[1]+(b[1]-a[1])*f];
    return {at, ahead:[at, ...r.slice(i).map(p => p.slice(0,2))]};
  },
  async send(method, url, body) {
    try {
      const r = await fetch(url, {method, headers:{'Content-Type':'application/json'}, body: body === undefined ? undefined : JSON.stringify(body)});
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : 'That did not work. Please check and try again.');
      await this.pull(); return j;
    } catch (e) { toast(e.message === 'Failed to fetch' ? 'No connection to ReadyRoute.' : e.message); return null; }
  },
  async pull() {
    if (this.offline) return;
    const r = await fetch('/api/state?v=' + (this.s ? this.s.v : 0));
    if (r.status === 200) { const j = await r.json(); if (!this.s || j.v >= this.s.v) { this.s = j; this.at = performance.now(); this.onchange(); } }
    document.body.classList.remove('down');
  },
  run() {
    const loop = async () => { try { await this.pull(); } catch { document.body.classList.add('down'); } setTimeout(loop, 400); };
    const tick = () => { if (this.s) this.ontick(); requestAnimationFrame(tick); };
    loop(); requestAnimationFrame(tick);
  },
};
let toastTimer;
function toast(m) {
  let t = $('toast'); if (!t) { t = document.createElement('div'); t.id = 'toast'; t.setAttribute('role','status'); document.body.append(t); }
  t.textContent = m; t.className = 'show'; clearTimeout(toastTimer); toastTimer = setTimeout(() => t.className = '', 3500);
}
function setHTML(el, h) {                                    // redraw only when changed, and keep keyboard focus
  if (el._h === h) return; el._h = h;
  const a = document.activeElement, inside = a && el.contains(a), key = inside && JSON.stringify(a.dataset), val = inside && 'value' in a && a.tagName === 'INPUT' ? a.value : null;
  el.innerHTML = h;
  if (inside) for (const e of el.querySelectorAll('button,input,select')) if (JSON.stringify(e.dataset) === key) { if (val !== null) e.value = val; e.focus(); break; }
}
function actions(map) {
  document.addEventListener('click', async e => {
    const b = e.target.closest('[data-act]'); if (!b || b.disabled) return;
    b.disabled = true; try { await map[b.dataset.act](b.dataset, b); } finally { b.disabled = false; }
  });
}

// ---------- real map (OpenStreetMap) ----------
function makeMap(id, opts = {}) {
  const m = L.map(id, {zoomControl:false, zoomSnap:.25, attributionControl:true, ...opts}).setView([19.06, 72.875], 12);
  m.attributionControl.setPrefix('');
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom:19, className:'tiles', attribution:'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'}).addTo(m);
  new ResizeObserver(() => m.invalidateSize({animate:false})).observe($(id));
  return m;
}
const hospIcon = (h, cls, text) => L.divIcon({className:'', iconSize:[32,32], iconAnchor:[16,16], html:`<div class="hm ${cls}"><b>${h.id}</b>${text ? `<span>${text}</span>` : ''}</div>`});
const ambIcon = window.L && L.divIcon({className:'', iconSize:[38,38], iconAnchor:[19,19], html:'<div class="amb"><svg viewBox="0 0 24 24" width="22" height="22"><path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z" fill="#16191d"/></svg></div>'});
