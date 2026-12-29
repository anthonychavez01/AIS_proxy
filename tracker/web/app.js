"use strict";
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const day = iso => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const num = n => Math.round(n).toLocaleString("en-IN");
const count = (n, one) => `${num(n)} ${one}${n === 1 ? "" : "s"}`;
const ago = h => h < 1 ? `${Math.max(1, Math.round(h * 60))} minutes ago` : h < 48 ? `${Math.round(h)} hour${Math.round(h) === 1 ? "" : "s"} ago` : `${Math.round(h / 24)} days ago`;
const title = s => String(s || "").replace(/\s*\([^)]*\)/g, "").toLowerCase().replace(/(^|[\s/-])[a-z]/g, c => c.toUpperCase());
const HULL = "M0-8.5C2.6-4.5 4 1 4.2 7L0 4.9-4.2 7C-4 1-2.6-4.5 0-8.5Z";
const VIA = { suez: "through Suez", cape: "round the Cape" };
const NOTES = {
  shuttle: "This ship makes frequent short trips or serves several regions, so these containers may already be on another ship.",
  eta_placeholder: "The ETA in the file looks like a default date, so it was ignored. The estimate assumes 15 knots without stops.",
  eta_impossible: "No ship could arrive by the ETA in the file, so it was ignored. The estimate assumes 15 knots without stops.",
  slow: "The dates are very generous for this distance. The containers may be waiting at a port on the way.",
  sighting_old: "The ship was last seen before this trip began.",
  bad_dates: "The dates in the file are more than 150 days apart, so at least one of them is wrong.",
  unmapped: "One of the ports is inland or its code is not recognised, so no sea route can be drawn.",
  no_ship: "The file names no ship for this shipment.",
};

let data = { shipments: [], ships: [], carriers: [], lines: [] };
let byId = new Map(), shipByName = new Map(), colors = {}, markers = new Map();
let only = new Set(), chosen = null, before = null, ready = false;

/* ---------- Map ---------- */
const map = L.map("map", { zoomControl: false, minZoom: 3, maxZoom: 14, zoomSnap: 0.5, worldCopyJump: false,
  maxBounds: [[-72, -190], [82, 300]], maxBoundsViscosity: 0.8 }).setView([14, 66], 4);
map.attributionControl.setPrefix("Leaflet");
L.control.zoom({ position: "bottomright" }).addTo(map);
for (const [name, z] of [["land", 210], ["detail", 220], ["names", 230], ["route", 420]]) map.createPane(name).style.zIndex = z;
map.getPane("names").style.pointerEvents = map.getPane("route").style.pointerEvents = "none";
const routeLayer = L.layerGroup().addTo(map), landNames = L.layerGroup().addTo(map);

// Close in, the simple coastline is too coarse, so street-map detail takes over.
const streets = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { pane: "detail", minZoom: 8,
  attribution: "&copy; <a href='https://www.openstreetmap.org/copyright'>OpenStreetMap</a> contributors" }).addTo(map);

const shifted = by => c => L.latLng(c[1], c[0] + by);
Promise.all(["land", "countries"].map(f => fetch(`vendor/${f}.json`).then(r => r.json()))).then(([land, countries]) => {
  for (const by of [-360, 0, 360]) {
    const renderer = L.canvas({ pane: "land", padding: 0.4 });
    L.geoJSON(land, { pane: "land", renderer, interactive: false, coordsToLatLng: shifted(by), attribution: by ? "" : "Natural Earth",
      style: { color: "#9db3a5", weight: 0.8, fillColor: "#f3f1e7", fillOpacity: 1 } }).addTo(map);
    L.geoJSON({ type: "MultiLineString", coordinates: countries.borders }, { pane: "land", renderer, interactive: false,
      coordsToLatLng: shifted(by), style: { color: "#cfcdbd", weight: 0.8 } }).addTo(map);
  }
  const label = () => {
    landNames.clearLayers();
    const z = map.getZoom(), view = map.getBounds().pad(0.1);
    if (z >= 8) return;
    const least = z < 4 ? 250 : z < 5 ? 90 : z < 6 ? 25 : 5;
    for (const [name, lat, lon, area] of countries.names) {
      if (area < least) break;
      if (view.contains([lat, lon])) L.marker([lat, lon], { pane: "names", interactive: false, keyboard: false,
        icon: L.divIcon({ className: "land-name", html: `<span>${esc(name.replace("United States of America", "United States"))}</span>` }) }).addTo(landNames);
    }
  };
  map.on("moveend", label); label();
});

