"use strict";
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const day = iso => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const km = nm => Math.round(nm * 1.852 / 10) * 10;
const count = (n, one, many = one + "s") => `${n.toLocaleString("en-IN")} ${n === 1 ? one : many}`;
const PATH = { suez: "via Suez", cape: "round the Cape", direct: "" };
const COLOR = { seen: "#0b7a4b", projected: "#1c5fd0", schedule: "#b45309" };
const STATUS = [["at_sea", "At sea"], ["due", "ETA passed"], ["planned", "Not left yet"], ["unmapped", "Can't be mapped"]];
const NOTES = {
  shuttle: "This ship makes frequent short trips or serves several regions, so it is probably only the first leg. The container may now be on another ship.",
  no_ship: "The file names no ship for this shipment.",
  eta_placeholder: "The ETA in the file looks like a default date, so it was ignored. The estimate assumes 15 knots without stops.",
  eta_impossible: "No ship could arrive by the ETA in the file, so it was ignored. The estimate assumes 15 knots without stops.",
  route_unsure: "The dates fit both Suez and the Cape. The hollow grey marker shows the other possibility.",
  slow: "The dates are very generous for this distance. The cargo may be waiting at a port on the way, or may arrive early.",
  ship_elsewhere: "The ship was seen far from this lane, so its position was not used. The container has probably changed ship.",
  sighting_old: "The last sighting of this ship is from before this trip, so it was not used.",
  stopped: "The ship was berthed or at anchor when last seen. It stays there on the map until it is seen again.",
  unmapped: "One of the ports is inland or its code is not recognised, so no sea route can be drawn.",
};

let data = { shipments: [], lines: [] }, status = "at_sea", chosen = null, drawn = false;
const map = L.map("map", { preferCanvas: true, minZoom: 2, zoomControl: false, maxBounds: [[-75, -200], [84, 320]] }).setView([20, 62], 3);
map.attributionControl.setPrefix("Leaflet");
L.control.zoom({ position: "topright" }).addTo(map);
map.createPane("land").style.zIndex = 210;
const plain = L.layerGroup().addTo(map);
const streets = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
  { maxZoom: 14, attribution: "&copy; <a href='https://www.openstreetmap.org/copyright'>OpenStreetMap</a> contributors" });
L.control.layers({ "Plain (works offline)": plain, "OpenStreetMap": streets }, null, { position: "topright" }).addTo(map);
const picked = L.layerGroup().addTo(map), dots = L.layerGroup().addTo(map);

fetch("vendor/land.json").then(r => r.json()).then(land => {
  for (const shift of [-360, 0, 360]) {
    L.geoJSON(land, { pane: "land", interactive: false, attribution: shift ? "" : "Natural Earth",
      renderer: L.canvas({ pane: "land", padding: 0.3 }), coordsToLatLng: c => L.latLng(c[1], c[0] + shift),
      style: { color: "#a9b8a8", weight: 0.7, fillColor: "#f7f5ee", fillOpacity: 1 } }).addTo(plain);
  }
});

const haystack = s => [s.vessel, s.voyage, s.carrier, s.pol, s.pol_name, s.pod, s.pod_name, ...s.containers].join(" ").toLowerCase();
function visible() {
  const words = $("q").value.toLowerCase().split(/\s+/).filter(Boolean);
  return data.shipments.filter(s => s.status === status && words.every(w => s.text.includes(w)))
    .sort((a, b) => !a.vessel - !b.vessel || b.containers.length - a.containers.length);
}

function render() {
  const rows = visible();
  $("tabs").innerHTML = STATUS.map(([key, label]) => {
    const n = data.shipments.filter(s => s.status === key).length;
    return `<button data-status="${key}" aria-pressed="${key === status}">${label} ${n}</button>`;
  }).join("");
  $("list").innerHTML = rows.slice(0, 200).map(s => `<li><button data-id="${esc(s.id)}">
    <span class="row"><b>${esc(s.vessel || "Ship not given")}</b><span class="sub">${count(s.containers.length, "container")}</span></span>
    <span class="row sub"><span>${esc(s.pol_name)} to ${esc(s.pod_name)}</span><span>ETA ${day(s.eta).slice(0, -5)}</span></span></button></li>`).join("")
    + (rows.length > 200 ? `<li class="more">Showing 200 of ${rows.length}. Search to narrow the list.</li>` : "")
    + (rows.length ? "" : `<li class="none">Nothing matches.</li>`);
  dots.clearLayers();
  const order = { schedule: 0, projected: 1, seen: 2 };
  for (const s of rows.filter(s => s.lat != null).sort((a, b) => order[a.basis] - order[b.basis])) {
    const live = s.basis !== "schedule";
    L.circleMarker([s.lat, s.lon], { radius: live ? 6 : 4.5, weight: 1.8, color: COLOR[s.basis],
      fillColor: live ? COLOR[s.basis] : "#fff", fillOpacity: 0.9, bubblingMouseEvents: false })
      .bindTooltip(`${esc(s.vessel || "Ship not given")}<br>${esc(s.pol_name)} to ${esc(s.pod_name)}`)
      .on("click", () => select(s.id)).addTo(dots);
  }
}

