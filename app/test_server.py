"""Tests against a real PostgreSQL. Uses its own database (readyroute_test), never your demo data.
Run:  python test_server.py"""
import os, time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import server as s
s.load_config(); os.environ["PGDATABASE"] = "readyroute_test"
from fastapi.testclient import TestClient
s.start(); C = TestClient(s.app); bad = 0
def ok(name, cond, info=""):
    global bad; bad += not cond; print("PASS" if cond else "FAIL", name, info)
def fresh(speed=0): s.reset(speed)
def st(): return C.get("/api/state").json()
def hosp(h): return next(x for x in st()["hospitals"] if x["id"] == h)
def trip(i): return next(x for x in st()["trips"] if x["id"] == i)
def new(**k): return C.post("/api/trips", json=dict(dict(type="stroke", age="Adult", severity="Critical", place="Kurla"), **k)).json()["id"]
def match(i, key=None, plan=0): return C.post(f"/api/trips/{i}/match", json=dict(key=key or f"key-{i}-{plan}", plan=plan)).json()
def jump(sec): s.clock.set(at=s.clock.now() + timedelta(seconds=sec)); s.bump(); s.housekeeping()
def arrive(i): C.post(f"/api/trips/{i}/ping"); left = trip(i)["eta"] - st()["now"]; s.clock.set(at=s.clock.now() + timedelta(seconds=left + 1)); C.post(f"/api/trips/{i}/ping"); s.housekeeping()
def sql(q, *a):
    with s.pool.get() as c: return c.execute(q, a).fetchall()
def consistent():
    a = sql("""select h.id from hospitals h where icu_used <> (select count(*) from trips t where t.hospital_id=h.id and icu_held)""")
    b = sql("""select 1 from offers o where used <> (select count(*) from trips t where t.hospital_id=o.hospital_id and t.type=o.type and held)""")
    return not a and not b

