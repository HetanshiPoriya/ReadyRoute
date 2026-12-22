# ReadyRoute, version 3
**Golden-Hour Ambulance Routing and Hospital Pre-Alert, Mumbai | Singularity 2.0, PS-01**

> **Hospitals say yes before the emergency happens.**

This replaces versions 1 and 2. Section 12 lists what was wrong and what changed.

## 1. The idea

Today the question "can you take this patient?" is asked **during** the emergency. ReadyRoute asks it **before** any patient exists.

Each hospital posts a **standing offer** for the next few hours:

> *"Until 8 pm, we will take up to 2 adult stroke patients."*

When an ambulance needs a stroke hospital, the yes already exists. The crew leaves with a confirmed destination, and the hospital gets an alert instead of a question.

| | Bed dashboard | Asking during the trip | **Standing offer** |
|---|---|---|---|
| What it says | "We have 2 beds" | "Wait, we will check" | **"We will take 2 patients"** |
| When the hospital decides | Never really agrees | During the emergency | **Before it** |
| If the desk is silent | Nobody knows | Crew is unsure | **The offer stands until it expires or is withdrawn** |
| Old data | Looks the same as new | Not applicable | **Expires by itself** |

## 2. How it works

1. **Offer.** At shift start and every 2 hours, the hospital confirms its offers with one tap or a keypad call. Each offer has an emergency type, a count, conditions and an expiry time.
2. **Match.** The crew taps the emergency type. ReadyRoute picks the hospital with the lowest expected time and uses one place from its offer.
3. **Alert.** The hospital gets the pre-alert immediately. It does nothing if all is well, or taps **Cannot take** if something changed.
4. **Switch.** If the offer is withdrawn, ReadyRoute picks the next best offer from the ambulance's current position.
5. **Learn.** On arrival the crew taps **Accepted** or **Refused**. Hospitals that keep their offers earn a higher reliability score.

### What an offer does and does not mean

| Term | Exact meaning |
|---|---|
| **Offer** | A promise to accept a number of patients until a set time. **No bed is locked or kept empty** |
| **Match** | One place in the offer is used for this ambulance. The hospital is told at once |
| **Shared ICU limit** | All offers of one hospital draw from the same ICU places. "2 stroke + 2 trauma" with 1 ICU bed can accept only **1** patient |
| **Withdrawal** | The hospital can pause at any time, for example when a walk-in takes the last bed |
| **Expiry** | An offer that is not renewed becomes **unknown**, not "ready" |
| **No offer** | Never a reason to turn a patient away. The duty to give emergency care stays the same |

## 3. Choosing the hospital

