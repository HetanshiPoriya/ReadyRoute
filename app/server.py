"""ReadyRoute server: standing offers, matching, pre-alerts and flood-aware routing.

Run:  python server.py      then open http://localhost:8000
"""
import json
import math
import os
import queue
import secrets
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from roads import Roads

HERE = Path(__file__).parent
IST = timezone(timedelta(hours=5, minutes=30))
REFUSAL_DELAY = 600          # seconds lost when a hospital refuses (assumption)
HALF_LIFE_DAYS = 14
CALL_AFTER, DISPATCH_AFTER, OFFLINE_AFTER, KEEP_AFTER_ETA = 60, 120, 90, 900
MOVING = ("matched", "asking", "bypass")

TYPES = {
    "stroke": dict(name="Stroke", needs="CT, stroke team, ICU", icu=True),
    "cardiac": dict(name="Heart attack", needs="Cath lab, cardiologist, cardiac ICU", icu=True),
    "trauma": dict(name="Major trauma", needs="Trauma surgeon, neurosurgeon, blood, theatre, ICU", icu=True),
    "obstetric": dict(name="Obstetric", needs="Obstetrician, theatre, blood, newborn care", icu=False),
    "breathing": dict(name="Breathing failure", needs="Oxygen, ventilator, ICU", icu=True),
    "child": dict(name="Child emergency", needs="Children's ICU", icu=True),
}
AREAS = {
    "Andheri": (19.1190, 72.8470), "Vile Parle": (19.0995, 72.8440), "Santacruz": (19.0810, 72.8410), "Bandra": (19.0550, 72.8400),
    "Mahim": (19.0410, 72.8410), "Dharavi": (19.0430, 72.8530), "Dadar": (19.0190, 72.8440), "Parel": (19.0030, 72.8420),
    "Worli": (19.0120, 72.8190), "Sion": (19.0400, 72.8630), "Wadala": (19.0180, 72.8640), "BKC": (19.0640, 72.8640),
    "Kurla": (19.0690, 72.8840), "Chembur": (19.0570, 72.8990), "Govandi": (19.0550, 72.9150), "Mankhurd": (19.0490, 72.9320),
    "Ghatkopar": (19.0860, 72.9080), "Vikhroli": (19.1080, 72.9270), "Powai": (19.1180, 72.9060), "Saki Naka": (19.1030, 72.8870),
}
FLOOD_SPOTS = {"Hindmata, Dadar": (19.0092, 72.8428), "Gandhi Market, Sion": (19.0335, 72.8580), "Kurla LBS Road": (19.0745, 72.8800),
               "Andheri": (19.1160, 72.8420), "Milan, Santacruz": (19.0905, 72.8435), "Chembur": (19.0600, 72.8960)}
# Fictional hospitals placed on real streets. kept/total seed the reliability score.
SEED = [
    ("A", "Sion", 2, 22, 24, dict(stroke=(2, 20), trauma=(2, 20)), ["stroke", "trauma", "breathing"]),
    ("B", "Parel", 3, 31, 33, dict(stroke=(2, 22), cardiac=(2, 21)), ["stroke", "cardiac", "trauma"]),
    ("C", "Bandra", 2, 13, 24, dict(stroke=(1, 19), obstetric=(2, 20)), ["stroke", "obstetric", "child"]),
    ("D", "Ghatkopar", 2, 16, 18, dict(trauma=(1, 20), breathing=(2, 20)), ["trauma", "breathing", "cardiac"]),
    ("E", "Andheri", 2, 9, 11, dict(stroke=(1, 17), cardiac=(1, 20)), ["stroke", "cardiac", "child"]),
    ("F", "Govandi", 1, 12, 15, dict(obstetric=(2, 20), breathing=(1, 19)), ["obstetric", "breathing", "child"]),
]