function sizeShips() {
  const z = map.getZoom();
  map.getContainer().style.setProperty("--ship", `${z < 4 ? 9 : z < 5 ? 11 : z < 6.5 ? 13 : z < 9 ? 16 : 20}px`);
}
map.on("zoomend", sizeShips); sizeShips();

/* ---------- Ships ---------- */
function icon(s) {
  const color = colors[s.line], ring = s.basis === "seen" || s.basis === "projected" ? `<circle class="ring"/>` : "";
  const body = s.moving ? `<path class="body" d="${HULL}" transform="rotate(${s.course})" fill="${color}"/>` : `<circle class="body" r="4.6" fill="${color}"/>`;
  return L.divIcon({ className: `ship${chosen && chosen.ship === s.name ? " on" : ""}`, iconSize: [22, 22], iconAnchor: [11 - s.dx, 11 - s.dy], html: `<svg viewBox="-9 -9 18 18" aria-hidden="true">${ring}${body}</svg>` });
}

// Estimated ships at one spot, such as a port, are fanned out so each can be clicked.
function fan() {
  const spots = new Map();
  for (const s of data.ships) {
    s.dx = s.dy = 0;
    if (s.lat == null || s.basis !== "schedule") continue;
    const key = `${s.lat.toFixed(1)},${s.lon.toFixed(1)}`, i = spots.get(key) || 0;
    spots.set(key, i + 1);
    s.dx = Math.round(8 * Math.sqrt(i) * Math.cos(i * 2.4)); s.dy = Math.round(8 * Math.sqrt(i) * Math.sin(i * 2.4));
  }
}

function drawShips() {
  const keep = new Set();
  for (const s of data.ships) {
    if (s.lat == null || (only.size && !only.has(s.line) && !(chosen && chosen.ship === s.name))) continue;
    keep.add(s.name);
    let m = markers.get(s.name);
    if (!m) {
      m = L.marker([s.lat, s.lon], { icon: icon(s), keyboard: false, riseOnHover: true })
        .bindTooltip("", { direction: "top", offset: [0, -8] }).on("click", () => pickShip(s.name)).addTo(map);
      markers.set(s.name, m);
    }
    m.setLatLng([s.lat, s.lon]).setIcon(icon(s)).setZIndexOffset(chosen && chosen.ship === s.name ? 2000 : s.basis === "schedule" ? 0 : 1000);
    m.setTooltipContent(`<b>${esc(s.name)}</b><br>${esc(lineName(s.line))}, ${s.basis === "schedule" ? "estimated" : "seen " + ago(s.age_h)}`);
  }
  for (const [name, m] of markers) if (!keep.has(name)) { m.remove(); markers.delete(name); }
  map.getContainer().classList.toggle("dimmed", !!chosen);
}

const lineName = id => (data.carriers.find(c => c.id === id) || {}).name || "";
function drawKey() {
  $("lines").innerHTML = data.carriers.map(c => {
    const n = data.ships.filter(s => s.line === c.id).length;
    return `<li><button data-line="${c.id}" aria-pressed="${!only.size || only.has(c.id)}"><i style="background:${c.color}"></i>${esc(c.name)}<span class="n">${count(n, "ship")}</span></button></li>`;
  }).join("");
  $("all").hidden = !only.size;
}
$("lines").onclick = e => {
  const b = e.target.closest("button"); if (!b) return;
  const id = b.dataset.line;
  only.has(id) ? only.delete(id) : only.add(id);
  if (only.size === data.carriers.length) only.clear();
  if (chosen && chosen.ship && only.size && !only.has(shipByName.get(chosen.ship).line)) close();
  drawKey(); drawShips();
  $("lines").querySelector(`[data-line="${id}"]`).focus();
};
$("all").onclick = () => { only.clear(); drawKey(); drawShips(); };

