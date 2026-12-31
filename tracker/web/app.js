"use strict";
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const day = iso => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const num = n => Math.round(n).toLocaleString("en-IN");
const rough = n => num(n >= 1000 ? Math.round(n / 100) * 100 : Math.round(n / 10) * 10);
const count = (n, one) => `${num(n)} ${one}${n === 1 ? "" : "s"}`;
const ago = h => h < 1 ? `${Math.max(1, Math.round(h * 60))} minutes ago` : h < 48 ? `${Math.round(h)} hour${Math.round(h) === 1 ? "" : "s"} ago` : `${Math.round(h / 24)} days ago`;
const title = s => String(s || "").replace(/\s*\([^)]*\)/g, "").toLowerCase().replace(/(^|[\s/-])[a-z]/g, c => c.toUpperCase());
const HULL = "M0-8.5C2.6-4.5 4 1 4.2 7L0 4.9-4.2 7C-4 1-2.6-4.5 0-8.5Z";
const VIA = { suez: "through Suez", cape: "round the Cape" };
const NOTES = {
  shuttle: "This ship makes frequent short trips or serves several regions, so these containers may already be on another ship.",
  eta_placeholder: "The ETA in the file looks like a default date, so it was ignored.",
  eta_impossible: "No ship could arrive by the ETA in the file, so it was ignored.",
  slow: "The dates are very generous for this distance. The containers may be waiting at a port on the way.",
  sighting_old: "The ship was last seen before this trip began.",
  bad_dates: "The dates in the file are more than 150 days apart, so at least one of them is wrong.",
  unmapped: "One of the ports is inland or its code is not recognised, so no sea route can be drawn.",
  no_ship: "The file names no ship for this shipment.",
};

let data = { shipments: [], ships: [], carriers: [], lines: [] };
let byId = new Map(), shipByName = new Map(), colors = {}, markers = new Map();
let only = new Set(), chosen = null, before = null, ready = false, view = null, queue = false;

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
  // Hollow: the ship is there, but our containers probably are not.
  const paint = s.left ? `class="body hollow" style="stroke:${color}"` : `class="body" fill="${color}"`;
  const body = s.moving ? `<path ${paint} d="${HULL}" transform="rotate(${s.course})"/>` : `<circle ${paint} r="4.6"/>`;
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
  chosen = what; view = null; queue = false; drawViews();
  drawShips(); drawPanel(); drawRoute(move);
  if (move) $("panel").querySelector("h2").focus({ preventScroll: true });
}
function close() {
  chosen = null; view = null; queue = false; drawViews(); routeLayer.clearLayers(); $("panel").hidden = true; drawShips();
  if (before) map.flyTo(before.center, before.zoom, { duration: 0.5 });
  before = null;
}
map.on("dragstart", () => { before = null; });          // they have moved on: do not pull them back
map.on("click", () => chosen && !$("panel").querySelector("form") && close());   // never lose a half-filled form
document.addEventListener("keydown", e => { if (e.key === "Escape" && (chosen || view) && $("results").hidden) { close(); $("q").focus(); } });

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
    if (t.reach && t.band && !(s && s.basis !== "schedule")) L.polyline(t.band, { pane: "route", interactive: false, color, weight: 13, opacity: 0.22, lineCap: "butt" }).addTo(routeLayer);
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
  const km = nm => num(Math.round(nm * 1.852 / 10) * 10);
  const range = n => `Probably within ${num(Math.round(n * 1.852 / 10) * 10)} km either way.`;
  if (s && s.basis !== "schedule") {
    const seen = `Seen by coastal AIS ${ago(s.age_h)}`;
    if (!s.moving && s.basis === "projected") return [seen, "It was stopped, or should have reached its next port by now, so there is no onward route to draw. Choose a shipment below to see its planned route."];
    return s.basis === "seen" ? [seen, `Shown where it was seen.${s.ahead == null ? " Choose a shipment below to see its planned route." : ""}`] : [seen, `Moved on from there at a steady speed. ${range(s.spread_nm)}`];
  }
  if (t.status === "waiting") return ["Still in India", `Not left when checked on ${day(t.checked)}. It was planned to leave on ${day(t.planned)}.`];
  if (t.status === "planned") return ["Not left yet", `Planned to leave on ${day(t.start)}.`];
  if (t.status === "due" && t.learned) return ["Probably arrived", "Past trips on this route were nearly always finished by now. The file records no arrival."];
  if (t.status === "due") return ["ETA has passed", "The file records no arrival."];
  if (t.lat == null) return ["Not on the map", NOTES[t.notes.find(n => NOTES[n])] || ""];
  if (t.confirmed) return [`Updated from the shipping line${t.updated ? " on " + day(t.updated) : ""}`, `Placed from the dates you entered. ${range(t.spread_nm)}`];
  if (t.reach) {
    const known = t.learned.trips ? `your ${num(t.learned.trips)} past ${t.learned.trips === 1 ? "trip" : "trips"} on this route` : "past trips on similar routes";
    return ["Estimated from past trips", `Going by ${known}, it takes ${t.learned.low} to ${t.learned.high} days. It is probably ${km(t.reach[0])} to ${km(t.reach[1])} km along the ${km(t.length_nm)} km route, shown as the pale band.${t.doubt ? " The containers have probably changed ship." : ""}`];
  }
  return ["Estimated from dates only", t.doubt ? "The containers have probably changed ship, so this could be far off." : `This ship has not been seen by AIS. ${range(t.spread_nm)}`];
}