# ---------------------------------------------------------------- database
def load_config():
    f = HERE / "config.env"
    if f.exists():
        for line in f.read_text(encoding="utf8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


class Pool:
    def __init__(self, size=16):
        self.q = queue.LifoQueue()
        for _ in range(size):
            self.q.put(None)

    @contextmanager
    def get(self):
        c = self.q.get(timeout=20)
        try:
            if c is None or c.closed:
                c = psycopg.connect(autocommit=True, row_factory=dict_row, connect_timeout=5)
            yield c
        finally:
            self.q.put(c if c is not None and not c.closed else None)


pool = Pool()


@contextmanager
def tx():
    """One transaction: everything inside is saved, or none of it. Screens are told afterwards."""
    with pool.get() as c:
        with c.transaction():
            yield c
    bump()


def open_database():
    name = os.environ.get("PGDATABASE", "readyroute")
    with psycopg.connect(dbname="postgres", autocommit=True, connect_timeout=5) as c:
        if not c.execute("select 1 from pg_database where datname=%s", [name]).fetchone():
            c.execute(psycopg.sql.SQL("create database {}").format(psycopg.sql.Identifier(name)))
    os.environ["PGDATABASE"] = name
    with pool.get() as c:
        c.execute((HERE / "schema.sql").read_text(encoding="utf8"))


# ---------------------------------------------------------------- clock and change counter
class Clock:
    """Demo clock. It can run faster than real time so a 20 minute drive fits in a demo."""
    sim, real, speed = 0.0, 0.0, 1.0

    def now(self):
        return datetime.fromtimestamp(self.sim + (time.monotonic() - self.real) * self.speed, timezone.utc)

    def set(self, speed=None, at=None):
        t = at or self.now()
        self.sim, self.real = t.timestamp(), time.monotonic()
        if speed is not None:
            self.speed = speed


clock = Clock()
version, vlock = int(time.time()), threading.Lock()


def bump():
    global version
    with vlock:
        version += 1


def log(c, who, msg, trip=None):
    c.execute("insert into events(at,who,msg,trip_id) values(%s,%s,%s,%s)", [clock.now(), who, msg, trip])


# ---------------------------------------------------------------- matching rules
def reliability(rows, now):
    """(8.5 + kept) / (10 + all), where a result loses half its weight every 14 days."""
    kept = total = 0.0
    for r in rows:
        w = 0.5 ** (max(0, (now - r["at"]).total_seconds()) / 86400 / HALF_LIFE_DAYS)
        total += w
        kept += w * r["kept"]
    return (8.5 + kept) / (10 + total)


def book(c):
    """All hospitals with their offers and reliability."""
    now = clock.now()
    hs = {h["id"]: dict(h, offers={}) for h in c.execute("select * from hospitals order by id")}
    for o in c.execute("select * from offers"):
        hs[o["hospital_id"]]["offers"][o["type"]] = o
    out = {}
    for r in c.execute("select hospital_id,kept,at from outcomes where from_offer"):
        out.setdefault(r["hospital_id"], []).append(r)
    for h in hs.values():
        h["rel"], h["matches"] = reliability(out.get(h["id"], []), now), len(out.get(h["id"], []))
    return hs


def places_left(h, typ, now):
    o = h["offers"].get(typ)
    if not o or o["paused"] or o["expires"] <= now:
        return 0
    left = o["count"] - o["used"]
    return max(0, min(left, h["icu"] - h["icu_used"]) if TYPES[typ]["icu"] else left)


def status(h, typ, now):
    o = h["offers"].get(typ)
    if o and o["paused"]:
        return "notready"
    return "live" if places_left(h, typ, now) > 0 else "unknown"


def rank(c, trip, tree, offset, only=None):
    """Every possible hospital, lowest expected time first."""
    now, hs, typ = clock.now(), book(c), trip["type"]
    if only:
        able = [hs[only]]
    elif trip["bypass"]:
        able = [h for h in hs.values() if h["id"] not in trip["excluded"]]
    else:
        able = [h for h in hs.values() if typ in h["caps"] and h["id"] not in trip["excluded"]]
    if not able:
        return []
    between = roads.matrix([h["node"] for h in able]) if len(able) > 1 else None
    st = {h["id"]: "live" if trip["held"] and trip["hospital_id"] == h["id"] else status(h, typ, now) for h in able}
    res = []
    for i, h in enumerate(able):
        go = tree[0][h["node"]] + offset
        if not math.isfinite(go):
            continue
        s = st[h["id"]]
        p = h["rel"] if s == "live" else .5 if s == "unknown" else .2
        rest = [(j, x) for j, x in enumerate(able) if x is not h]
        pool_ = [(j, x) for j, x in rest if st[x["id"]] == "live"] or rest
        nxt = min([between[i][x["node"]] for _, x in pool_] + [3600])
        res.append(dict(id=h["id"], area=h["area"], st=s, p=round(p, 3), go=round(go), node=h["node"],
                        exp=round(go if trip["bypass"] else go + (1 - p) * (REFUSAL_DELAY + nxt))))
    return sorted(res, key=lambda r: r["exp"])


def whereabouts(t):
    """(node ahead, seconds to reach it, current lat/lon) for a trip."""
    r = t["route"]
    if not r or t["state"] not in MOVING:
        lat, lon = roads.n[t["node"]]
        return t["node"], 0.0, [float(lat), float(lon)]
    s = (clock.now() - t["leg_start"]).total_seconds()
    for a, b in zip(r, r[1:]):
        if b[2] > s:
            f = max(0, (s - a[2]) / max(b[2] - a[2], 1e-9))
            return b[3], b[2] - s, [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f]
    return r[-1][3], 0.0, r[-1][:2]


def make_route(tree, target, offset, at):
    pts = [[round(at[0], 6), round(at[1], 6), 0, -1]]
    for n in roads.path(tree, target):
        pts.append([*map(float, roads.n[n]), round(offset + float(tree[0][n]), 1), n])
    pts[0][3] = pts[1][3]
    return pts


def explain(r, ranking, trip, forced):
    if forced:
        return "Chosen by the crew."
    if trip["bypass"]:
        return "Cardiac arrest or an unmanageable airway goes to the nearest emergency department. No matching."
    if r["st"] != "live":
        return f"No live offer is a better choice. Hospital {r['id']} is being asked while you drive."
    s = f"It has already said yes, and keeps its offers {round(r['p'] * 100)}% of the time."
    near = next((x for x in ranking if x["go"] < r["go"] - 30), None)
    if near:
        s += f" Hospital {near['id']} is closer but " + {
            "live": f"keeps only {round(near['p'] * 100)}%.", "unknown": "has no live offer.", "notready": "is not ready."}[near["st"]]
    return s


def release(c, t):
    """Give the place back, exactly once."""
    if t["held"]:
        c.execute("update offers set used=used-1 where hospital_id=%s and type=%s", [t["hospital_id"], t["type"]])
    if t["icu_held"]:
        c.execute("update hospitals set icu_used=icu_used-1 where id=%s", [t["hospital_id"]])
    t["held"] = t["icu_held"] = False


def alert(c, t, kind, extra=None):
    body = dict(code=t["code"], type=t["type"], age=t["age"], severity=t["severity"], vitals=t["vitals"],
                needs=TYPES[t["type"]]["needs"], eta=t["eta"].timestamp() if t["eta"] else None, **(extra or {}))
    c.execute("insert into alerts(trip_id,hospital_id,kind,body,created) values(%s,%s,%s,%s,%s)",
              [t["id"], t["hospital_id"], kind, Jsonb(body), clock.now()])


class Taken(Exception):
    pass


def decide(tid, note="", only=None, key=None, plan=None, exclude=None, reason=""):
    """Pick a hospital and take one place, in one transaction. Safe to repeat and safe when many run at once."""
    for _ in range(12):
        with pool.get() as c:
            if key and (old := c.execute("select reply from requests where key=%s", [key]).fetchone()):
                return old["reply"]
            t = c.execute("select * from trips where id=%s", [tid]).fetchone()
            if not t:
                raise HTTPException(404, "No such trip")
            if t["state"] == "done" or (plan is not None and plan != t["plan"]):
                # The same request may have finished a moment ago: then give its answer, not "stale".
                if key and (old := c.execute("select reply from requests where key=%s", [key]).fetchone()):
                    return old["reply"]
                return dict(trip=tid, plan=t["plan"], hospital=t["hospital_id"], stale=True)
            if exclude and exclude not in t["excluded"]:
                t["excluded"] = t["excluded"] + [exclude]
            node, offset, at = whereabouts(t)
            tree = roads.tree(node)
            ranking = rank(c, t, tree, offset, only)
        with tx() as c:
            now = clock.now()
            cur = c.execute("select * from trips where id=%s for update", [tid]).fetchone()
            if key and (old := c.execute("select reply from requests where key=%s", [key]).fetchone()):
                return old["reply"]
            if cur["plan"] != t["plan"] or cur["state"] != t["state"]:
                continue                                     # someone changed the trip meanwhile: look again
            pick = None
            for r in ranking:
                same = r["id"] == cur["hospital_id"] and cur["state"] in MOVING
                if same:
                    pick = r
                    break
                try:
                    with c.transaction():                    # savepoint: a failed try keeps no hospital locked
                        ids = sorted({r["id"], cur["hospital_id"] or r["id"]})
                        rows = {h["id"]: h for h in c.execute("select * from hospitals where id = any(%s) order by id for update", [ids])}
                        if r["st"] == "live" and not cur["bypass"]:
                            o = c.execute("select * from offers where hospital_id=%s and type=%s", [r["id"], t["type"]]).fetchone()
                            h = dict(rows[r["id"]], offers={t["type"]: o} if o else {})
                            if places_left(h, t["type"], now) < 1:
                                raise Taken
                            release(c, cur)
                            c.execute("update offers set used=used+1 where hospital_id=%s and type=%s", [r["id"], t["type"]])
                            cur["held"] = True
                            if TYPES[t["type"]]["icu"]:
                                c.execute("update hospitals set icu_used=icu_used+1 where id=%s", [r["id"]])
                                cur["icu_held"] = True
                        else:
                            release(c, cur)
                    pick = r
                    break
                except Taken:
                    continue
            moved = not pick or pick["id"] != cur["hospital_id"] or cur["state"] not in MOVING
            if moved:
                c.execute("update alerts set cancelled=true where trip_id=%s and hospital_id is distinct from %s", [tid, pick and pick["id"]])
            if not pick:
                if cur["hospital_id"]:
                    c.execute("select 1 from hospitals where id=%s for update", [cur["hospital_id"]])
                release(c, cur)
                c.execute("""update trips set state='none',hospital_id=null,held=false,icu_held=false,plan=plan+1,node=%s,route='[]',
                             eta=null,excluded=%s,ranking='[]',note=%s where id=%s""", [node, t["excluded"], note, tid])
                log(c, "ReadyRoute", "No hospital left to try. The dispatcher takes over.", tid)
                reply = dict(trip=tid, plan=t["plan"] + 1, hospital=None)
            else:
                cur.update(hospital_id=pick["id"], eta=now + timedelta(seconds=pick["go"]))
                state = cur["state"] if not moved else "bypass" if cur["bypass"] else "matched" if cur["held"] else "asking"
                late = abs((cur["eta"] - cur["eta_sent"]).total_seconds()) if cur["eta_sent"] and not moved else 0
                sent = cur["eta"] if moved or late > 180 else cur["eta_sent"]
                c.execute("""update trips set state=%s,hospital_id=%s,held=%s,icu_held=%s,plan=plan+1,node=%s,route=%s,leg_start=%s,
                             eta=%s,eta_sent=%s,near_sent=near_sent and not %s,excluded=%s,ranking=%s,why=%s,note=%s where id=%s""",
                          [state, pick["id"], cur["held"], cur["icu_held"], node, Jsonb(make_route(tree, pick["node"], offset, at)), now,
                           cur["eta"], sent, moved, t["excluded"], Jsonb(ranking),
                           cur["why"] if only is None and not moved and cur["why"] == "Chosen by the crew." else explain(pick, ranking, cur, only),
                           note, tid])
                name = f"Hospital {pick['id']}"
                if moved:
                    alert(c, cur, {"matched": "prealert", "asking": "request", "bypass": "phone"}[state])
                    log(c, "Crew" if only else "ReadyRoute", {
                        "matched": f"{cur['code']} matched to {name}. One place used, pre-alert saved.",
                        "asking": f"{cur['code']} heading to {name}, which has no live offer. Asking now.",
                        "bypass": f"{cur['code']} bypass to the nearest emergency department, {name}."}[state] + (f" Reason: {reason}." if reason else ""), tid)
                elif late > 180:
                    alert(c, cur, "eta")
                reply = dict(trip=tid, plan=t["plan"] + 1, hospital=pick["id"])
            if key:
                c.execute("insert into requests values(%s,%s,%s)", [key, tid, Jsonb(reply)])
            return reply
    raise HTTPException(503, "Busy, please try again")


def active(c, extra="", args=()):
    return c.execute(f"select * from trips where state = any(%s) {extra} order by id", [list(MOVING), *args]).fetchall()


def reconsider():
    """Stability rule: switch only if another hospital saves at least 5 minutes, and never in the last 5."""
    with pool.get() as c:
        trips = active(c, "and not offline and not bypass")
        for t in trips:
            node, offset, _ = whereabouts(t)
            r = rank(c, t, roads.tree(node), offset)
            mine = next((x for x in r if x["id"] == t["hospital_id"]), None)
            t["go"] = bool(mine and r[0] is not mine and mine["go"] > 300 and mine["exp"] - r[0]["exp"] >= 300)
            t["new"] = r[0]["id"] if r else None
    for t in trips:
        if t["go"]:
            decide(t["id"], f"Hospital {t['new']} is now at least 5 minutes better.", plan=t["plan"])


def refresh_roads():
    with pool.get() as c:
        roads.close([(x["lat"], x["lon"], x["radius"]) for x in c.execute("select * from closures")])
        hs = c.execute("select id,node from hospitals order by id").fetchall()
    m = roads.matrix([area_node[a] for a in AREAS])
    global cover
    cover = {a: {h["id"]: round(float(m[i][h["node"]]) / 60, 1) if math.isfinite(m[i][h["node"]]) else None for h in hs}
             for i, a in enumerate(AREAS)}


# ---------------------------------------------------------------- background work
def housekeeping():
    now = clock.now()
    with pool.get() as c:
        todo = c.execute("select id from alerts where sent is null").fetchall()
        late = c.execute("""select a.*, t.code from alerts a join trips t on t.id=a.trip_id where a.opened is null and not a.cancelled
             and a.kind in ('prealert','request','phone') and ((a.called is null and a.created < %s) or (a.escalated is null and a.created < %s))""",
                         [now - timedelta(seconds=CALL_AFTER), now - timedelta(seconds=DISPATCH_AFTER)]).fetchall()
        trips = active(c)
    if todo:
        with tx() as c:                                      # outbox: saved first, sent afterwards
            c.execute("update alerts set sent=%s where sent is null", [now])
    for a in late:
        age = (now - a["created"]).total_seconds()
        with tx() as c:
            if a["called"] is None:
                c.execute("update alerts set called=%s where id=%s", [now, a["id"]])
                log(c, "ReadyRoute", f"Hospital {a['hospital_id']} has not opened the alert for {a['code']}. Automatic call (simulated).", a["trip_id"])
            if age >= DISPATCH_AFTER and a["escalated"] is None:
                c.execute("update alerts set escalated=%s where id=%s", [now, a["id"]])
                log(c, "ReadyRoute", f"Still no answer from Hospital {a['hospital_id']}. The dispatcher should phone.", a["trip_id"])
    for t in trips:
        quiet = (now - t["last_ping"]).total_seconds() > OFFLINE_AFTER
        left = (t["eta"] - now).total_seconds()
        if quiet and not t["offline"]:
            with tx() as c:
                c.execute("update trips set offline=true where id=%s", [t["id"]])
                log(c, "ReadyRoute", f"{t['code']} has been silent for 90 seconds. Marked offline, its place is kept.", t["id"])
        elif t["offline"]:
            if left < -KEEP_AFTER_ETA:
                with tx() as c:
                    cur = c.execute("select * from trips where id=%s for update", [t["id"]]).fetchone()
                    if cur["state"] in MOVING and cur["offline"]:
                        c.execute("select 1 from hospitals where id=%s for update", [cur["hospital_id"]])
                        release(c, cur)
                        c.execute("update trips set state='none',held=false,icu_held=false,hospital_id=null,plan=plan+1 where id=%s", [t["id"]])
                        log(c, "ReadyRoute", f"{t['code']} is 15 minutes past its arrival time and still offline. Its place is released.", t["id"])
        elif left <= 0:
            with tx() as c:
                n = c.execute("""update trips set state='door',node=(select node from hospitals where id=hospital_id),note='',plan=plan+1
                                 where id=%s and plan=%s and state=any(%s)""", [t["id"], t["plan"], list(MOVING)]).rowcount
                if n:
                    log(c, "Crew", f"{t['code']} arrived at Hospital {t['hospital_id']}.", t["id"])
        elif left <= 300 and not t["near_sent"]:
            with tx() as c:
                if c.execute("update trips set near_sent=true where id=%s and plan=%s and not near_sent", [t["id"], t["plan"]]).rowcount:
                    alert(c, t, "near")
                    log(c, "ReadyRoute", f"{t['code']} is 5 minutes away. Hospital {t['hospital_id']}: team to the door.", t["id"])


def worker():
    while True:
        try:
            housekeeping()
        except Exception:
            traceback.print_exc()
        time.sleep(.25)


def reset(speed=12.0):
    d = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    clock.set(speed, d + timedelta(hours=17, minutes=40))
    now = clock.now()
    with tx() as c:
        c.execute("truncate events,asks,closures,outcomes,alerts,requests,trips,offers,hospitals,settings restart identity cascade")
        for hid, area, icu, kept, total, offers, caps in SEED:
            node = area_node[area]
            lat, lon = map(float, roads.n[node])
            c.execute("insert into hospitals(id,area,lat,lon,node,caps,icu) values(%s,%s,%s,%s,%s,%s,%s)", [hid, area, lat, lon, node, caps, icu])
            for typ, (n, until) in offers.items():
                c.execute("insert into offers(hospital_id,type,count,expires) values(%s,%s,%s,%s)", [hid, typ, n, d + timedelta(hours=until)])
            for i in range(total):                           # recent history, so it counts almost fully
                c.execute("insert into outcomes(hospital_id,type,from_offer,kept,reason,at) values(%s,%s,true,%s,'',%s)",
                          [hid, caps[0], i < kept, now - timedelta(hours=i)])
        log(c, "ReadyRoute", "Demo data loaded.")
    refresh_roads()
    bump()


# ---------------------------------------------------------------- API
app = FastAPI(title="ReadyRoute")


class OfferIn(BaseModel):
    places: int = Field(ge=0, le=50)
    hours: float | None = Field(None, gt=0, le=24)
    conditions: str = Field("", max_length=80)


class TripIn(BaseModel):
    type: str = "cardiac"
    severity: str = Field("", max_length=20)
    age: str = Field("", max_length=20)
    place: str = "Kurla"
    lat: float | None = None
    lon: float | None = None
    bypass: bool = False


class MatchIn(BaseModel):
    key: str = Field(min_length=6, max_length=80)
    plan: int


class OutcomeIn(BaseModel):
    accepted: bool
    reason: str = Field("", max_length=60)


class ChooseIn(BaseModel):
    hospital: str
    reason: str = Field(min_length=2, max_length=80)


def ep(t):
    return t.timestamp() if t else None


def need(row, what):
    if not row:
        raise HTTPException(404, f"No such {what}")
    return row


def kind(typ):
    if typ not in TYPES:
        raise HTTPException(422, "Unknown emergency type")
    return TYPES[typ]["name"].lower()


@app.get("/api/state")
def state(v: int = 0):
    ver, now = version, clock.now()
    if v == ver:
        return Response(status_code=204)
    with pool.get() as c, c.transaction():
        c.execute("set transaction isolation level repeatable read read only")
        hs, asks = book(c), c.execute("select * from asks").fetchall()
        trips = c.execute("select * from trips order by id desc limit 12").fetchall()
        alerts = c.execute("select * from alerts where trip_id = any(%s) order by id", [[t["id"] for t in trips]]).fetchall()
        closures = c.execute("select * from closures order by id").fetchall()
        events = c.execute("select * from events order by id desc limit 40").fetchall()
        reasons = c.execute("select reason, count(*) n from outcomes where not kept and reason<>'' group by reason order by n desc").fetchall()
    return dict(
        v=ver, now=ep(now), speed=clock.speed, types=TYPES, areas={a: [float(x) for x in roads.n[area_node[a]]] for a in AREAS},
        spots=FLOOD_SPOTS, cover=cover, closures=closures, reasons=reasons,
        hospitals=[dict(id=h["id"], area=h["area"], lat=h["lat"], lon=h["lon"], caps=h["caps"], icu=h["icu"], icuUsed=h["icu_used"],
                        rel=h["rel"], matches=h["matches"], asks=[a["type"] for a in asks if a["hospital_id"] == h["id"]],
                        offers={k: dict(count=o["count"], used=o["used"], expires=ep(o["expires"]), paused=o["paused"], conditions=o["conditions"])
                                for k, o in h["offers"].items()}) for h in hs.values()],
        trips=[dict(id=t["id"], code=t["code"], track=t["track"], type=t["type"], severity=t["severity"], age=t["age"], vitals=t["vitals"],
                    place=t["place"], state=t["state"], plan=t["plan"], bypass=t["bypass"], hospital=t["hospital_id"], held=t["held"],
                    ranking=t["ranking"], why=t["why"], note=t["note"], offline=t["offline"], start=ep(t["leg_start"]), eta=ep(t["eta"]),
                    created=ep(t["created"]), closed=ep(t["closed"]), at=[float(x) for x in roads.n[t["node"]]],
                    route=[p[:3] for p in t["route"]] if t["state"] in MOVING else []) for t in trips],
        alerts=[dict(id=a["id"], trip=a["trip_id"], hospital=a["hospital_id"], kind=a["kind"], body=a["body"], created=ep(a["created"]),
                     opened=ep(a["opened"]), called=ep(a["called"]), escalated=ep(a["escalated"]), cancelled=a["cancelled"]) for a in alerts],
        events=[dict(at=ep(e["at"]), who=e["who"], msg=e["msg"], trip=e["trip_id"]) for e in events])


# --- hospital desk
@app.put("/api/hospitals/{hid}/offers/{typ}")
def put_offer(hid: str, typ: str, o: OfferIn):
    """Post, renew or change an offer. places = how many more patients the hospital will take."""
    name, now = kind(typ), clock.now()
    with tx() as c:
        h = need(c.execute("select * from hospitals where id=%s for update", [hid]).fetchone(), "hospital")
        if typ not in h["caps"]:
            raise HTTPException(422, "This hospital cannot treat that emergency")
        old = c.execute("select * from offers where hospital_id=%s and type=%s", [hid, typ]).fetchone()
        live = old and not old["paused"] and old["expires"] > now
        until = old["expires"] if live and o.hours is None else (old["expires"] if live else now) + timedelta(hours=o.hours or 2)
        c.execute("""insert into offers(hospital_id,type,count,expires,conditions) values(%s,%s,%s,%s,%s)
                     on conflict(hospital_id,type) do update set count=offers.used+excluded.count,expires=excluded.expires,
                     paused=false,conditions=excluded.conditions""", [hid, typ, o.places, until, o.conditions])
        c.execute("delete from asks where hospital_id=%s and type=%s", [hid, typ])
        log(c, f"Hospital {hid}", f"Hospital {hid} offers up to {o.places} {name} until {until.astimezone(IST):%H:%M}.")
    reconsider()
    return {"ok": True}


@app.post("/api/hospitals/{hid}/withdraw/{typ}")
def withdraw(hid: str, typ: str):
    name = kind(typ)
    with tx() as c:
        need(c.execute("select 1 from hospitals where id=%s for update", [hid]).fetchone(), "hospital")
        c.execute("""insert into offers(hospital_id,type,count,expires,paused) values(%s,%s,0,%s,true)
                     on conflict(hospital_id,type) do update set paused=true""", [hid, typ, clock.now()])
        log(c, f"Hospital {hid}", f"Hospital {hid} cannot take {name} patients now.")
    with pool.get() as c:                                    # same lock as a match, so no ambulance is missed
        hit = active(c, "and hospital_id=%s and type=%s and not bypass", [hid, typ])
    for t in hit:
        decide(t["id"], f"Hospital {hid} can no longer take this patient. New hospital found.", exclude=hid, plan=t["plan"])
    return {"rematched": [t["code"] for t in hit]}


@app.post("/api/hospitals/{hid}/icu/{delta}")
def icu(hid: str, delta: int):
    with tx() as c:
        need(c.execute("update hospitals set icu=greatest(icu_used,icu+%s) where id=%s returning id", [max(-1, min(1, delta)), hid]).fetchone(), "hospital")
    return {"ok": True}


@app.post("/api/alerts/{aid}/open")
def open_alert(aid: int, by: str = "desk"):
    with tx() as c:
        a = need(c.execute("update alerts set opened=%s where id=%s and opened is null returning *", [clock.now(), aid]).fetchone()
                 or c.execute("select * from alerts where id=%s", [aid]).fetchone(), "alert")
        log(c, "Dispatcher" if by == "dispatcher" else f"Hospital {a['hospital_id']}",
            f"Told Hospital {a['hospital_id']} by phone." if by == "dispatcher" else f"Hospital {a['hospital_id']} opened the alert.", a["trip_id"])
    return {"ok": True}


@app.post("/api/trips/{tid}/answer/{yes}")
def answer(tid: int, yes: bool):
    """A hospital without a live offer answers the request."""
    with pool.get() as c:
        t = need(c.execute("select * from trips where id=%s", [tid]).fetchone(), "trip")
    if t["state"] != "asking":
        raise HTTPException(409, "This trip is not waiting for an answer")
    if not yes:
        return withdraw(t["hospital_id"], t["type"])
    with tx() as c:
        cur = c.execute("select * from trips where id=%s for update", [tid]).fetchone()
        if cur["state"] != "asking" or cur["plan"] != t["plan"]:
            raise HTTPException(409, "The trip has changed")
        h = c.execute("select * from hospitals where id=%s for update", [t["hospital_id"]]).fetchone()
        take = TYPES[t["type"]]["icu"] and h["icu_used"] < h["icu"]
        if take:
            c.execute("update hospitals set icu_used=icu_used+1 where id=%s", [h["id"]])
        c.execute("update trips set state='matched',icu_held=%s,plan=plan+1,note='',why='The hospital said yes while you were driving.' where id=%s", [take, tid])
        c.execute("update alerts set opened=coalesce(opened,%s) where trip_id=%s and hospital_id=%s", [clock.now(), tid, h["id"]])
        log(c, f"Hospital {h['id']}", f"Hospital {h['id']} said yes to {t['code']}.", tid)
    return {"ok": True}


# --- crew
@app.post("/api/trips")
def new_trip(x: TripIn):
    kind(x.type)
    if x.lat is not None and x.lon is not None:
        node = roads.snap(x.lat, x.lon)
        if abs(roads.n[node][0] - x.lat) + abs(roads.n[node][1] - x.lon) > .03:
            raise HTTPException(422, "That place is outside the map area")
    elif x.place in AREAS:
        node = area_node[x.place]
    else:
        raise HTTPException(422, "Unknown place")
    now = clock.now()
    with tx() as c:
        t = c.execute("""insert into trips(code,track,type,severity,age,place,node,bypass,created,last_ping) values('',%s,%s,%s,%s,%s,%s,%s,%s,%s)
                         returning id""", [secrets.token_urlsafe(9), x.type, x.severity, x.age, x.place[:40], node, x.bypass, now, now]).fetchone()
        code = f"RR-{40 + t['id']}"
        c.execute("update trips set code=%s where id=%s", [code, t["id"]])
        log(c, "Crew", f"{code}: {'cardiac arrest or blocked airway' if x.bypass else TYPES[x.type]['name'].lower()} at {x.place[:40]}.", t["id"])
    return dict(id=t["id"], code=code, plan=0)


@app.post("/api/trips/{tid}/match")
def match(tid: int, x: MatchIn):
    return decide(tid, key=f"{tid}:{x.key}", plan=x.plan)


@app.post("/api/trips/{tid}/ping")
def ping(tid: int):
    with pool.get() as c:
        was = c.execute("select offline from trips where id=%s", [tid]).fetchone()
        c.execute("update trips set last_ping=%s,offline=false where id=%s", [clock.now(), tid])
    if was and was["offline"]:
        with tx() as c:
            log(c, "ReadyRoute", "The ambulance is back online.", tid)
    return {"ok": True}


@app.post("/api/trips/{tid}/vitals")
def vitals(tid: int, x: dict):
    text = str(x.get("vitals", ""))[:80].strip()
    with tx() as c:
        t = need(c.execute("select * from trips where id=%s for update", [tid]).fetchone(), "trip")
        if text != t["vitals"] and t["hospital_id"] and t["state"] in (*MOVING, "door"):
            t["vitals"] = text
            c.execute("update trips set vitals=%s where id=%s", [text, tid])
            alert(c, t, "vitals")
            log(c, "Crew", f"{t['code']} vitals: {text or 'cleared'}.", tid)
    return {"ok": True}


@app.post("/api/trips/{tid}/choose")
def choose(tid: int, x: ChooseIn):
    """The crew disagrees. The crew decides, and the reason is logged."""
    with pool.get() as c:
        need(c.execute("select 1 from hospitals where id=%s", [x.hospital]).fetchone(), "hospital")
        t = need(c.execute("select * from trips where id=%s", [tid]).fetchone(), "trip")
    if t["state"] not in (*MOVING, "none"):
        raise HTTPException(409, "The trip is not on the road")
    return decide(tid, only=x.hospital, reason=x.reason)


@app.post("/api/trips/{tid}/outcome")
def outcome(tid: int, x: OutcomeIn):
    now = clock.now()
    with tx() as c:
        t = need(c.execute("select * from trips where id=%s for update", [tid]).fetchone(), "trip")
        if t["state"] != "door":
            raise HTTPException(409, "The ambulance is not at a hospital door")
        hid = t["hospital_id"]
        c.execute("insert into outcomes(hospital_id,trip_id,type,from_offer,kept,reason,at) values(%s,%s,%s,%s,%s,%s,%s)",
                  [hid, tid, t["type"], t["held"], x.accepted, "" if x.accepted else x.reason or "No reason", now])
        if x.accepted:
            if TYPES[t["type"]]["icu"] and not t["icu_held"]:    # no offer was used, but the patient still fills a place
                t["icu_held"] = bool(c.execute("update hospitals set icu_used=icu_used+1 where id=%s and icu_used<icu", [hid]).rowcount)
            c.execute("update trips set state='done',closed=%s,icu_held=%s,plan=plan+1 where id=%s", [now, t["icu_held"], tid])
            log(c, "Crew", f"Hospital {hid} accepted {t['code']}." + (" Offer kept." if t["held"] else ""), tid)
            return {"ok": True}
        if not t["bypass"]:
            c.execute("select 1 from hospitals where id=%s for update", [hid])
            c.execute("""insert into offers(hospital_id,type,count,expires,paused) values(%s,%s,0,%s,true)
                         on conflict(hospital_id,type) do update set paused=true""", [hid, t["type"], now])
        log(c, "Crew", f"Hospital {hid} refused {t['code']}: {(x.reason or 'no reason').lower()}. Asked to stabilise.", tid)
    return decide(tid, f"Refused at Hospital {hid}. The next hospital has the alert.", exclude=hid)


@app.get("/api/track/{token}")
def track(token: str):
    """Family link: destination and arrival time only."""
    with pool.get() as c:
        t = need(c.execute("select t.*,h.area from trips t left join hospitals h on h.id=t.hospital_id where track=%s", [token]).fetchone(), "link")
    if t["closed"] and (clock.now() - t["closed"]).total_seconds() > 7200:
        raise HTTPException(404, "This link has expired")
    left = max(0, math.ceil((t["eta"] - clock.now()).total_seconds() / 60)) if t["eta"] and t["state"] in MOVING else None
    return dict(state=t["state"], hospital=t["hospital_id"], area=t["area"], minutes=left)


# --- dispatcher
@app.post("/api/closures")
def close_road(x: dict):
    try:
        name, lat, lon, radius = str(x["name"])[:60], float(x["lat"]), float(x["lon"]), min(600.0, max(80.0, float(x.get("radius", 260))))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(422, "A closure needs a name, lat and lon")
    with tx() as c:
        c.execute("insert into closures(name,lat,lon,radius) values(%s,%s,%s,%s)", [name, lat, lon, radius])
        log(c, "Dispatcher", f"Flooded: {name}. Roads there are closed.")
    refresh_roads()
    with pool.get() as c:
        trips = active(c)
    for t in trips:
        s = (clock.now() - t["leg_start"]).total_seconds()
        ahead = [p[3] for p in t["route"] if p[2] >= s]
        if not any(e in roads.blocked for e in zip(ahead, ahead[1:])):
            continue
        before, hid = t["eta"], t["hospital_id"]
        last5 = (before - clock.now()).total_seconds() <= 300
        decide(t["id"], "Road flooded ahead. Route changed.", plan=t["plan"], only=hid if last5 else None)
        with tx() as c:
            n = c.execute("select * from trips where id=%s", [t["id"]]).fetchone()
            if n["eta"] and n["hospital_id"] == hid:
                d = round((n["eta"] - before).total_seconds() / 60)
                c.execute("update trips set note=%s where id=%s", [f"Road flooded ahead. New route{f', {d} min longer' if d > 0 else ''}.", t["id"]])
                log(c, "ReadyRoute", f"{t['code']} takes a new route around the flood.", t["id"])
    bump()
    return {"ok": True}


@app.delete("/api/closures/{cid}")
def reopen(cid: int):
    with tx() as c:
        x = need(c.execute("delete from closures where id=%s returning name", [cid]).fetchone(), "closure")
        log(c, "Dispatcher", f"Reopened: {x['name']}.")
    refresh_roads()
    bump()
    return {"ok": True}


@app.post("/api/hospitals/{hid}/ask/{typ}")
def ask(hid: str, typ: str):
    name = kind(typ)
    with tx() as c:
        h = need(c.execute("select * from hospitals where id=%s", [hid]).fetchone(), "hospital")
        if typ not in h["caps"]:
            raise HTTPException(422, "This hospital cannot treat that emergency")
        c.execute("insert into asks values(%s,%s,%s) on conflict do nothing", [hid, typ, clock.now()])
        log(c, "Dispatcher", f"Asked Hospital {hid} for a {name} offer.")
    return {"ok": True}


# --- demo controls
@app.post("/api/demo/speed/{x}")
def speed(x: float):
    clock.set(max(0, min(120, x)))
    bump()
    return {"speed": clock.speed}


@app.post("/api/demo/advance/{seconds}")
def advance(seconds: float):
    """Move the demo clock forward by hand. Used to record the video."""
    clock.set(at=clock.now() + timedelta(seconds=max(0, min(600, seconds))))
    bump()
    return {"now": clock.now().timestamp()}


@app.post("/api/demo/reset")
def demo_reset():
    reset()
    return {"ok": True}


PAGES = {"": "index", "crew": "crew", "desk": "desk", "dispatch": "dispatch", "track": "track"}


@app.get("/")
@app.get("/{page}")
def page(page: str = ""):
    if page not in PAGES:
        raise HTTPException(404)
    return FileResponse(HERE / "static" / f"{PAGES[page]}.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


def start():
    global roads, area_node
    load_config()
    roads = Roads()
    area_node = {a: roads.snap(*p) for a, p in AREAS.items()}
    try:
        open_database()
    except psycopg.OperationalError as e:
        sys.exit(f"\nCould not open PostgreSQL. Check the password in {HERE / 'config.env'}\n\n{e}")
    reset()
    threading.Thread(target=worker, daemon=True).start()


if __name__ == "__main__":
    import uvicorn
    start()
    port = int(os.environ.get("PORT", 8000))
    print(f"\nReadyRoute is running. Open http://localhost:{port}\n")
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=port, log_level="warning")