/* ---------- Choosing a ship or a shipment ---------- */
function pickShip(name, trip) {
  const s = shipByName.get(name);
  open({ ship: name, trip: trip ?? (s.basis === "schedule" ? s.main : null) });
}
function pickShipment(id) {
  const t = byId.get(String(id));
  t.vessel && shipByName.has(t.vessel) && t.status === "at_sea" ? pickShip(t.vessel, t.id) : open({ ship: null, trip: t.id });
}
function open(what, move = true) {
  if (!chosen && move) before = { center: map.getCenter(), zoom: map.getZoom() };
  chosen = what;
  drawShips(); drawPanel(); drawRoute(move);
  if (move) $("panel").querySelector("h2").focus({ preventScroll: true });
}
function close() {
  chosen = null; routeLayer.clearLayers(); $("panel").hidden = true; drawShips();
  if (before) map.flyTo(before.center, before.zoom, { duration: 0.5 });
  before = null;
}
map.on("dragstart", () => { before = null; });          // they have moved on: do not pull them back
map.on("click", () => chosen && close());
document.addEventListener("keydown", e => { if (e.key === "Escape" && chosen && $("results").hidden) { close(); $("q").focus(); } });

function port(at, name) {
  L.circleMarker(at, { pane: "route", radius: 4, color: "#10252e", weight: 2, fillColor: "#fff", fillOpacity: 1 }).addTo(routeLayer);
  if (name) L.marker(at, { pane: "route", interactive: false, keyboard: false, icon: L.divIcon({ className: "port-name", html: `<span>${esc(name)}</span>` }) }).addTo(routeLayer);
}
function split(points, share) {
  const d = [0]; for (let i = 1; i < points.length; i++) d.push(d[i - 1] + map.options.crs.distance(L.latLng(points[i - 1]), L.latLng(points[i])));
  const goal = d[d.length - 1] * share, i = Math.max(1, d.findIndex(x => x >= goal)), t = d[i] - d[i - 1] ? (goal - d[i - 1]) / (d[i] - d[i - 1]) : 0;
  const at = [0, 1].map(k => points[i - 1][k] + t * (points[i][k] - points[i - 1][k]));
  return [[...points.slice(0, i), at], [at, ...points.slice(i)]];
}
function drawRoute(move) {
  routeLayer.clearLayers();
  const s = chosen.ship && shipByName.get(chosen.ship), t = chosen.trip != null && byId.get(String(chosen.trip));
  const color = s ? colors[s.line] : colors[t.line_id] || "#10252e", all = [];
  const stroke = (pts, o) => { L.polyline(pts, { pane: "route", interactive: false, color, weight: 2.5, ...o }).addTo(routeLayer); all.push(...pts); };
  if (t && t.line != null) {
    const pts = data.lines[t.line];
    // With a real sighting elsewhere, the planned trip is only a plan.
    if (s && s.basis !== "schedule") stroke(pts, { dashArray: "2 7", opacity: 0.75 });
    else { const [done, left] = split(pts, t.done); stroke(done, {}); stroke(left, { dashArray: "2 7" }); }
    port(pts[0], title(t.pol_name)); port(pts[pts.length - 1], title(t.pod_name));
    if (chosen.other && t.other) stroke(data.lines[t.other.line], { color: "#4b626c", weight: 1.8, dashArray: "2 7" });
  }
  if (s) all.push([s.lat, s.lon]);
  if (s && !t && s.ahead != null) {
    const pts = data.lines[s.ahead]; stroke(pts, { dashArray: "2 7" });
    if (s.basis === "projected") port(s.seen_at, "Last seen");
    port(pts[pts.length - 1], s.destination || "Next port");
  }
  if (!move || !all.length) return;
  const narrow = innerWidth <= 720;
  map.flyToBounds(L.latLngBounds(all), { paddingTopLeft: [narrow ? 30 : 290, narrow ? 120 : 40], paddingBottomRight: narrow ? [30, innerHeight * 0.46 + 20] : [370, 50],
    maxZoom: Math.max(5, Math.min(map.getZoom(), 7)), duration: 0.6 });
}

function howKnown(s, t) {
  const range = n => `Probably within ${num(Math.round(n * 1.852 / 10) * 10)} km either way.`;
  if (s && s.basis !== "schedule") {
    const seen = `Seen by coastal AIS ${ago(s.age_h)}`;
    if (!s.moving && s.basis === "projected") return [seen, "It was stopped, or should have reached its next port by now, so there is no onward route to draw. Choose a shipment below to see its planned route."];
    return s.basis === "seen" ? [seen, `Shown where it was seen.${s.ahead == null ? " Choose a shipment below to see its planned route." : ""}`] : [seen, `Moved on from there at a steady speed. ${range(s.spread_nm)}`];
  }
  if (t.status === "planned") return ["Not left yet", `Planned to leave on ${day(t.start)}.`];
  if (t.status === "due") return ["ETA has passed", "The file records no arrival."];
  if (t.lat == null) return ["Not on the map", NOTES[t.notes.find(n => NOTES[n])] || ""];
  return ["Estimated from dates only", `This ship has not been seen by AIS. ${range(t.spread_nm)}`];
}