function basisText(s) {
  if (s.status === "planned") return ["Not left yet", `Planned to leave ${day(s.start)}.`];
  if (s.status === "due") return ["ETA has passed", "No arrival is recorded in the file. It is drawn at the destination."];
  const range = `Likely within about ${km(s.spread_nm).toLocaleString("en-IN")} km either way along the lane.`;
  if (s.basis === "seen") return ["Seen by coastal AIS", `${Math.round(s.age_h * 60)} minutes ago.`];
  if (s.basis === "projected") return ["Estimated from the last sighting", `Seen ${s.age_h < 48 ? Math.round(s.age_h) + " hours" : Math.round(s.age_h / 24) + " days"} ago. ${range}`];
  return ["Estimated from dates only", `The ship has not been sighted. ${range}`];
}

function select(id, move = true) {
  const s = data.shipments.find(x => String(x.id) === String(id));
  picked.clearLayers();
  chosen = s ? s.id : null;
  $("detail").hidden = !s; $("listView").hidden = !!s;
  if (!s) return;
  const [title, text] = s.lat == null ? ["Not on the map", ""] : basisText(s);
  const facts = [["From", `${s.pol_name} (${s.pol})`], ["To", `${s.pod_name} (${s.pod})`],
    [s.start_actual ? "Left" : "Planned to leave", day(s.start)], [s.confirmed ? "ETA (updated)" : "ETA in file", day(s.eta)],
    ["Own estimate", s.own_eta && day(s.own_eta) + ", if it sails without stops"],
    ["Route", s.length_nm && `${s.length_nm.toLocaleString("en-IN")} nautical miles ${PATH[s.path] || ""}`],
    ["Speed used", s.status === "at_sea" && s.knots != null && `${s.knots} knots`], ["Voyage", s.voyage], ["Carrier", s.carrier], ["MMSI", s.mmsi]];
  $("detail").innerHTML = `<button id="back">Back to list</button><h2 tabindex="-1">${esc(s.vessel || "Ship not given")}</h2>
    <div class="basis ${s.status === "at_sea" ? s.basis : ""}"><strong>${esc(title)}</strong>${esc(text)}</div>
    <dl>${facts.filter(f => f[1]).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    ${s.notes.length ? `<ul class="notes">${s.notes.map(n => `<li>${esc(NOTES[n] || n)}</li>`).join("")}</ul>` : ""}
    <div class="sub">${count(s.containers.length, "container")}</div><div class="boxes">${s.containers.map(esc).join("<br>")}</div>`;
  $("back").onclick = () => { select(null); $("q").focus(); };
  if (s.lat == null) return;
  const ink = COLOR[s.basis], lane = L.polyline(data.lines[s.line], { color: "#14272f", weight: 1.5, dashArray: "3 6", interactive: false }).addTo(picked);
  if (s.other) {
    L.polyline(data.lines[s.other.line], { color: "#7b8b92", weight: 1.2, dashArray: "2 7", interactive: false }).addTo(picked);
    if (s.status === "at_sea") L.circleMarker(s.other.at, { radius: 7, color: "#7b8b92", weight: 2, fillColor: "#fff", fillOpacity: 0.9 })
      .bindTooltip(`Or here, if it went ${PATH[s.other.path]}`).addTo(picked);
  }
  if (s.band) L.polyline(s.band, { color: ink, weight: 11, opacity: 0.3, interactive: false }).addTo(picked);
  if (s.seen_at) L.circleMarker(s.seen_at, { radius: 4, color: ink, weight: 2, fillColor: "#fff", fillOpacity: 1 }).bindTooltip("Last seen here").addTo(picked);
  L.circleMarker([s.lat, s.lon], { radius: 9, color: "#fff", weight: 3, fillColor: ink, fillOpacity: 1 }).addTo(picked);
  if (move) { map.fitBounds(lane.getBounds(), { padding: [50, 50], maxZoom: 6 }); $("detail").querySelector("h2").focus({ preventScroll: true }); }
}

async function load() {
  try {
    const reply = await fetch("api/state"), body = await reply.json();
    if (!reply.ok) throw new Error(body.error);
    data = body;
    data.shipments.forEach(s => { s.text = haystack(s); });
    const sea = data.shipments.filter(s => s.status === "at_sea"), live = sea.filter(s => s.basis !== "schedule").length;
    $("summary").textContent = `${count(sea.reduce((n, s) => n + s.containers.length, 0), "container")} at sea. ` +
      (live ? `${count(live, "shipment")} placed from a ship sighting.` : "No ship sightings yet, so all positions come from dates.") +
      (data.problems.length ? ` ${data.problems.join(". ")}.` : "");
    render();
    if (chosen != null) select(chosen, false);
    drawn = true;
  } catch (err) {
    $("summary").textContent = drawn ? "Lost contact with the tracker. Positions are not updating." : `The tracker could not load: ${err.message}`;
  }
}
$("q").oninput = render;
$("tabs").onclick = e => { const b = e.target.closest("button"); if (b) { status = b.dataset.status; render(); } };
$("list").onclick = e => { const b = e.target.closest("button"); if (b) select(b.dataset.id); };
load(); setInterval(load, 5 * 60 * 1000);