**Step 0: bypass.** Ongoing cardiac arrest or an airway the crew cannot manage goes to the **nearest emergency department**. No matching. *(A doctor must confirm this rule. In London's ARREST trial, taking resuscitated patients without ST elevation to a specialist centre did not reduce deaths [1].)*

**Step 1: capability.** Remove hospitals that can never treat this emergency.

**Step 2: status.** Each remaining hospital is one of:

| Status | Meaning | Starting chance of acceptance |
|---|---|---|
| **Live** | Valid offer with places left | 85% |
| **Unknown** | No offer, expired offer or no connection | 50% |
| **Not ready** | Recently paused or refused | 20% |

These are starting guesses. They are corrected by real arrivals.

**Step 3: expected time.** Pick the lowest:

```text
expected time = travel time
              + (1 - chance of acceptance) x (delay if refused + time to next best hospital)
```

An unknown hospital is **not thrown out**. It is treated as a risk and contacted at once if chosen. This matters: an early version of our test ignored unknown hospitals and averaged 43 minutes, against about 30 after the scoring was corrected.

**Step 4: stay stable.** Change hospital only if the current one withdraws or refuses, its road closes, or another saves at least 5 minutes. In the last 5 minutes, only a refusal changes the plan.

**Output:** hospital, ETA, status, reason, and the next best option.

### Emergency needs

| Emergency | Needs |
|---|---|
| Stroke | CT, stroke team, ICU. Mark clot-removal centres separately |
| Heart attack | Cath lab, cardiologist, cardiac ICU |
| Major trauma | Trauma surgeon, neurosurgeon, blood, operating theatre, ICU |
| Obstetric | Obstetrician, operating theatre, blood, newborn care |
| Breathing failure | Oxygen, ventilator, ICU |
| Child, burns or poisoning | Children's ICU, burns unit or toxicology support |
| Unknown | Full emergency department with ICU. Never delay departure to fill in details |

*Written from general knowledge. A doctor must review it.*

## 4. Second new feature: gap map

Because offers exist before patients, ReadyRoute can see a problem **before anyone is hurt**:

> *"From 6 pm, no hospital within 25 minutes of Govandi has a live stroke offer."*

The control room can then ask nearby hospitals to open an offer. BMC also gets a record of where and when Mumbai has no cover. **We have not tested the benefit of this feature.**

## 5. System flow

```mermaid
flowchart TD
    subgraph BEFORE["BEFORE ANY EMERGENCY"]
        O["Hospital posts offer<br/>type, count, conditions, expiry"] --> S["Offer book<br/>live, unknown, not ready"]
        S --> G["Gap map<br/>areas with no live offer"]
        G -- "please open an offer" --> O
    end

    C["Crew: GPS + 3 taps"] --> Z{"Cardiac arrest or<br/>unmanageable airway?"}
    Z -- Yes --> N["Nearest emergency department<br/>+ phone alert"]
    Z -- No --> R["Lowest expected time<br/>flood-aware travel + refusal risk"]
    S --> R
    R --> L{"Live offer?"}
    L -- Yes --> M["MATCH<br/>one place used, crew has a yes"]
    L -- No --> Q["Drive and ask<br/>app, then call, then dispatcher"]
    Q -- Yes --> M
    Q -- "No" --> R
    M --> P["Pre-alert to hospital"]
    P --> W{"Hospital withdraws<br/>or road closes?"}
    W -- Yes --> R
    W -- No --> A{"At the door"}
    A -- Accepted --> K["Offer kept"]
    A -- Refused --> F["Log reason, match next hospital,<br/>send it the pre-alert"]
    K --> U["Update reliability"]
    F --> U
    U --> S
```

## 6. Pre-alert

**Contents:** trip code, emergency type, age band, vitals, needs, ETA. No name, phone number or address.

| When | What is sent |
|---|---|
| On match | Full pre-alert |
| Vitals change meaningfully | New vitals |
| ETA moves by more than 3 minutes | New ETA |
| 5 minutes away | "Team to the door" notice |

**If the alert is not opened in 60 seconds:** automatic call. **After 2 minutes:** the dispatcher phones. The ambulance keeps moving throughout.

## 7. When things go wrong

| Situation | Response |
|---|---|
| ICU fills up, doctor leaves or machine fails | Desk withdraws, ambulance is re-matched |
| **Refused at the door** | Crew taps **Refused** and a reason. The next hospital gets the pre-alert at once. The first hospital is asked to stabilise |
| Hospital has no feed | Status is unknown: request, then call, then dispatcher |
| Two ambulances, one place | The database lets only one take it. The other is re-matched |
| Road floods | Closed area is removed from routing and ETA is recalculated |
| Ambulance loses signal | Phone keeps the destination, route and next option |
| Server hears nothing for 90 seconds | Trip is marked offline and the dispatcher calls. The match is kept until ETA + 15 minutes |
| ReadyRoute is down | Crew follows normal 108 procedure |
| Crew disagrees | Crew decides. Reason is logged |

## 8. Users

| User | Does | Gets |
|---|---|---|
| **Crew** | 3 taps, then Accepted or Refused | One destination with "yes" already given |
| **Dispatcher** | Handles exceptions only | Trips with no yes, offline trips, gap map |
| **Hospital desk** | Renews offers, withdraws when needed | Alerts instead of repeated questions |
| **Specialist** | Nothing new. The duty roster and on-call list feed the offer | A call only for a matched patient |
| **Family** | Nothing | Destination and ETA from the crew. SMS link is a later feature |
| **BMC, 108** | Onboards hospitals | Gap map and refusal reasons |

**Why hospitals would join:** they set their own limits, answer far fewer urgent questions and get earlier warning. Reliability scores are shown privately, not as a public ranking. **This is our biggest unproven assumption.**

## 9. Technology

| Part | Choice | Why |
|---|---|---|
| Crew app | React Native | Background GPS and reliable alerts |
| Hospital and dispatcher | React web app | Runs on existing computers |
| Backend | FastAPI + WebSocket | Live updates |
| Record of offers and trips | PostgreSQL + PostGIS | Nothing is lost if the cache restarts |
| Fast copy and events | Redis | Quick reads and notifications. Losing it loses no data |
| Routing | GraphHopper + OpenStreetMap | Can avoid flooded areas for each request |

### 9.1 One match, step by step

Everything below happens in **one database transaction**. Either all of it is saved, or none of it.

```mermaid
sequenceDiagram
    participant P as Crew phone
    participant T as ReadyRoute API
    participant D as PostgreSQL
    participant S as Alert sender
    participant H as Hospital desk

    P->>T: Match (request key, trip, plan number)
    T->>T: Rank hospitals by expected time
    T->>D: match_trip(ranked list)
    Note over D: 1. Same key seen before? Return the same answer<br/>2. Old plan number? Ignore<br/>3. Lock one hospital, check offer and ICU limit<br/>4. Take one place, update trip, save alert
    D-->>T: Hospital and new plan number
    T-->>P: Go to hospital B
    S->>D: Read unsent alerts
    S->>H: Pre-alert
    H-->>S: Opened
    Note over S,H: Not opened in 60 s: call. After 2 min: dispatcher
```

### 9.2 Problems the design solves

| Problem | Technique |
|---|---|
| Two ambulances take the last place | Hospital row is locked while its place is taken |
| Stroke and trauma offers promise the same ICU bed | One shared ICU limit for each hospital |
| Bad network makes the phone send twice | Request key: the same request returns the same answer |
| A late reply from an old plan changes the new one | Plan number rises with every change, and old numbers are ignored |
| Server crashes after matching but before alerting | Alert is saved in the same transaction (**outbox**) and sent afterwards |
| Two trips wait for each other forever (deadlock) | A trip never keeps one hospital locked while trying another |
| Ambulance changes hospital | Old place is given back once, unless that hospital withdrew |
| Hospital withdraws at the same moment as a match | Both use the same lock, so no ambulance is missed |

### 9.3 Reliability score

```text
chance = (8.5 + kept offers) / (10 + all offers used)
```

A new hospital starts at 85%. Its own record gradually takes over after about 10 matches. Recent results count more: a result loses half its weight every 14 days, so a bad week is not held against a hospital forever. This is a statistical estimate, **not deep learning**, and crews can see the reason for it.

### 9.4 Main API calls

| Call | Used by | Purpose |
|---|---|---|
| `PUT /hospitals/{id}/offers/{type}` | Hospital | Post or renew: count, ICU places, expiry |
| `POST /hospitals/{id}/withdraw` | Hospital | Pause an offer and re-match its ambulances |
| `POST /trips` | Crew | Start a trip: location, type, severity, age band |
| `POST /trips/{id}/match` | Crew | Get a hospital. Needs request key and plan number |
| `POST /trips/{id}/outcome` | Crew | Accepted, or refused with a reason |
| `WS /live` | All | Changes sent to screens |

### 9.5 What has been built and tested

The matching core is written and was tested on a real PostgreSQL 16 database (`readyroute.sql`, `test_core.py`).

| Test | Result |
|---|---|
| 200 ambulances compete for 2 places | Exactly 2 matched |
| 4 places offered, 1 ICU bed, 100 ambulances | Exactly 1 matched |
| Same request sent 40 times | 1 place used |
| 100 trips matching and changing at once, 5 rounds | All counts correct, no deadlock |
| Hospital withdraws during matching | Every affected ambulance found |
| Speed: 3,000 matches, 20 at a time | About **8 ms** typical, and 95% finished within **23 ms** |

Speed is for the database only, on one machine. It excludes the network, routing and hospital response. **The API, apps and routing are not built yet.**

## 10. Simulation

We simulated 12 random cities with 30 hospitals and about 25,000 trips for each method. Every method saw the **same patients, bed changes and staff behaviour**. **All inputs are assumptions. These are not Mumbai results.**

| Method | Minutes to a hospital that accepts | Turned away at least once | Urgent questions per trip | Left with a yes |
|---|---|---|---|---|
| Nearest hospital | 48.5 | 70% | 0 | 0% |
| Nearest capable | 39.8 | 45% | 0 | 0% |
| Live dashboard | 37.0 | 39% | 0 | 0% |
| Ask during trip | 31.2 | 22% | 1.87 | 0% |
| Ask + backup (version 1) | 31.2 | 21% | 2.84 | 0% |
| **ReadyRoute standing offers** | **30.5** | **17%** | **0.44** | **60%** |

**What we can claim (simulated)**
- About **6 minutes faster** than a live dashboard, and 18 minutes faster than going to the nearest hospital.
- **About 75% fewer urgent questions** to hospitals than asking during each trip.
- **60% of crews left with a yes**, against none for the other methods.

**What we cannot claim**
- It is **not faster than asking during the trip**. The difference was only about 0.6 minutes, and it disappeared in several of the harder conditions below.
- Backups arranged in advance gave **no time benefit**, so they are no longer the headline.

**When conditions are worse**

| Condition | Left with a yes | Questions per trip | Compared with asking |
|---|---|---|---|
| ICUs near full | 47% | 1.07 | Same time |
| Half of hospitals join | 25% | 1.35 | Same time |
| A quarter join | 12% | 1.72 | Same time |
| Staff often forget to update | 49% | 0.58 | Same time |

So the benefit grows as more hospitals join, and a slow start does no harm. Offer renewals every 2 hours are routine work and are not counted as urgent questions. The dashboard method needs the same routine updates.

## 11. Data, privacy and build

| Data | Status |
|---|---|
| Roads, hospital locations | Real: OpenStreetMap |
| Hospital capability | Compiled by hand, then verified |
| Offers, beds, trips, traffic | **Simulated** |
| Flooding | IIT Bombay reports water levels at 9 stations [2]. A water level is not a road closure, so closed areas are **simulated** |
| BMC bed dashboard | In trials in April 2026 [3]. We found no confirmed feed |
| 108 connection | Needs a partnership |

**Privacy:** trip code for handover, a secure link instead of patient details in WhatsApp, role-based access, encryption, short storage and an audit log. The design follows the DPDP Act, 2023. Its main duties, including section 7, start in **mid-May 2027** [4]. Section 7(f) allows emergency use without consent but does not remove security duties.

**18-hour MVP** (matching core is ready)
1. Hospital screen: post, pause and withdraw offers
2. Matching with live, unknown and not ready
3. Crew screen: 3 taps, route, Accepted or Refused
4. Live withdrawal and one flood closure

**Later:** gap map automation, keypad calls, WhatsApp, family link.

**Demo (2 minutes):** two hospitals post offers → stroke case matches instantly → hospital withdraws, ambulance re-matches → flood closes a road, route changes → refusal at the door sends the alert to the next hospital.

**New city:** change the map, hospital list and emergency rules. The matching logic stays the same.

## 12. Self-audit: what was wrong in version 1

| Problem | Fix |
|---|---|
| Plan A's bed was "held" without the hospital saying yes | Offers are defined exactly. No bed is locked |
| Main idea (backup in advance) was barely better in testing | Replaced after a fair test showed no time benefit |
| Each method was tested on different random patients | Same patients and events for every method |
| No fair baselines | Added nearest, capable, dashboard and ask-only |
| 40+ minute times looked odd | Beds in the old test were nearly always full, speed was 18 km/h, and longer trips fail more often. Now measured from pickup |
| Unknown status had no rule | Three statuses, scored by risk |
| Cardiac arrest missing | Bypass rule added |
| No pre-alert schedule, refusal-at-door flow or offline detection | Sections 6 and 7 |
| Offers could promise the same ICU bed twice (version 2) | Shared ICU limit |
| Matching could deadlock, and old places were not returned (found by testing) | Fixed and tested |
| Hospitals changed too easily | Stability rule added |
| Doctor QR check-in would be forgotten | Duty roster and on-call list |
| Redis was the only record of holds | PostgreSQL is the record |
| OSRM and web app limits | GraphHopper and React Native |
| DPDP wording implied it was fully in force | Corrected |
| Risk separation and shared claims showed no clear benefit | Removed |

## 13. Novelty: what to say

**Already exists, so do not claim:** live capacity systems such as Germany's IVENA [5], hospital accept or decline apps, expiring holds, and fixed automatic-acceptance rules at some US hospitals [6].

**Our combination:** offers that are **limited in number, renewed each shift, expire by themselves, are matched automatically across 108, BMC and private fleets, and are scored by whether they were kept.** We found no system that does all of this, but our search was short. Say **"to our knowledge"**.

## 14. Judge questions

**How is this different from a bed dashboard?**
A dashboard reports a bed. An offer is a decision to accept a patient.

**What if the hospital breaks its offer?**
The ambulance is re-matched, the reason is logged and that hospital's reliability falls.

**Do you block beds?**
No. A walk-in can take the bed and the hospital withdraws the offer.

**Is it faster?**
Than dashboards, yes in simulation. Than calling hospitals, no: it is equally fast, with about 75% fewer urgent questions and a yes before departure.

**What is your biggest risk?**
Hospitals may not post offers. ReadyRoute then falls back to asking, so it is no worse than that method.

**Does your Mumbai figure prove the need?**
Partly. In a 2014 study at one hospital, 829 of 1,181 major trauma patients came through another hospital [7]. The authors linked worse survival to transfer, probably because of poor first care, and not to time. It shows why the right first hospital matters. It does not prove that beds were refused.

## Sources

1. ARREST trial: https://pmc.ncbi.nlm.nih.gov/articles/PMC10877072
2. IIT Bombay flood platform: https://www.business-standard.com/india-news/iit-bombay-creates-platform-for-real-time-mumbai-rainfall-flood-forecast-124071600800_1.html
3. BMC dashboard trial: https://apacnewsnetwork.com/2026/04/mumbai-tests-live-hospital-bed-dashboard-to-tackle-emergency-admission-delays/
4. DPDP start dates: https://webiis08.mondaq.com/india/data-protection/1706878/indias-digital-personal-data-protection-act-phased-rollout-and-key-compliance-milestones
5. IVENA in Munich: https://old.efcni.org/?p=741
6. US automatic acceptance: https://www.jems.com/operations/continuation-of-care-policy-time-critical-diagnoses/
7. Mumbai trauma study: https://pmc.ncbi.nlm.nih.gov/articles/PMC5525481