function drawPanel() {
  const s = chosen.ship && shipByName.get(chosen.ship), t = chosen.trip != null && byId.get(String(chosen.trip));
  const [head, text] = howKnown(s, t), trips = s ? s.trips.map(id => byId.get(String(id))).sort((a, b) => b.start < a.start ? -1 : 1) : [];
  const away = s && s.basis !== "schedule" && !(t ? s.on_trip.includes(t.id) : s.on_trip.length);
  const facts = t ? [["From", title(t.pol_name)], ["To", title(t.pod_name)], [t.start_actual ? "Left" : "Planned to leave", day(t.start)],
    [t.confirmed ? "ETA, updated" : "ETA in file", day(t.eta)], ["At 15 knots", t.own_eta && day(t.own_eta)],
    ["Distance", t.length_nm && `${num(t.length_nm)} nautical miles${VIA[t.path] ? " " + VIA[t.path] : ""}`], ["Voyage", t.voyage], s ? [] : ["Carrier", t.carrier]]
    : [["Heading for", s.destination], ["Its own ETA", s.eta && day(s.eta)], ["MMSI", s.mmsi]];
  const notes = t && t.lat != null ? t.notes.filter(n => NOTES[n]).map(n => esc(NOTES[n])) : [];
  if (t && t.other) notes.push(`The dates also fit a trip ${VIA[t.other.path]}. <button class="link" id="other">${chosen.other ? "Hide that route" : "Show that route"}</button>`);
  $("panel").innerHTML = `<div class="top">${s ? `<i style="background:${colors[s.line]}"></i>` : ""}<h2 tabindex="-1">${esc(s ? s.name : t.vessel || "Ship not named")}</h2>
      <button class="close" aria-label="Close"><svg viewBox="0 0 16 16"><path d="M3 3l10 10M13 3 3 13"/></svg></button></div>
    ${s ? `<div class="sub">Booked with ${esc(lineName(s.line))}</div>` : ""}
    <div class="how"><b>${esc(head)}</b>${esc(text)}</div>
    ${away ? `<div class="how warn"><b>Your containers have probably left this ship</b>It was seen on a different trip from the one in the file.</div>` : ""}
    <dl>${facts.filter(f => f[1]).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    ${notes.length ? `<ul class="notes">${notes.map(n => `<li>${n}</li>`).join("")}</ul>` : ""}
    ${trips.length ? `<h3>${trips.length === 1 ? "Shipment" : `${trips.length} shipments`} on this ship in the file</h3><ul class="trips">${trips.map(x => `<li><button data-trip="${esc(x.id)}" aria-pressed="${!!t && x.id === t.id}">
      <span>${esc(title(x.pol_name))} to ${esc(title(x.pod_name))}<br><span class="sub">${x.start_actual ? "Left" : "Planned"} ${day(x.start)}</span></span><span class="n">${count(x.containers.length, "container")}</span></button></li>`).join("")}</ul>` : ""}
    ${t ? `<h3>${count(t.containers.length, "container")}</h3><div class="boxes">${t.containers.map(esc).join("<br>")}</div>` : ""}`;
  $("panel").hidden = false;
  $("panel").querySelector(".close").onclick = close;
  if ($("other")) $("other").onclick = () => { chosen.other = !chosen.other; drawPanel(); drawRoute(chosen.other); $("other").focus(); };
  $("panel").querySelectorAll("[data-trip]").forEach(b => b.onclick = () => {
    const same = t && String(t.id) === b.dataset.trip && s.basis !== "schedule";
    chosen = { ship: s.name, trip: same ? null : b.dataset.trip };
    const y = $("panel").scrollTop; drawPanel(); drawRoute(true); $("panel").scrollTop = y;
    $("panel").querySelector(`[data-trip="${b.dataset.trip}"]`).focus({ preventScroll: true });
  });
}

