"""Real Mumbai roads (OpenStreetMap) and flood-aware shortest routes.

Build the graph once from an Overpass export:  python roads.py build osm.json
"""
import json
import math
import sys
import threading
from pathlib import Path

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components, dijkstra

DATA = Path(__file__).parent / "data" / "roads.json"
# Assumed average speeds in km/h for an ambulance in evening traffic. Not measured.
SPEED = {"motorway": 45, "trunk": 34, "primary": 27, "secondary": 23, "tertiary": 19}


def metres(lat1, lon1, lat2, lon2):
    k = math.cos(math.radians(19.06))
    return np.hypot((lat1 - lat2) * 110_900, (lon1 - lon2) * 111_320 * k)


def build(src):
    raw = json.load(open(src, encoding="utf8"))["elements"]
    pos = {e["id"]: (e["lat"], e["lon"]) for e in raw if e["type"] == "node"}
    edges = {}
    for w in (e for e in raw if e["type"] == "way"):
        tags = w.get("tags", {})
        kind = tags["highway"].replace("_link", "")
        one = tags.get("oneway", "yes" if kind == "motorway" or tags.get("junction") == "roundabout" else "no")
        ids = [n for n in w["nodes"] if n in pos]
        for a, b in zip(ids, ids[1:]):
            sec = float(metres(*pos[a], *pos[b])) / (SPEED[kind] / 3.6)
            for u, v, ok in ((a, b, one != "-1"), (b, a, one not in ("yes", "true", "1"))):
                if ok and u != v:
                    edges[u, v] = min(sec, edges.get((u, v), 1e9))
    ids = sorted({n for e in edges for n in e})
    ix = {n: i for i, n in enumerate(ids)}
    e = [(ix[a], ix[b], max(s, .05)) for (a, b), s in edges.items()]
    m = csr_matrix(([x[2] for x in e], ([x[0] for x in e], [x[1] for x in e])), shape=(len(ids),) * 2)
    _, lab = connected_components(m, connection="strong")   # keep only places you can both reach and leave
    big = np.bincount(lab).argmax()
    new = {o: i for i, o in enumerate(np.flatnonzero(lab == big))}
    out = {"nodes": [[round(c, 6) for c in pos[ids[o]]] for o in new],
           "edges": [[new[a], new[b], round(s, 2)] for a, b, s in e if a in new and b in new]}
    DATA.write_text(json.dumps(out, separators=(",", ":")))
    print(f"{len(out['nodes'])} junctions and bends, {len(out['edges'])} road pieces")


class Roads:
    def __init__(self):
        d = json.loads(DATA.read_text())
        self.n = np.array(d["nodes"])
        e = np.array(d["edges"])
        self.u, self.v, self.s = e[:, 0].astype(int), e[:, 1].astype(int), e[:, 2]
        self.lock = threading.Lock()
        self.close([])

    def _near_edges(self, lat, lon, radius):
        """Road pieces that pass within radius metres of a point."""
        k = 111_320 * math.cos(math.radians(19.06))
        a = np.c_[(self.n[self.u, 1] - lon) * k, (self.n[self.u, 0] - lat) * 110_900]
        b = np.c_[(self.n[self.v, 1] - lon) * k, (self.n[self.v, 0] - lat) * 110_900]
        d = b - a
        t = np.clip(-(a * d).sum(1) / np.maximum((d * d).sum(1), 1e-9), 0, 1)
        return np.hypot(*(a + d * t[:, None]).T) <= radius

    def close(self, closures):
        """closures: list of (lat, lon, radius_m). Rebuilds the usable road network."""
        bad = np.zeros(len(self.u), bool)
        for c in closures:
            bad |= self._near_edges(*c)
        g = csr_matrix((self.s[~bad], (self.u[~bad], self.v[~bad])), shape=(len(self.n),) * 2)
        with self.lock:
            self.g, self.trees = g, {}                     # routes are remembered until a road closes
            self.blocked = {(int(a), int(b)) for a, b in zip(self.u[bad], self.v[bad])}

    def snap(self, lat, lon):
        return int(metres(self.n[:, 0], self.n[:, 1], lat, lon).argmin())

    def tree(self, node):
        """Seconds from node to everywhere, and how to get there."""
        with self.lock:
            g, trees = self.g, self.trees
        if node not in trees:
            if len(trees) > 300:
                trees.clear()
            trees[node] = t = dijkstra(g, indices=node, return_predecessors=True)
            return t
        return trees.get(node) or dijkstra(g, indices=node, return_predecessors=True)

    def matrix(self, nodes):
        return [self.tree(n)[0] for n in nodes]

    def path(self, tree, target):
        dist, prev = tree
        if not np.isfinite(dist[target]):
            return None
        p = [target]
        while prev[p[-1]] >= 0:
            p.append(int(prev[p[-1]]))
        p.reverse()
        return p


if __name__ == "__main__" and sys.argv[1:2] == ["build"]:
    build(sys.argv[2])