function drawPanel() {
  const s = chosen.ship && shipByName.get(chosen.ship), t = chosen.trip != null && byId.get(String(chosen.trip));
  const [head, text] = howKnown(s, t), trips = s ? s.trips.map(id => byId.get(String(id))).sort((a, b) => b.start < a.start ? -1 : 1) : [];
  const away = s && s.basis !== "schedule" && !(t ? s.on_trip.includes(t.id) : s.on_trip.length);
  const facts = t ? [["From", title(t.pol_name)], [t.final && t.final !== t.pod_name ? "Next port" : "To", title(t.pod_name)], ["Going to", t.final && t.final !== t.pod_name && title(t.final)], [t.left_checked ? "Left, checked" : t.start_actual ? "Left" : "Planned to leave", day(t.start)],
    [t.confirmed ? "ETA, updated" : "ETA in file", day(t.eta)], [t.learned ? "Likely arrival" : "At 15 knots", t.own_eta && day(t.own_eta)],
    ["Distance", t.length_nm && `${num(t.length_nm)} nautical miles${VIA[t.path] ? " " + VIA[t.path] : ""}`], ["Voyage", t.voyage], ["Master BL", t.mbl.join(", ")], s ? [] : ["Carrier", t.carrier]]
    : [["Heading for", s.destination], ["Its own ETA", s.eta && day(s.eta)], ["MMSI", s.mmsi]];
  const notes = t && t.lat != null ? t.notes.filter(n => NOTES[n]).map(n => esc(NOTES[n])) : [];
  if (t && t.other) notes.push(`The dates also fit a trip ${VIA[t.other.path]}. <button class="link" id="other">${chosen.other ? "Hide that route" : "Show that route"}</button>`);
  $("panel").innerHTML = `<div class="top">${s ? `<i style="background:${colors[s.line]}"></i>` : ""}<h2 tabindex="-1">${esc(s ? s.name : t.vessel || "Ship not named")}</h2>
      <button class="close" aria-label="Close"><svg viewBox="0 0 16 16"><path d="M3 3l10 10M13 3 3 13"/></svg></button></div>
    ${s ? `<div class="sub">Booked with ${esc(lineName(s.line))}</div>` : ""}
    <div class="how"><b>${esc(head)}</b>${esc(text)}</div>
    ${away ? `<div class="how warn"><b>Your containers have probably left this ship</b>It was seen on a different trip from the one in the file.</div>` : ""}
    <dl>${facts.filter(f => f[1]).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    ${t && t.status === "at_sea" ? `<div class="act"><button class="btn ${t.confirmed ? "" : "main"}" id="edit">${t.confirmed ? "Change the update" : "Update from the shipping line"}</button>${t.confirmed ? `<button class="btn" id="undo">Undo update</button>` : ""}</div>` : ""}
    ${t && t.checked && !t.confirmed ? `<div class="act"><button class="btn" id="uncheck">Undo departure check</button></div>` : ""}
    ${notes.length ? `<ul class="notes">${notes.map(n => `<li>${n}</li>`).join("")}</ul>` : ""}
    ${trips.length ? `<h3>${trips.length === 1 ? "Shipment" : `${trips.length} shipments`} on this ship in the file</h3><ul class="trips">${trips.map(x => `<li><button data-trip="${esc(x.id)}" aria-pressed="${!!t && x.id === t.id}">
      <span>${esc(title(x.pol_name))} to ${esc(title(x.pod_name))}<br><span class="sub">${x.start_actual ? "Left" : "Planned"} ${day(x.start)}</span></span><span class="n">${count(x.containers.length, "container")}</span></button></li>`).join("")}</ul>` : ""}
    ${t ? `<h3>${count(t.containers.length, "container")}</h3><div class="boxes">${t.containers.map(esc).join("<br>")}</div>` : ""}`;
  $("panel").hidden = false;
  $("panel").querySelector(".close").onclick = close;
  if ($("edit")) $("edit").onclick = () => editForm(t);
  if ($("undo")) $("undo").onclick = async () => {
    $("undo").disabled = true;
    const r = await send("api/update/remove", { containers: t.containers });
    if (r.error) { $("undo").disabled = false; return fail(r.error); }
    await load(); showBox(t.containers[0]);
  };
  if ($("uncheck")) $("uncheck").onclick = async () => {
    $("uncheck").disabled = true;
    const r = await send("api/departures/remove", { containers: t.containers });
    if (r.error) { $("uncheck").disabled = false; return fail(r.error); }
    await load(); showBox(t.containers[0]);
  };
  if ($("other")) $("other").onclick = () => { chosen.other = !chosen.other; drawPanel(); drawRoute(chosen.other); $("other").focus(); };
  $("panel").querySelectorAll("[data-trip]").forEach(b => b.onclick = () => {
    const same = t && String(t.id) === b.dataset.trip && s.basis !== "schedule";
    chosen = { ship: s.name, trip: same ? null : b.dataset.trip };
    const y = $("panel").scrollTop; drawPanel(); drawRoute(true); $("panel").scrollTop = y;
    $("panel").querySelector(`[data-trip="${b.dataset.trip}"]`).focus({ preventScroll: true });
  });
}

