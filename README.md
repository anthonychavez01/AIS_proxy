# AIS_proxy

A map of where your containers probably are, built from free data.

It does **not** track ships in mid-ocean. It takes the last coastal sighting of
a ship and moves it along the shipping lane, or, with no sighting, works from
the dates in your job file and how long your past exports took. The map always
shows which it used and how far off it could be.

It covers **exports from India only**. Set `EXPORTS_ONLY=0` in `.env` and read
the workbook again to include everything.

## Start

1. Install Python 3.9 or newer.
2. Put your job workbook in the `data` folder. In a terminal, in this folder:

   ```
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   .venv\Scripts\python -m tracker extract
   ```

   It reads the newest `.xlsx` in `data`. Do this again whenever you export a
   new file. Dates that changed since last time are kept in `data/history.csv`.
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

## Confirm that containers have left India

The job file rarely records real departures. Open **Confirm departure**: it
copies one container number from each of the 10 largest unchecked shipments and
opens India's Logistics Data Bank (https://www.ldb.co.in, free, no account for
an ordinary search). Type in the date each one left, or tick **Not left**.
Shipments still in India come off the map and return to the list after two days.
Answers are kept in `data/departures.csv`.

LDB searches by container number, not by master BL. Its tracking at sea needs a
code sent to a mobile phone and is limited to 5 containers a month per number.

## Trip times learned from your exports

When the ETA in the file is a default or impossible, the app uses how long past
trips took. LightGBM learns this from the workbook; the result is
`data/model.json`. Train again every month or two:

```
python -m pip install -r requirements-train.txt
python -m tracker train
```

Running the map does not need LightGBM. Without `data/model.json` it falls back
to 15 knots. **Accuracy** shows the error on trips the model had not seen.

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
- **Past trips**: distance run = route length × days gone ÷ usual trip length.
  The pale band runs from the slow end to the fast end of an 80% range.

ETAs that look like defaults (exactly one month after departure, or a month-end
shared by many jobs) or that no ship could meet are ignored, and past trips are
used instead. When the dates fit both Suez and the Cape, both are shown.

The starting assumptions are at the top of `tracker/config.py`.

## Test the milestones in your own mobile app

For testers of the company's own app only. It reads the screens with
[Maestro](https://docs.maestro.dev) and looks for milestones that are impossible,
missing, or differ from the job file. It never signs in and never changes
anything in the app. Do not point it at a shipping line's app.

1. Install Java 17 and Maestro (unzip to `C:\maestro`, add `C:\maestro\bin` to PATH).
2. Connect an Android phone with USB debugging on, or start an emulator. Sign in
   to the app by hand.
3. Open one container's milestones and run `python -m tracker app look`.
   It saves the words on the screen in `data/app_screen.txt`.
4. Put `APP_ID=your.app.package` in `.env`, fit `apptest/open_container.yaml` to
   the app, then run `python -m tracker app read` for a sample of 30.
5. `python -m tracker app check` compares `data/app_milestones.csv` and writes
   `data/app_anomalies.xlsx`.

The milestones file has the columns `container, event, when, planned, place,
ship`. `when` is like `2026-12-31` or `2026-12-31 14:30`; `planned` is `yes` for
a forecast.

## Privacy

`extract` keeps containers, master BL, ship, voyage, carrier, ports and dates. Customers,
addresses and money are never copied out of the workbook. Only ship names and
ship numbers are sent to VesselAPI. `.gitignore` keeps `data/`, spreadsheets and
`.env` out of git.

## Tests

`python -m unittest discover tests`

## Credits

Routes: searoute (Apache 2.0). Map: Leaflet (BSD), Natural Earth (public
domain), OpenStreetMap contributors. Sightings: VesselAPI. Not for navigation.
