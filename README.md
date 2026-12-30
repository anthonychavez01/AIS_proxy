# AIS_proxy

A map of where your containers probably are, built from free data.

It does **not** track ships in mid-ocean. It takes the last coastal sighting of
a ship and moves it along the shipping lane, or, with no sighting, works from
the dates in your job file. The map always shows which of the two it used and
how far off it could be.

## Start

1. Install Python 3.9 or newer.
2. Read your job workbook. In a terminal, in this folder:

   ```
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   .venv\Scripts\python -m tracker extract "C:\path\to\your-file.xlsx"
   ```

   Do this again whenever you export a new file.
3. Start the web app:

   ```
   python app.py
   ```

   It opens http://localhost:8050 and can only be reached from this computer.

## Reading the map

One marker is one ship, coloured by shipping line. The map shows the 10 lines
carrying most of your containers (`SHIPPING_LINES` in `.env`). Arrows are under
way, round dots are stopped or due in port. **A dark ring means the ship was
really seen by coastal AIS; no ring means an estimate from dates.** A hollow marker
means your containers have probably moved to another ship. Click a ship
for its route and containers. Search finds every container, shown or not.

## Turn on ship sightings

1. Get a free key at https://dashboard.vesselapi.com (150 lookups a month, no card).
2. Copy `.env.example` to `.env` and paste the key after `VESSELAPI_KEY=`.
3. Restart. Leave it running: it looks up ships every 6 hours and spreads the
   monthly lookups out.

Ships seen on another trip are dropped, and their place goes to the next ship.
It follows the 15 ships carrying the most of your containers. Ships that look
like feeders are skipped, because the container has usually moved to another
ship. `python -m tracker poll` runs one round now and prints what happened.

## Correct it with what the shipping line says

**This improves the map more than anything else.** Open **Needs an update** and
work from the top: the largest gains come first. For each shipment the app opens
the line's own tracking page with the container number copied. Type in the
current ship, next port and ETA, and save. **Undo update** goes back to the file.
Ships you confirm are first in line for an AIS lookup.

Updates are kept in `data/updates.csv`, which you can also edit in Excel (close
it before saving in the app). Two more optional files go in `data/`:

| File | Columns | Use |
|---|---|---|
| `watchlist.csv` | `vessel` | Follow exactly these ships instead of the automatic 15. |
| `vessel_ids.csv` | `vessel,mmsi` | Settle it when two ships share a name, or the name in the file is misspelled. |

## Check how accurate it is

**Accuracy** compares every AIS sighting with what the dates alone would have
said. It shows how many ships were still on the trip in your file, the typical
error, and the error after an update from the shipping line. The ranges on the
map widen or narrow to match once five ships have been checked.

## How a position is worked out

- **Seen**: a sighting less than 3 hours old, shown as it is.
- **Moved on from last sighting**: speed = distance left to the next port ÷ time
  left to the ETA, then forward along the lane. Uses the ship's own destination
  and ETA if its crew entered them.
- **Dates only**: the same sum over the whole trip.

ETAs that look like defaults (exactly one month after departure, or a month-end
shared by many jobs) or that no ship could meet are ignored, and 15 knots is
used. When the dates fit both Suez and the Cape, both are shown.

The starting assumptions are at the top of `tracker/config.py`.

## Privacy

`extract` keeps containers, ship, voyage, carrier, ports and dates. Customers,
addresses and money are never copied out of the workbook. Only ship names and
ship numbers are sent to VesselAPI. `.gitignore` keeps `data/`, spreadsheets and
`.env` out of git.

## Tests

`python -m unittest discover tests`

## Credits

Routes: searoute (Apache 2.0). Map: Leaflet (BSD), Natural Earth (public
domain), OpenStreetMap contributors. Sightings: VesselAPI. Not for navigation.