/* ---------- Search ---------- */
let hits = [], at = -1;
function search() {
  const words = $("q").value.toLowerCase().split(/\s+/).filter(Boolean);
  at = -1; hits = [];
  if (words.length) {
    const all = x => words.every(w => x.includes(w));
    for (const s of data.ships) if (all(s.name.toLowerCase())) hits.push({ name: s.name, sub: `${lineName(s.line)}, ${count(s.boxes, "container")}`, go: () => pickShip(s.name) });
    for (const t of [...data.shipments].sort((a, b) => shipByName.has(b.vessel) - shipByName.has(a.vessel))) {
      if (hits.length > 40) break;
      if (!all(t.text) || (t.vessel && shipByName.has(t.vessel) && all(t.vessel.toLowerCase()))) continue;
      const box = t.containers.find(c => words.some(w => c.toLowerCase().includes(w)));
      hits.push({ name: box || `${title(t.pol_name)} to ${title(t.pod_name)}`, sub: `${t.vessel || "Ship not named"}${box ? `, ${title(t.pol_name)} to ${title(t.pod_name)}` : ""}`, go: () => pickShipment(t.id) });
    }
  }
  $("results").innerHTML = hits.map((h, i) => `<li role="option" id="r${i}" data-i="${i}" aria-selected="false"><b>${esc(h.name)}</b><span>${esc(h.sub)}</span></li>`).join("")
    || `<li class="none">No ship, container or port matches. Check the spelling, or try part of the number.</li>`;
  showResults(words.length > 0);
  if (hits.length) mark(0);
}
function showResults(on) { $("results").hidden = !on; $("q").setAttribute("aria-expanded", on); if (!on) $("q").removeAttribute("aria-activedescendant"); }
function mark(i) {
  const li = $("results").children;
  if (li[at]) li[at].setAttribute("aria-selected", "false");
  at = (i + hits.length) % hits.length;
  li[at].setAttribute("aria-selected", "true"); li[at].scrollIntoView({ block: "nearest" });
  $("q").setAttribute("aria-activedescendant", `r${at}`);
}
const take = i => { showResults(false); hits[i].go(); };
$("q").oninput = search;
$("q").onfocus = () => $("q").value && search();
$("q").onblur = () => setTimeout(showResults, 120, false);
$("q").onkeydown = e => {
  if ($("results").hidden || !hits.length) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); mark(at + (e.key === "ArrowDown" ? 1 : -1)); }
  if (e.key === "Enter") { e.preventDefault(); take(at); }
  if (e.key === "Escape") { e.stopPropagation(); showResults(false); }
};
$("results").onmousedown = e => { const li = e.target.closest("[data-i]"); if (li) { e.preventDefault(); take(+li.dataset.i); } };

/* ---------- Loading ---------- */
async function load() {
  try {
    const reply = await fetch("api/state"), body = await reply.json();
    if (!reply.ok) throw new Error(body.error);
    data = body;
    byId = new Map(data.shipments.map(t => [String(t.id), t]));
    shipByName = new Map(data.ships.map(s => [s.name, s]));
    colors = Object.fromEntries(data.carriers.map(c => [c.id, c.color]));
    for (const t of data.shipments) t.text = [t.vessel, t.voyage, t.carrier, t.pol, t.pol_name, t.pod, t.pod_name, ...t.containers].join(" ").toLowerCase();
    if (chosen && ((chosen.ship && !shipByName.has(chosen.ship)) || (chosen.trip != null && !byId.has(String(chosen.trip))))) { before = null; close(); }
    fan(); drawKey(); drawShips();
    if (chosen) { drawPanel(); drawRoute(false); }
    const seen = data.ships.filter(s => s.basis !== "schedule").length;
    $("status").className = data.problems.length ? "bad" : "";
    $("status").textContent = `${count(data.ships.length, "ship")}. ${seen ? `${num(seen)} seen by AIS, the rest estimated from dates.` : "All estimated from dates: none seen by AIS yet."}`
      + (data.problems.length ? ` ${data.problems.join(". ")}.` : "");
    ready = true;
  } catch (err) {
    $("status").className = "bad";
    $("status").textContent = ready ? "The app has stopped answering. Start app.py again to update positions." : `The map data could not load: ${err.message}`;
  }
}
load(); setInterval(load, 5 * 60 * 1000);
