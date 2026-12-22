# ReadyRoute

Golden-hour ambulance routing and hospital pre-alert for Mumbai. Hospitals say yes **before** the emergency happens.

## Run it

You need Python 3.11+, PostgreSQL and an internet connection (for the map pictures).

1. Install the packages:
   ```powershell
   pip install -r app/requirements.txt
   ```
2. Copy `app/config.example.env` to `app/config.env`, then type your PostgreSQL password after `PGPASSWORD=`.
3. Start it. The database `readyroute` is created by itself.
   ```powershell
   python app/server.py
   ```
4. Open http://localhost:8000

**Each start and each "Restart demo" clears the `readyroute` database and loads the demo data again.**

| Page | Who uses it |
|---|---|
| `/` | All three screens together, for the demo |
| `/crew` | Ambulance crew |
| `/dispatch` | Control room: live map, gap map, floods, exceptions |
| `/desk#A` | Hospital desk (A to F) |
| `/track#...` | Family link: destination and arrival time only |

## Test it

```powershell
python app/test_server.py
```

This uses its own database, `readyroute_test`.

## What is real and what is simulated

| Real | Simulated or assumed |
|---|---|
| Mumbai roads and map (OpenStreetMap) | Hospitals A to F, their offers and history |
| Routes along those roads, avoiding closed areas | Driving speeds, traffic and flood locations |
| Matching, locking, alerts and reliability in PostgreSQL | Patients, ambulance movement and automatic phone calls |

## Not built yet

Logins and roles, encryption, real phone calls, WhatsApp and SMS, an installable phone app, and links to 108 or BMC systems. Do not use it with real patients.

`prototype/` holds the first offline version and its slide screenshots.

Map and road data © OpenStreetMap contributors, available under the Open Database License.