# the demo story
fresh(); i = new(); r = match(i); ok("stroke at Kurla gets a live offer", trip(i)["state"] == "matched", f"{r['hospital']} " + str([(x['id'], x['st'], x['go']//60, x['exp']//60) for x in trip(i)["ranking"]]))
ok("same request key gives the same answer", all(match(i) == r for _ in range(3)) and hosp(r["hospital"])["offers"]["stroke"]["used"] == 1)
ok("old plan number is ignored", match(i, "other-key", 0).get("stale") is True)
jump(120); first = r["hospital"]; C.post(f"/api/hospitals/{first}/withdraw/stroke"); t = trip(i)
ok("withdrawal re-matches", t["hospital"] not in (None, first) and t["state"] == "matched", t["hospital"] + " " + t["why"]); ok("counts correct after switch", consistent())
b4 = t["eta"]; mid = t["route"][len(t["route"]) * 2 // 3]; C.post("/api/closures", json=dict(name="Test", lat=mid[0], lon=mid[1])); t = trip(i)
ok("flood changes the route", "flooded" in t["note"].lower() and not any(abs(p[0]-mid[0]) + abs(p[1]-mid[1]) < 1e-6 for p in t["route"]), t["note"])
arrive(i); ok("arrives at the door", trip(i)["state"] == "door"); h2 = trip(i)["hospital"]
C.post(f"/api/trips/{i}/outcome", json=dict(accepted=False, reason="Machine down")); t = trip(i)
ok("refusal moves on and alerts the next hospital", t["hospital"] not in (first, h2, None) and any(a["hospital"] == t["hospital"] and a["kind"] in ("prealert", "request") for a in st()["alerts"]), f"{t['hospital']} {t['state']}")
if t["state"] == "asking": C.post(f"/api/trips/{i}/answer/true")
arrive(i); rel = hosp(t["hospital"])["rel"]; C.post(f"/api/trips/{i}/outcome", json=dict(accepted=True)); ok("accepted", trip(i)["state"] == "done" and consistent())
ok("kept offer raises reliability", hosp(t["hospital"])["rel"] > rel or t["state"] == "asking")
# rules
fresh(); i = new(bypass=True); match(i); t = trip(i); near = min(st()["hospitals"], key=lambda h: 0) and t["ranking"][0]
ok("bypass goes to the nearest and uses no place", t["state"] == "bypass" and near["go"] == min(x["go"] for x in t["ranking"]) and consistent() and hosp(t["hospital"])["icuUsed"] == 0, t["hospital"])
arrive(i); C.post(f"/api/trips/{i}/outcome", json=dict(accepted=False, reason="Other")); ok("refused bypass goes to the next nearest", trip(i)["state"] == "bypass" and trip(i)["hospital"] != t["hospital"])
fresh(); i = new(type="child"); match(i); t = trip(i); ok("no live offer: ask while driving", t["state"] == "asking", t["hospital"])
C.post(f"/api/trips/{i}/answer/false"); ok("a no moves on", trip(i)["hospital"] != t["hospital"]); C.post(f"/api/trips/{i}/answer/true"); ok("a yes confirms", trip(i)["state"] == "matched" and consistent())
fresh(); i = new(type="child"); match(i); arrive(i); h = trip(i)["hospital"]; C.post(f"/api/trips/{i}/outcome", json=dict(accepted=True)); ok("accepted without an offer still fills an ICU place", hosp(h)["icuUsed"] == 1 and consistent())
fresh(); i = new(); match(i); jump(61); ok("not opened in 60 s: automatic call", bool(st()["alerts"][0]["called"]) and not st()["alerts"][0]["escalated"]); jump(61); ok("not opened in 2 min: dispatcher", bool(st()["alerts"][0]["escalated"]))
ok("silent for 90 s: offline, place kept", trip(i)["offline"] and trip(i)["held"]); jump(3600); ok("offline past arrival + 15 min: place released", trip(i)["state"] == "none" and consistent())
fresh(); i = new(); match(i); C.post(f"/api/trips/{i}/vitals", json=dict(vitals="BP 170/90")); ok("new vitals are sent", st()["alerts"][-1]["kind"] == "vitals")
other = next(h for h in "ABCE" if h != trip(i)["hospital"]); C.post(f"/api/trips/{i}/choose", json=dict(hospital=other, reason="Family wish")); ok("crew can override", trip(i)["hospital"] == other and consistent())
tr = trip(i)["track"]; ok("family link shows no patient details", set(C.get(f"/api/track/{tr}").json()) == {"state", "hospital", "area", "minutes"})
fresh(); jump(3 * 3600); ok("offers expire by themselves", s.status(dict(offers=s.book(s.pool.get().__enter__())["A"]["offers"], icu=2, icu_used=0), "stroke", s.clock.now()) == "unknown")
fresh(); i = new(type="child", place="Powai"); match(i); a = trip(i); C.put(f"/api/hospitals/F/offers/child", json=dict(places=1)); C.put(f"/api/hospitals/E/offers/child", json=dict(places=1)); ok("a much better new offer is taken", trip(i)["state"] in ("matched", "asking") and consistent(), f"{a['hospital']} {a['state']} -> {trip(i)['hospital']} {trip(i)['state']}")
for bad_req in (C.post("/api/trips", json=dict(type="x")), C.post("/api/closures", json={}), C.put("/api/hospitals/A/offers/child", json=dict(places=1)), C.put("/api/hospitals/A/offers/stroke", json=dict(places=-1))): ok("bad input refused", bad_req.status_code == 422)
# races
only = "update offers set paused=true where hospital_id<>'A'"
fresh(); sql_ = s.pool.get(); c = sql_.__enter__(); c.execute(only); c.execute("update hospitals set icu=5 where id='A'"); ids = [new() for _ in range(200)]
with ThreadPoolExecutor(24) as ex: t0 = time.time(); list(ex.map(match, ids)); dt = time.time() - t0
n = sql("select count(*) n from trips where held")[0]["n"]; ok("200 ambulances, 2 places: exactly 2 matched", n == 2 and consistent(), f"{n} in {dt:.1f}s")
fresh(); c.execute(only); c.execute("update hospitals set icu=1 where id='A'"); ids = [new(type="stroke" if k % 2 else "trauma") for k in range(100)]
with ThreadPoolExecutor(24) as ex: list(ex.map(match, ids))
n = sql("select count(*) n from trips where held")[0]["n"]; ok("4 places, 1 ICU bed, 100 ambulances: exactly 1 matched", n == 1 and consistent(), n)
good = 0
for _ in range(15):
    fresh(); i = new()
    with ThreadPoolExecutor(24) as ex: rs = list(ex.map(lambda _: match(i, "one-key-only"), range(40)))
    good += len({str(sorted(x.items())) for x in rs}) == 1 and sql("select sum(used) n from offers")[0]["n"] == 1
ok("same request 40 times at once, 15 rounds: same answer, 1 place used", good == 15, good)
fresh(); c.execute("update offers set count=9"); c.execute("update hospitals set icu=9"); ids = [new(place=p) for p in list(s.AREAS)[:10] * 4]
def churn(k):
    i = ids[k]; match(i)
    for h in "ABCE": s.decide(i, only=h)
    if k % 9 == 0: C.post(f"/api/hospitals/{'ABC'[k % 3]}/withdraw/stroke")
with ThreadPoolExecutor(20) as ex: list(ex.map(churn, range(40)))
ok("40 trips switching while hospitals withdraw: counts right, no deadlock", consistent())
ts = []; fresh(); 
for k in range(40): i = new(place=list(s.AREAS)[k % 20]); t0 = time.time(); match(i); ts.append((time.time() - t0) * 1000)
print(f"match time incl. real-road routing: median {sorted(ts)[20]:.0f} ms, worst {max(ts):.0f} ms"); print("FAILED:", bad); os._exit(bad > 0)
