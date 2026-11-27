#!/usr/bin/env python3
"""Build terrain.json — the static OSM terrain snapshot the game loads at startup.

The game used to run one huge Overpass query from every player's browser on
every load. Public Overpass servers regularly time out on it, which blocked
anyone from joining. This script downloads the same data once, in small
per-feature / per-tile queries, runs the same extraction the game did
(woods, water, rivers/streams, bridges, urban anchor points) and writes the
result to terrain.json next to index.html.

Usage (Python 3.8+, standard library only):
    python tools/build_terrain.py                 # fetch + build
    python tools/build_terrain.py --cache DIR     # reuse/keep raw tiles in DIR

Data © OpenStreetMap contributors, ODbL — https://www.openstreetmap.org/copyright
"""
import argparse, json, os, sys, time, urllib.parse, urllib.request

# Bounding box of GAME_BOUNDARY in index.html, padded by 0.01° (same as the game used).
S, W, N, E = 47.6775575, 36.166, 47.8969, 36.5056

ENDPOINTS = [
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

# (name, selectors, tiles across, tiles down) — heavy layers are split into tiles.
JOBS = [
    ("wood",     ['way["natural"="wood"]', 'relation["natural"="wood"]'], 1, 1),
    ("water",    ['way["natural"="water"]', 'relation["natural"="water"]',
                  'way["waterway"~"^(river|canal|stream|ditch)$"]',
                  'way["bridge"="yes"]["highway"]'], 1, 1),
    ("highway",  ['way["highway"~"^(residential|service|unclassified|tertiary|living_street)$"]'], 2, 2),
    ("building", ['way["building"]'], 3, 3),
]


# Visual-only layers (realistic map view) also cover the southern strip of the drawn
# boundary, which lies outside the playable GAME_BOUNDARY bbox above.
VS = 47.630
VIS_JOBS = [
    ("roads",    ['way["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|'
                  'living_street|service|road|track)$"]'], 2, 2),
    ("landuse",  ['way["landuse"~"^(farmland|meadow|grass|orchard|vineyard|farmyard|residential|cemetery|allotments)$"]',
                  'relation["landuse"~"^(farmland|meadow|residential)$"]',
                  'way["natural"~"^(scrub|grassland|wetland)$"]'], 2, 2),
    ("southwood", ['way["natural"="wood"]', 'relation["natural"="wood"]', 'way["natural"="water"]',
                   'way["waterway"~"^(river|canal|stream|ditch)$"]', 'way["building"]'], 1, 1),
]


def tiles(nx, ny, s=S, w=W, n=N, e=E):
    for i in range(ny):
        for j in range(nx):
            yield (f"{s + (n - s) * i / ny:.5f},{w + (e - w) * j / nx:.5f},"
                   f"{s + (n - s) * (i + 1) / ny:.5f},{w + (e - w) * (j + 1) / nx:.5f}")


def overpass(query):
    last = None
    for attempt in range(3):
        for ep in ENDPOINTS:
            try:
                req = urllib.request.Request(
                    ep, data=urllib.parse.urlencode({"data": query}).encode(),
                    headers={"User-Agent": "tactical-map-terrain-builder/1.0",
                             "Accept": "application/json"})
                d = json.loads(urllib.request.urlopen(req, timeout=200).read())
                if "runtime error" in (d.get("remark") or ""):
                    raise RuntimeError(d["remark"])
                return d
            except Exception as e:  # try the next mirror
                last = e
                print(f"  {ep.split('/')[2]}: {str(e)[:90]}", file=sys.stderr)
        time.sleep(10)
    raise SystemExit(f"All Overpass endpoints failed: {last}")


def fetch_all(cache, jobs=None, bbox=None):
    results = []
    for name, sel, nx, ny in (jobs or JOBS):
        if bbox:
            tl = tiles(nx, ny, *bbox)
        elif name == "southwood":
            tl = tiles(nx, ny, VS, W, S, E)        # strip south of the gameplay bbox
        else:
            tl = tiles(nx, ny)
        for k, bb in enumerate(tl):
            path = os.path.join(cache, f"{name}_{k}.json") if cache else None
            if path and os.path.exists(path):
                results.append(json.load(open(path, encoding="utf-8")))
                continue
            print(f"fetching {name}_{k} …", file=sys.stderr)
            body = "".join(f"{s}({bb});" for s in sel)
            d = overpass(f"[out:json][timeout:180];({body});out body;>;out skel qt;")
            if path:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(d, f)
            results.append(d)
    return results


def r6(p):
    return [round(p[0], 6), round(p[1], 6)]


def build(results):
    nodes, ways, rels, osm_base = {}, {}, {}, ""
    for d in results:
        osm_base = max(osm_base, d.get("osm3s", {}).get("timestamp_osm_base", ""))
        for el in d["elements"]:
            if el["type"] == "node":
                nodes[el["id"]] = (el["lat"], el["lon"])
            elif el["type"] == "way":
                # skel copies (no tags) must not overwrite full copies
                if el.get("tags") or el["id"] not in ways:
                    ways[el["id"]] = el
            elif el["type"] == "relation":
                rels[el["id"]] = el

    # Same element order Overpass returns for a single union query: ways, then relations, by id.
    ordered = [ways[i] for i in sorted(ways)] + [rels[i] for i in sorted(rels)]

    def pts_of(way):
        return [nodes[n] for n in way.get("nodes", []) if n in nodes]

    def ring_of(way):
        r = pts_of(way)
        return r if len(r) >= 3 else None

    def stitch(way_ids):
        segs = [pts_of(ways[i]) for i in way_ids if i in ways]
        segs = [s for s in segs if len(s) >= 2]
        if not segs:
            return None
        if len(segs) == 1:
            return segs[0] if len(segs[0]) >= 3 else None
        result, used = list(segs[0]), {0}
        close = lambda a, b: abs(a[0] - b[0]) + abs(a[1] - b[1]) < 1e-5
        while len(used) < len(segs):
            tail, found = result[-1], False
            for i, s in enumerate(segs):
                if i in used:
                    continue
                if close(tail, s[0]):
                    result += s[1:]; used.add(i); found = True; break
                if close(tail, s[-1]):
                    result += list(reversed(s))[1:]; used.add(i); found = True; break
            if not found:
                break
        return result if len(result) >= 3 else None

    polys, w_polys, r_lines, b_segs, anchors = [], [], [], [], []
    for el in ordered:
        tags = el.get("tags") or {}
        if el["type"] == "way":
            if tags.get("natural") == "wood":
                r = ring_of(el)
                if r: polys.append([r6(p) for p in r])
            if tags.get("natural") == "water":
                r = ring_of(el)
                if r: w_polys.append([r6(p) for p in r])
            ww = tags.get("waterway")
            if ww in ("river", "canal", "stream", "ditch"):
                p = pts_of(el)
                if len(p) >= 2:
                    r_lines.append({"pts": [r6(q) for q in p], "major": ww in ("river", "canal")})
            if tags.get("bridge") == "yes" and tags.get("highway"):
                p = pts_of(el)
                for i in range(len(p) - 1):
                    b_segs.append([r6(p[i]), r6(p[i + 1])])
            # Urban anchors: building centroids + road nodes (spawn points inside villages)
            if tags.get("building") and len(el.get("nodes", [])) >= 3:
                p = pts_of(el)
                if p:
                    anchors.append(r6((sum(q[0] for q in p) / len(p), sum(q[1] for q in p) / len(p))))
            if tags.get("highway") and len(el.get("nodes", [])) >= 2:
                anchors += [r6(q) for q in pts_of(el)]
        elif el["type"] == "relation":
            outer = [m["ref"] for m in el.get("members", [])
                     if m["type"] == "way" and m.get("role") in ("outer", "")]
            if tags.get("natural") == "wood":
                r = stitch(outer)
                if r: polys.append([r6(p) for p in r])
            if tags.get("natural") == "water":
                r = stitch(outer)
                if r: w_polys.append([r6(p) for p in r])

    return {
        "v": 1,
        "attribution": "© OpenStreetMap contributors (ODbL)",
        "osmBase": osm_base,
        "bbox": [S, W, N, E],
        "polys": polys, "wPolys": w_polys, "rLines": r_lines, "bSegs": b_segs, "anchors": anchors,
    }


ROAD_CLASS = {  # 'p' paved main road, 'r' village/minor road, 't' dirt track
    "motorway": "p", "trunk": "p", "primary": "p", "secondary": "p", "tertiary": "p",
    "unclassified": "r", "residential": "r", "living_street": "r", "service": "r", "road": "r",
    "track": "t",
}


def build_visual(results, gameplay):
    """Extra layers for the realistic map view only — gameplay data stays untouched."""
    nodes, ways, rels = {}, {}, {}
    for d in results:
        for el in d["elements"]:
            if el["type"] == "node":
                nodes[el["id"]] = (el["lat"], el["lon"])
            elif el["type"] == "way":
                if el.get("tags") or el["id"] not in ways:
                    ways[el["id"]] = el
            elif el["type"] == "relation":
                rels[el["id"]] = el
    pts_of = lambda w: [r6(nodes[n]) for n in w.get("nodes", []) if n in nodes]
    in_game_bbox = lambda r: all(S <= p[0] <= N and W <= p[1] <= E for p in r)

    roads, fields, buildings, viz_woods, viz_water, viz_rivers = [], [], [], [], [], []
    for wid in sorted(ways):
        el = ways[wid]; t = el.get("tags") or {}
        p = pts_of(el)
        if t.get("highway") in ROAD_CLASS and len(p) >= 2:
            roads.append({"t": ROAD_CLASS[t["highway"]], "pts": p})
        lu = t.get("landuse") or t.get("natural")
        if lu in ("farmland", "meadow", "grass", "orchard", "vineyard", "farmyard", "residential",
                  "cemetery", "allotments", "scrub", "grassland", "wetland") and len(p) >= 4:
            fields.append({"t": lu, "ring": p})
        if t.get("building") and len(p) >= 4:
            buildings.append(p)
        # southern strip: woods / water that the gameplay snapshot does not contain
        if t.get("natural") == "wood" and len(p) >= 3 and not in_game_bbox(p):
            viz_woods.append(p)
        if t.get("natural") == "water" and len(p) >= 3 and not in_game_bbox(p):
            viz_water.append(p)
        ww = t.get("waterway")
        if ww in ("river", "canal", "stream", "ditch") and len(p) >= 2 and not in_game_bbox(p):
            viz_rivers.append({"pts": p, "major": ww in ("river", "canal")})
    # de-duplicate buildings already present in the gameplay anchors bbox
    seen = set(); bl = []
    for b in buildings:
        k = (b[0][0], b[0][1], len(b))
        if k not in seen:
            seen.add(k); bl.append(b)
    return {"roads": roads, "fields": fields, "buildings": bl,
            "vizWoods": viz_woods, "vizWater": viz_water, "vizRivers": viz_rivers}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", help="directory for raw Overpass tiles (reused if present)")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "terrain.json"))
    a = ap.parse_args()
    if a.cache:
        os.makedirs(a.cache, exist_ok=True)
    base = fetch_all(a.cache)
    data = build(base)
    vis_results = fetch_all(a.cache, VIS_JOBS[:2], (VS, W, N, E)) + fetch_all(a.cache, VIS_JOBS[2:])
    # buildings from the gameplay query also feed the realistic view
    vis_results += [d for d in base if any(e.get("tags", {}).get("building") for e in d["elements"])]
    v = build_visual(vis_results, data)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    # visual layers go to a separate file, fetched only when the realistic view is shown
    vis_out = os.path.join(os.path.dirname(a.out), "terrain-vis.json")
    with open(vis_out, "w", encoding="utf-8") as f:
        json.dump({"v": 1, "attribution": data["attribution"], "osmBase": data["osmBase"], **v}, f, separators=(",", ":"))
    print(f"wrote {os.path.normpath(vis_out)} ({os.path.getsize(vis_out) // 1024} KB)")
    print(f"wrote {os.path.normpath(a.out)}: {len(data['polys'])} woods, {len(data['wPolys'])} water, "
          f"{len(data['rLines'])} waterways, {len(data['bSegs'])} bridge segs, {len(data['anchors'])} anchors; "
          f"visual: {len(v['roads'])} roads, {len(v['fields'])} fields, {len(v['buildings'])} buildings, "
          f"{len(v['vizWoods'])}+{len(v['vizWater'])} south woods/water "
          f"({os.path.getsize(a.out) // 1024} KB, OSM base {data['osmBase']})")


if __name__ == "__main__":
    main()