/* ---------- Updating a shipment ---------- */
const CLOSE = `<button class="close" aria-label="Close"><svg viewBox="0 0 16 16"><path d="M3 3l10 10M13 3 3 13"/></svg></button>`;
async function send(path, body) {
  try {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return await r.json();
  } catch { return { error: "The app did not answer. Check that app.py is still running, then try again." }; }
}
function fail(text) {
  let box = $("panel").querySelector(".error");
  if (!box) {
    box = document.createElement("p"); box.className = "error"; box.setAttribute("role", "alert");
    ($("panel").querySelector("form > .act") || $("panel").querySelector(".act")).before(box);
  }
  box.textContent = text; box.scrollIntoView({ block: "nearest" });
}
function showBox(box) { const t = data.shipments.find(x => x.containers.includes(box)); t ? pickShipment(t.id) : close(); }
const portText = (code, name) => `${code} ${title(name)}`;

function editForm(t) {
  const c = t.containers, track = t.track, left = t.confirmed && t.start_actual;
  const eta = t.confirmed || !t.notes.some(n => n.startsWith("eta_")) ? t.eta.slice(0, 10) : "";
  $("panel").innerHTML = `<div class="top"><h2 tabindex="-1">Update ${count(c.length, "container")}</h2>${CLOSE}</div>
    <div class="sub">${esc(title(t.pol_name))} to ${esc(title(t.final || t.pod_name))}</div>
    <div class="how"><b>1. Look it up</b>${track
      ? `Copy ${esc(c[0])} and paste it on the ${esc(track.name)} site.${track.guess ? " The file does not name the line, but this one owns the container." : ""}
         <div class="act"><a class="btn" id="look" href="${esc(track.url)}" target="_blank" rel="noopener">Copy number and open ${esc(track.name)}</a></div>`
      : `Search for ${esc(c[0])} on the shipping line's own site. The file does not say which line it is.`}</div>
    <form novalidate><div class="how"><b>2. Type what it says</b>
      <label>Ship it is on now<input name="vessel" value="${esc(t.confirmed || !t.doubt ? t.vessel : "")}" autocomplete="off" spellcheck="false"></label>
      <label>Next port<input name="next_port" list="ports" value="${esc(portText(t.pod, t.pod_name))}" autocomplete="off"></label>
        <label>ETA there<input name="eta" type="date" value="${eta}"></label>
      <label>Left port <small>if it changed ship</small><input name="from_port" list="ports" value="${esc(left ? portText(t.pol, t.pol_name) : "")}" autocomplete="off"></label>
        <label>Left on<input name="departed" type="date" value="${left ? t.start.slice(0, 10) : ""}"></label></div>
      ${c.length > 1 ? `<details><summary>Applies to all ${c.length} containers. Choose some instead</summary>${c.map(b => `<label class="pick"><input type="checkbox" name="box" value="${esc(b)}" checked>${esc(b)}</label>`).join("")}</details>` : ""}
      <div class="act"><button class="btn main">Save update</button><button class="btn" type="button" id="cancel">Cancel</button></div></form>`;
  const form = $("panel").querySelector("form");
  if (track) $("look").onclick = () => {
    navigator.clipboard.writeText(c[0]).then(() => { $("look").textContent = `Copied ${c[0]}`; }, () => { $("look").textContent = `Could not copy. The number is ${c[0]}`; });
  };
  $("panel").querySelector(".close").onclick = close;
  $("cancel").onclick = () => queue ? showView("todo") : pickShipment(t.id);
  $("panel").scrollTop = 0; $("panel").querySelector("h2").focus({ preventScroll: true });
  form.onsubmit = async e => {
    e.preventDefault();
    const f = new FormData(form), button = form.querySelector(".main"), wasQueue = queue;
    const body = { containers: c.length > 1 ? f.getAll("box") : c };
    for (const k of ["vessel", "next_port", "eta", "from_port", "departed"]) body[k] = f.get(k);
    button.disabled = true; button.textContent = "Saving";
    const r = await send("api/update", body);
    button.disabled = false; button.textContent = "Save update";
    if (r.error) return fail(r.error);
    await load(); showBox(r.containers[0]); queue = wasQueue;
    const next = queue && todo()[0], done = document.createElement("div");
    done.className = "how ok"; done.setAttribute("role", "status");
    done.innerHTML = `<b>Update saved</b>${next ? `<button class="link">Next one to update</button>` : ""}`;
    $("panel").querySelector(".how").before(done);
    if (next) done.querySelector("button").onclick = () => editNext(next);
  };
}
function editNext(t) { open({ ship: shipByName.has(t.vessel) ? t.vessel : null, trip: t.id }); queue = true; editForm(t); }

/* ---------- Has it left India? ---------- */
const BATCH = 10;
const toCheck = () => data.shipments.filter(t => t.check).sort((a, b) => b.containers.length - a.containers.length || (a.start < b.start ? -1 : 1));
function leftHtml() {
  const list = toCheck(), now = list.slice(0, BATCH);
  if (!list.length) return `<p>Every export that should have left by now has been checked.</p>`;
  return `<p class="sub">The file rarely records real departures. Check one container from each shipment in India's Logistics Data Bank, largest shipments first.</p>
    <div class="how"><b>1. Look them up</b>Choose Container, then Multiple, and paste.
      <div class="act"><a class="btn" id="ldb" href="https://www.ldb.co.in" target="_blank" rel="noopener">Copy ${count(now.length, "number")} and open LDB</a></div></div>
    <form novalidate><div class="how"><b>2. Say what it shows</b>Leave a line empty if you are not sure.</div>
      <ul class="checks">${now.map((t, i) => `<li><b>${esc(t.containers[0])}</b><span class="sub">${esc(title(t.pol_name))} to ${esc(title(t.pod_name))}, ${count(t.containers.length, "container")}<br>Planned ${day(t.planned)}${t.vessel ? ` on ${esc(t.vessel)}` : ""}</span>
        <div class="pair"><label>Left on<input type="date" name="d${i}"></label><label class="pick"><input type="checkbox" name="w${i}">Not left</label></div></li>`).join("")}</ul>
      <div class="act"><button class="btn main">Save</button></div></form>
    ${list.length > now.length ? `<p class="sub">${num(list.length - now.length)} more after these.</p>` : ""}`;
}
function bindLeft() {
  const now = toCheck().slice(0, BATCH), form = $("panel").querySelector("form");
  if (!form) return;
  const numbers = now.map(t => t.containers[0]).join(",");
  $("ldb").onclick = () => { navigator.clipboard.writeText(numbers).then(() => { $("ldb").textContent = `Copied ${count(now.length, "number")}`; }, () => { $("ldb").textContent = "Could not copy. Type the numbers below."; }); };
  now.forEach((t, i) => {
    const d = form.elements[`d${i}`], w = form.elements[`w${i}`];
    d.oninput = () => { if (d.value) w.checked = false; };
    w.onchange = () => { if (w.checked) d.value = ""; };
  });
  form.onsubmit = async e => {
    e.preventDefault();
    const button = form.querySelector(".main");
    button.disabled = true; button.textContent = "Saving";
    const r = await send("api/departures", { rows: now.map((t, i) => ({ containers: t.containers, left_on: form.elements[`d${i}`].value, waiting: form.elements[`w${i}`].checked })) });
    button.disabled = false; button.textContent = "Save";
    if (r.error) return fail(r.error);
    $("panel").innerHTML = "";       // the form is done with, so the list may be drawn again
    await load(); showView("left");
    const done = document.createElement("div");
    done.className = "how ok"; done.setAttribute("role", "status"); done.innerHTML = `<b>Saved for ${count(r.containers.length, "container")}</b>`;
    $("panel").querySelector(".top").after(done);
  };
}

/* ---------- What to update, and accuracy ---------- */
const todo = () => data.shipments.filter(t => t.urgency > 0.2 * t.containers.length).sort((a, b) => b.urgency - a.urgency);
const boxesIn = list => list.reduce((n, t) => n + t.containers.length, 0);
function why(t) {
  const r = [];
  if (t.doubt === "seen") r.push("ship seen on another trip"); else if (t.doubt) r.push("probably changed ship"); else if (!t.vessel) r.push("no ship in the file");
  if (t.notes.includes("eta_placeholder")) r.push("default ETA");
  if (t.notes.includes("eta_impossible")) r.push("impossible ETA");
  const s = r.join(", ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}
function drawViews() {
  const f = data.accuracy && data.accuracy.file;
  $("leftCount").textContent = data.accuracy ? num(toCheck().length) : "";
  $("todoCount").textContent = data.accuracy ? num(todo().length) : "";
  $("missNow").textContent = f && f.typical_km != null ? `about ${rough(f.typical_km)} km off` : "";
  document.querySelectorAll("#views button").forEach(b => b.setAttribute("aria-pressed", b.dataset.view === view));
}
$("views").onclick = e => { const b = e.target.closest("button"); if (b && data.accuracy) view === b.dataset.view ? close() : showView(b.dataset.view); };
function showView(name, focus = true) {
  chosen = null; before = null; routeLayer.clearLayers(); drawShips();
  view = name; queue = name === "todo"; drawViews();
  const y = $("panel").scrollTop;
  $("panel").innerHTML = `<div class="top"><h2 tabindex="-1">${VIEWS[name][0]}</h2>${CLOSE}</div>${VIEWS[name][1]()}`;
  $("panel").hidden = false; $("panel").scrollTop = focus ? 0 : y;
  $("panel").querySelector(".close").onclick = close;
  if (name === "left") bindLeft();
  $("panel").querySelectorAll("[data-trip]").forEach(b => b.onclick = () => editNext(byId.get(b.dataset.trip)));
  if (focus) $("panel").querySelector("h2").focus({ preventScroll: true });
}
const VIEWS = { left: ["Confirm departure", leftHtml], todo: ["Needs an update", () => todoHtml()], accuracy: ["Accuracy", () => accuracyHtml()] };
function todoHtml() {
  const list = todo(), top = list.slice(0, 20);
  if (!list.length) return `<p>Every shipment at sea has a believable ship and ETA.</p>`;
  return `<p class="sub">The ship or ETA in the file is probably wrong for these. Largest gains first: the top ${top.length} cover ${num(boxesIn(top))} of ${num(boxesIn(list))} containers.</p>
    <ul class="trips">${list.slice(0, 60).map(t => `<li><button data-trip="${esc(t.id)}"><span>${esc(title(t.pol_name))} to ${esc(title(t.pod_name))}<br><span class="sub">${esc(t.vessel || (t.track ? t.track.name : "Line not known"))}<br>${esc(why(t))}</span></span><span class="n">${count(t.containers.length, "container")}</span></button></li>`).join("")}</ul>
    ${list.length > 60 ? `<p class="sub">${num(list.length - 60)} more appear as you work through these.</p>` : ""}`;
}
function accuracyHtml() {
  const a = data.accuracy, f = a.file, l = a.line, p = a.projected;
  const m = data.model, t = m && m.test, learned = t && t.trips ? `<h3>Trip times learned from your exports</h3>
    <p class="big">${t.days} days</p><p>Typical error in trip length, on ${num(t.trips)} later trips the model had not seen. The old 15-knot rule was ${t.old_days} days off.</p>
    <p class="big">${rough(t.km)} km</p><p>What that means for position, if the container is on the expected route. The 15-knot rule: ${rough(t.old_km)} km.</p>
    <p class="sub">Only ${num(t.real)} of those trips had real departure and arrival dates. The rest were judged against the ETA in the file. Trained ${day(m.trained)} on ${num(m.past)} trips.</p>` : "";
  if (!f.ships && !l.ships) return `<p>No ship has been checked against AIS yet. This fills in as ships are seen near a coast.</p>${learned}`;
  return `<h3>Checked against AIS</h3>${f.ships ? `<p class="big">${f.same_trip} of ${f.ships} ships</p><p>were still on the trip in your file when AIS saw them. Containers booked on the others have probably changed ship.</p>` : ""}
    ${f.typical_km != null ? `<p class="big">${rough(f.typical_km)} km</p><p>Typical error of the date-only estimate, for ships still on that trip.</p>` : ""}
    <p class="big">${l.typical_km != null ? `${rough(l.typical_km)} km` : "Not measured yet"}</p><p>${l.typical_km != null ? `Typical error after an update from the shipping line (${count(l.ships, "ship")}).` : "Error after an update from the shipping line. It appears once AIS sees a ship you have updated."}</p>
    ${p.checks ? `<p class="big">${rough(p.typical_km)} km</p><p>Typical error when moving a ship on from its last sighting, after about ${p.typical_gap_h} hours (${count(p.checks, "check")}).</p>` : ""}
    ${learned}
    <h3>Each AIS check</h3><table><thead><tr><th>Ship</th><th>Off by</th></tr></thead><tbody>${a.rows.map(r => `<tr><td>${esc(r.vessel)}<br><span class="sub">${day(r.seen_at)}, ${!r.same_trip ? "on another trip" : r.kind === "line" ? "updated shipment" : "on the trip in the file"}</span></td><td>${num(r.miss_km)} km</td></tr>`).join("")}</tbody></table>`;
}
fetch("api/ports").then(r => r.json()).then(list => { $("ports").innerHTML = list.map(([c, n]) => `<option value="${esc(portText(c, n))}">`).join(""); }).catch(() => {});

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
    for (const t of data.shipments) t.text = [t.vessel, t.voyage, t.carrier, t.pol, t.pol_name, t.pod, t.pod_name, ...t.mbl, ...t.containers].join(" ").toLowerCase();
    if (chosen && ((chosen.ship && !shipByName.has(chosen.ship)) || (chosen.trip != null && !byId.has(String(chosen.trip))))) { before = null; $("panel").querySelector("form") ? chosen = null : close(); }
    fan(); drawKey(); drawShips();
    drawViews();
    if (chosen && !$("panel").querySelector("form")) { drawPanel(); drawRoute(false); }
    if (view && !(view === "left" && $("panel").querySelector("form"))) showView(view, false);   // never lose a half-filled form
    const seen = data.ships.filter(s => s.basis !== "schedule").length;
    $("status").className = data.problems.length ? "bad" : "";
    $("status").textContent = `${count(data.ships.length, "ship")}. ${seen ? `${num(seen)} seen by AIS, the rest estimated.` : "All estimated: none seen by AIS yet."}`
      + (data.problems.length ? ` ${data.problems.join(". ")}.` : "");
    ready = true;
  } catch (err) {
    $("status").className = "bad";
    $("status").textContent = ready ? "The app has stopped answering. Start app.py again to update positions." : `The map data could not load: ${err.message}`;
  }
}
load(); setInterval(load, 5 * 60 * 1000);
