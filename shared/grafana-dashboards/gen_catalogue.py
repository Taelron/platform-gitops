#!/usr/bin/env python3
"""Generate the platform's overview dashboards from catalogue.yaml.

    python3 gen_catalogue.py           writes the JSON files next to it
    python3 gen_catalogue.py --check   exits 1 if one of them is stale

Edit catalogue.yaml or this file, not the JSON; Argo CD reads only the JSON
(kustomization.yaml). check_catalogue.py runs the check.

Three linked levels, all in folder Platform:
  1. platform-catalogue.json, "Platform catalogue": a tile per zone with the
     worst health of its assets, and every asset with its type, layer, zone,
     what it runs on and its health. A zone tile opens its map; an asset, its
     page.
  2. platform-zone-<zone>.json, "Platform zone: <zone>": a Canvas map of the
     zone, laid out by layer. "Runs on" is shown by nesting (a cluster is a
     frame around what runs on it); arrows are only "routes to", with bytes/s
     where Beyla sees them. Boxes at the top and bottom are the neighbouring
     zones a route comes from or goes to.
  3. platform-asset.json, "Platform asset": one asset (variable asset): its
     health over time, what it depends on and what uses it with their
     health, what runs on it, and its traffic in and out (Beyla).

The catalogue is not a scraped metric: each asset's labels are written into
the queries (label_replace on vector(1)), so nothing runs to serve it.
"""
import json
import pathlib
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
DS = {"type": "prometheus", "uid": "mimir"}
CAT = yaml.safe_load((HERE / "catalogue.yaml").read_text())
ASSETS = CAT["assets"]
BY_KEY = {a["key"]: a for a in ASSETS}
ZONES = CAT["zones"]
ZONE_TITLE = {z["key"]: z["title"] for z in ZONES}
RELATIONS = CAT["relations"]
LAYERS = ["edge", "network", "identity", "delivery", "data", "observability", "compute"]
GREY = "#5a5a5a"
SCALE = {"horizontal": "scale", "vertical": "scale"}
ASSET_PAGE = "/d/platform-asset/platform-asset?var-asset="


def zone_uid(z):
    return f"platform-zone-{z}"


def mapped_zones():
    """Zones with at least one asset that exists (test and demo wait)."""
    return [z["key"] for z in ZONES if any(a["zone"] == z["key"] and not a.get("planned") for a in ASSETS)]


def q(s):
    """A value inside a PromQL double-quoted string."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def labelled(expr, labels):
    for k, v in labels.items():
        expr = f'label_replace({expr}, "{k}", "{q(v)}", "", "")'
    return expr


def health_expr(a):
    """The asset's health as one value without labels, or None."""
    if a.get("health"):
        return f"min({a['health']})"
    k = a.get("k8s")
    if not k:
        return None
    ns, w = k["namespace"], k["workloads"]
    sel = lambda kind: f'{{cluster="shared", namespace=~"{ns}", {kind}=~"{w}"}}'
    return ("min("
            f"kube_deployment_status_replicas_available{sel('deployment')}"
            f" / (kube_deployment_spec_replicas{sel('deployment')} > 0)"
            f" or kube_statefulset_status_replicas_ready{sel('statefulset')}"
            f" / (kube_statefulset_replicas{sel('statefulset')} > 0)"
            f" or kube_daemonset_status_number_ready{sel('daemonset')}"
            f" / (kube_daemonset_status_desired_number_scheduled{sel('daemonset')} > 0))")


def health_all(label="asset", keys=None):
    """Every measured asset's health, one series each, labelled with its key."""
    return " or ".join(labelled(e, {label: a["key"]}) for a in ASSETS
                       if (keys is None or a["key"] in keys) and (e := health_expr(a)))


def rate_expr(pairs):
    """Bytes/s between pairs of address regexes, both directions (Beyla)."""
    terms = []
    for x, y in pairs:
        for s, d in ((x, y), (y, x)):
            terms.append(f'(sum(rate(beyla_network_flow_bytes_total{{src_address=~"{q(s)}", '
                         f'dst_address=~"{q(d)}"}}[5m])) or vector(0))')
    return " + ".join(terms)


def only(var, label):
    """Keeps the series whose label equals a dashboard variable."""
    return f' and on({label}) label_replace(vector(1), "{label}", "${var}", "", "")'


MAPPINGS = [
    {"type": "value", "options": {"-1": {"text": "planned", "color": GREY, "index": 0}}},
    {"type": "range", "options": {"from": 0.999, "to": 1, "result": {"text": "healthy", "color": "green", "index": 1}}},
    {"type": "range", "options": {"from": 0.001, "to": 0.999, "result": {"text": "degraded", "color": "orange", "index": 2}}},
    {"type": "range", "options": {"from": 0, "to": 0.001, "result": {"text": "down", "color": "red", "index": 3}}},
    {"type": "special", "options": {"match": "null", "result": {"text": "not measured", "color": GREY, "index": 4}}},
]
THRESHOLDS = {"mode": "absolute", "steps": [
    {"color": "red", "value": None}, {"color": "orange", "value": 0.001}, {"color": "green", "value": 0.999}]}


def hidden(name):
    return {"matcher": {"id": "byName", "options": name}, "properties": [{"id": "custom.hidden", "value": True}]}


def health_column(name):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "mappings", "value": MAPPINGS},
                           {"id": "custom.cellOptions", "value": {"type": "color-background"}},
                           {"id": "color", "value": {"mode": "fixed", "fixedColor": GREY}},
                           {"id": "custom.width", "value": 130}]}


def link_column(name, url, width=None):
    props = [{"id": "links", "value": [{"title": "Open", "url": url}]}]
    if width:
        props.append({"id": "custom.width", "value": width})
    return {"matcher": {"id": "byName", "options": name}, "properties": props}


def dashboard(uid, title, description, panels, templating=None, links=None):
    for i, p in enumerate(panels, start=1):
        p["id"] = i
    return {
        "title": title, "uid": uid, "description": description,
        "tags": ["platform", "overview"], "timezone": "browser", "schemaVersion": 39,
        "editable": False, "refresh": "1m", "time": {"from": "now-15m", "to": "now"},
        "panels": panels, "templating": {"list": templating or []},
        "links": links or [
            {"title": "Platform catalogue", "type": "link", "url": "/d/platform-catalogue", "icon": "dashboard"}],
    }


# --- Level 1: the catalogue -------------------------------------------------

def info_query(keys=None):
    rows = []
    for i, a in enumerate(ASSETS):
        if keys is not None and a["key"] not in keys:
            continue
        order = f"{[z['key'] for z in ZONES].index(a['zone'])}{LAYERS.index(a['layer'])}{i:03d}"
        rows.append(labelled("vector(1)", {
            "asset": a["key"], "title": a["title"] + (" (planned)" if a.get("planned") else ""),
            "type": a["type"], "layer": a["layer"], "zone": ZONE_TITLE[a["zone"]],
            "runs_on": BY_KEY[a["runs_on"]]["title"] if a.get("runs_on") else "",
            "ui": a.get("link", ""), "order": order}))
    return " or ".join(rows)


def zone_health(zkey):
    exprs = [health_expr(a) for a in ASSETS if a["zone"] == zkey and health_expr(a)]
    if not exprs:
        return "vector(-1)"  # nothing measured yet (test, demo): shown as planned
    return "min(" + " or ".join(labelled(e, {"n": str(i)}) for i, e in enumerate(exprs)) + ")"


def catalogue():
    zones = {
        "type": "stat", "title": "Zones",
        "description": "Each zone with the worst health of its assets. Click a zone for its map.",
        "datasource": DS, "gridPos": {"h": 4, "w": 24, "x": 0, "y": 0},
        # One query per zone, so the tiles keep the zones' order.
        "targets": [{"datasource": DS, "refId": z["key"], "expr": zone_health(z["key"]),
                     "legendFormat": z["title"], "instant": True, "range": False, "format": "time_series"}
                    for z in ZONES],
        "fieldConfig": {"defaults": {"mappings": MAPPINGS, "color": {"mode": "fixed", "fixedColor": GREY}},
                        "overrides": [{"matcher": {"id": "byName", "options": z["title"]},
                                       "properties": [{"id": "links", "value": [
                                           {"title": f"{z['title']} map", "url": f"/d/{zone_uid(z['key'])}"}]}]}
                                      for z in ZONES if z["key"] in mapped_zones()]},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "orientation": "vertical", "textMode": "value_and_name", "colorMode": "background",
                    "graphMode": "none", "justifyMode": "center", "wideLayout": True},
    }
    assets = {
        "type": "table", "title": "Assets",
        "description": ("Every asset of the platform (catalogue.yaml), sorted by zone and layer. Click an "
                        "asset for its page, the UI column for its own interface."),
        "datasource": DS, "gridPos": {"h": 26, "w": 24, "x": 0, "y": 4},
        "targets": [
            {"datasource": DS, "refId": "info", "expr": info_query(), "format": "table",
             "instant": True, "range": False},
            {"datasource": DS, "refId": "health", "expr": health_all(), "format": "table",
             "instant": True, "range": False},
        ],
        "transformations": [
            {"id": "joinByField", "options": {"byField": "asset", "mode": "outer"}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Value #info": True},
                "indexByName": {"order": 0, "title": 1, "type": 2, "layer": 3, "zone": 4, "runs_on": 5,
                                "Value #health": 6, "ui": 7, "asset": 8},
                "renameByName": {"title": "asset", "asset": "key", "runs_on": "runs on",
                                 "Value #health": "health", "ui": "UI"}}},
            {"id": "sortBy", "options": {"sort": [{"field": "order"}]}},
        ],
        "fieldConfig": {"defaults": {"custom": {"align": "left"}}, "overrides": [
            hidden("order"), hidden("key"),
            link_column("asset", ASSET_PAGE + "${__data.fields.key}", 340),
            link_column("UI", "${__value.raw}"),
            health_column("health"),
        ]},
        "options": {"showHeader": True, "cellHeight": "sm"},
    }
    return dashboard("platform-catalogue", "Platform catalogue",
                     "Every asset of the platform, where it runs and its health (catalogue.yaml, TAE-139).",
                     [zones, assets, not_in_catalogue(30)])


def not_in_catalogue(y):
    """What runs but is no asset: shared's namespaces, the host's process
    groups, private addresses Beyla sees."""
    nl = CAT["not_listed"]
    ns = [a["k8s"]["namespace"] for a in ASSETS if a.get("k8s")] + list(nl["namespaces"])
    procs = [p for a in ASSETS for p in a.get("procs", [])] + nl["procs"]
    addrs = [x for a in ASSETS for x in a.get("addresses", [])] + nl["addresses"]
    private = r"10\..*|192\.168\..*|172\.(1[6-9]|2[0-9]|3[01])\..*"
    parts = [
        f'count by (name) (label_replace(kube_namespace_created{{cluster="shared", '
        f'namespace!~"{"|".join(ns)}"}}, "name", "namespace $1", "namespace", "(.*)"))',
        f'count by (name) (label_replace(namedprocess_namegroup_num_procs{{groupname!~"'
        f'{q("|".join(procs))}"}}, "name", "host process $1", "groupname", "(.*)"))',
    ]
    for side in ("src_address", "dst_address"):
        parts.append(
            f'count by (name) (label_replace(rate(beyla_network_flow_bytes_total{{'
            f'{side}=~"{q(private)}", {side}!~"{q("|".join(addrs))}"}}[5m]) > 0, '
            f'"name", "address $1", "{side}", "(.*)"))')
    return {
        "type": "table", "title": "Not in the catalogue",
        "description": ("Runs on the platform but is no asset of catalogue.yaml: a namespace of shared, "
                        "a process group of the host, a private address Beyla sees. Empty when the "
                        "catalogue is complete."),
        "datasource": DS, "gridPos": {"h": 6, "w": 24, "x": 0, "y": y},
        "targets": [{"datasource": DS, "refId": "A", "expr": " or ".join(parts),
                     "format": "table", "instant": True, "range": False}],
        "transformations": [{"id": "organize", "options": {
            "excludeByName": {"Time": True, "Value": True}, "renameByName": {"name": "not in the catalogue"}}}],
        "options": {"showHeader": True, "cellHeight": "sm"},
    }


# --- Level 2: a map per zone ------------------------------------------------

def place_region(region, assets, routes, sources, top, bottom):
    """Lays out a region, top to bottom:
      - routed rows: by route depth from what routes into the region, so each
        fan of arrows is short;
      - the rest, which no route touches, grouped by layer;
      - last, what only routes out of the region, next to the neighbours
        below.
    When a routed row itself routes out of the region, its arrows would
    cross the rest: the rest then goes to a side column, and what only routes
    out joins the first routed row."""
    x, w = region
    keys = {a["key"] for a in assets}
    depth, frontier, d = {}, set(sources), 0
    while frontier:
        d += 1
        nxt = {r["to"] for r in routes if r["from"] in frontier and r["to"] in keys and r["to"] not in depth}
        for k in nxt:
            depth[k] = d
        frontier = nxt
    routed = [[a for a in assets if depth.get(a["key"]) == i] for i in range(1, d + 1)]
    routed = [r for r in routed if r]
    out_only = [a for a in assets if a["key"] not in depth
                and any(r["from"] == a["key"] for r in routes)
                and all(r["to"] not in keys for r in routes if r["from"] == a["key"])]
    rest = sorted((a for a in assets if a["key"] not in depth and a not in out_only),
                  key=lambda a: LAYERS.index(a["layer"]))
    routed_leaves = any(r["from"] == a["key"] and r["to"] not in keys
                        for row in routed for a in row for r in routes)
    if routed_leaves and routed:
        routed[0] = routed[0] + out_only
        out = {}
        main = (x, w)
        if rest:
            side = min(26.0, w * 0.3)
            out.update(rows_in((x, side), [[a] for a in rest], top, bottom))
            main = (x + side + 2, w - side - 2)
        out.update(rows_in(main, routed, top, bottom))
        return out
    width = max([len(r) for r in routed] + [5])
    rest_rows = [rest[i:i + width] for i in range(0, len(rest), width)]
    return rows_in(region, routed + rest_rows + [out_only], top, bottom)


def rows_in(region, rows, top, bottom, max_w=22.0):
    """Places rows of assets inside a region (x, w), from top to bottom."""
    x, w = region
    rows = [r for r in rows if r]
    out = {}
    if not rows:
        return out
    step = (bottom - top) / len(rows)
    for i, row in enumerate(rows):
        gap = 1.2
        bw = min(max_w, (w - gap * (len(row) + 1)) / len(row))
        used = len(row) * bw + (len(row) - 1) * gap
        x0 = x + (w - used) / 2
        h = min(8.0, step - 2.5)
        y = top + i * step + (step - h) / 2
        for j, a in enumerate(row):
            out[a["key"]] = [x0 + j * (bw + gap), y, bw, h]
    return out


def anchors(s, t):
    (x1, y1, w1, h1), (x2, y2, w2, h2) = s, t
    dx, dy = (x2 + w2 / 2) - (x1 + w1 / 2), (y2 + h2 / 2) - (y1 + h1 / 2)
    if x2 >= x1 + w1 or x1 >= x2 + w2:
        if abs(dy) < abs(dx) * 0.5 or not (y2 >= y1 + h1 or y1 >= y2 + h2):
            sx = 1 if dx > 0 else -1
            return {"x": sx, "y": 0}, {"x": -sx, "y": 0}
    sy = -1 if dy > 0 else 1
    return {"x": 0, "y": sy}, {"x": 0, "y": -sy}


def place(at):
    x, y, w, h = at
    return {"left": x, "top": y, "right": 100 - x - w, "bottom": 100 - y - h}


def zone_map(zkey):
    zone_assets = [a for a in ASSETS if a["zone"] == zkey and not (a["type"] == "cluster" and
                   any(b.get("runs_on") == a["key"] for b in ASSETS))]
    clusters = [a for a in ASSETS if a["zone"] == zkey and a["type"] == "cluster"
                and any(b.get("runs_on") == a["key"] for b in ASSETS)]
    members = {c["key"]: [a for a in ASSETS if a.get("runs_on") == c["key"]] for c in clusters}
    inside = {a["key"] for m in members.values() for a in m}
    loose = [a for a in zone_assets if a["key"] not in inside]
    drawn = {a["key"] for a in zone_assets}

    # Routes into and out of the zone: a box for each neighbour.
    # Routes to and from planned assets wait until those exist.
    routes = [r for r in RELATIONS if r["type"] == "routes_to" and (r["from"] in drawn or r["to"] in drawn)
              and not any(BY_KEY.get(e, {}).get("planned") for e in (r["from"], r["to"]))]
    ins = sorted({r["from"] for r in routes if r["from"] not in drawn})
    outs = sorted({r["to"] for r in routes if r["to"] not in drawn})

    top, bottom = (16 if ins else 4), (84 if outs else 96)
    pos = {}
    if clusters:
        c = clusters[0]
        # Each region as wide as its share of the boxes, within bounds.
        n_in = len(members[c["key"]])
        lw = min(max(96 * len(loose) / (len(loose) + n_in), 14), 48) if loose else 0
        pos.update(place_region((2, lw), loose, routes, ins, top + 4, bottom))
        cx = 2 + lw + (2 if loose else 0)
        frame = [cx, top, 98 - cx, bottom - top]
        inner_sources = set(ins) | {a["key"] for a in loose}
        pos.update(place_region((cx + 1, frame[2] - 2), members[c["key"]], routes, inner_sources,
                                top + 5, bottom - 1))
    else:
        frame = None
        pos.update(place_region((2, 96), loose, routes, ins, top + 2, bottom))

    def neighbour_row(keys, y, inward):
        # Each neighbour sits above or below the boxes it connects to.
        def x_of(k):
            ends = [r["to"] if inward else r["from"] for r in routes if (r["from"] if inward else r["to"]) == k]
            xs = [pos[e][0] + pos[e][2] / 2 for e in ends if e in pos]
            return sum(xs) / len(xs) if xs else 50
        ordered = sorted(keys, key=x_of)
        return rows_in((2, 96), [[{"key": k} for k in ordered]], y, y + 12, max_w=20.0)
    pos.update(neighbour_row(ins, 1, True))
    pos.update(neighbour_row(outs, 87, False))

    title = lambda k: (BY_KEY[k]["title"] if k in BY_KEY else k.capitalize())
    elements = []
    if frame:
        c = clusters[0]
        on = BY_KEY[c["runs_on"]]["title"] if c.get("runs_on") else ""
        elements.append({
            "type": "rectangle", "name": f"frame {c['key']}",
            "config": {"text": {"fixed": f"{c['title']}  on {on}", "mode": "fixed"}, "align": "left",
                       "valign": "top", "size": 12, "color": {"fixed": "text"}},
            "background": {"color": {"fixed": "transparent"}},
            "border": {"color": {"field": c["key"], "fixed": "#8e8e8e"}, "width": 2, "radius": 6},
            "constraint": SCALE, "placement": place(frame)})
    overrides = []
    for k, at in pos.items():
        a = BY_KEY.get(k)
        neighbour = k not in drawn
        text = (f"{ZONE_TITLE[a['zone']]}: " if neighbour and a else "") + title(k)
        measured = a is not None and health_expr(a) is not None and not neighbour
        bg = {"fixed": "transparent" if neighbour or (a and a.get("planned")) else GREY}
        if measured:
            bg["field"] = k
        elements.append({
            "type": "rectangle", "name": k,
            "config": {"text": {"fixed": text, "mode": "fixed"}, "align": "center", "valign": "middle",
                       "size": 12, "color": {"fixed": "text" if bg["fixed"] == "transparent" else "#ffffff"}},
            "background": {"color": bg},
            "border": {"color": {"fixed": "#8e8e8e" if bg["fixed"] == "transparent" else "transparent"},
                       "width": 1, "radius": 4},
            "constraint": SCALE, "placement": place(at), "connections": []})
        if measured:
            overrides.append({"matcher": {"id": "byName", "options": k}, "properties": [{"id": "links", "value": [
                {"title": f"{a['title']}: asset page", "url": ASSET_PAGE + k, "oneClick": True}]}]})

    by_name = {e["name"]: e for e in elements}
    rates, labels = [], []
    for i, r in enumerate(routes, start=1):
        if r["from"] not in pos or r["to"] not in pos:
            continue
        s, t = anchors(pos[r["from"]], pos[r["to"]])
        by_name[r["from"]]["connections"].append({
            "source": s, "target": t, "targetName": r["to"], "path": "straight",
            "color": {"fixed": "#9e9e9e"}, "size": {"fixed": 2, "min": 1, "max": 10},
            "direction": {"fixed": "forward"}})
        if r.get("rate"):
            ref = f"r{i}"
            rates.append((ref, rate_expr(r["rate"])))
            overrides.append({"matcher": {"id": "byName", "options": ref},
                              "properties": [{"id": "unit", "value": "Bps"}, {"id": "decimals", "value": 1}]})
            (x1, y1, w1, h1), (x2, y2, w2, h2) = pos[r["from"]], pos[r["to"]]
            px = lambda at, p: at[0] + at[2] / 2 + p["x"] * at[2] / 2
            py = lambda at, p: at[1] + at[3] / 2 - p["y"] * at[3] / 2
            mx = (px(pos[r["from"]], s) + px(pos[r["to"]], t)) / 2
            my = (py(pos[r["from"]], s) + py(pos[r["to"]], t)) / 2
            labels.append({
                "type": "metric-value", "name": f"rate {i}",
                "config": {"text": {"field": ref, "fixed": "", "mode": "field"}, "align": "left",
                           "valign": "middle", "size": 11, "color": {"fixed": "text"}},
                "background": {"color": {"fixed": "transparent"}},
                "border": {"color": {"fixed": "transparent"}},
                "constraint": SCALE, "placement": place([mx + 0.8, my - 1.5, 9, 3])})
    elements += labels

    keys = {k for k in pos if k in BY_KEY and k in drawn} | {c["key"] for c in clusters}
    targets = [{"datasource": DS, "refId": "health", "expr": health_all(keys=keys), "legendFormat": "{{asset}}",
                "instant": True, "range": False, "format": "time_series"}]
    if rates:
        targets.append({"datasource": DS, "refId": "rates", "legendFormat": "{{rel}}", "instant": True,
                        "range": False, "format": "time_series",
                        "expr": " or ".join(labelled(e, {"rel": ref}) for ref, e in rates)})
    canvas = {
        "type": "canvas", "title": f"{ZONE_TITLE[zkey]}",
        "description": ("Laid out by layer from catalogue.yaml. A frame is a cluster, around what runs on "
                        "it. Arrows are routes; their labels are bytes/s over 5 minutes (Beyla). Boxes at "
                        "the top and bottom are neighbours in other zones. Green healthy, orange degraded, "
                        "red down, grey not measured. Click a box for its asset page."),
        "datasource": DS, "gridPos": {"h": 26, "w": 24, "x": 0, "y": 0}, "targets": targets,
        "fieldConfig": {"defaults": {"color": {"mode": "thresholds"}, "thresholds": THRESHOLDS},
                        "overrides": overrides},
        "options": {"inlineEditing": False, "showAdvancedTypes": False, "panZoom": False, "infinitePan": False,
                    "root": {"type": "frame", "name": "root", "elements": elements,
                             "background": {"color": {"fixed": "transparent"}},
                             "border": {"color": {"fixed": "transparent"}}},
                    "tooltip": {"mode": "single", "disableForOneClick": True}},
    }
    zone_keys = [a["key"] for a in ASSETS if a["zone"] == zkey]
    table = {
        "type": "table", "title": f"Assets in {ZONE_TITLE[zkey]}",
        "datasource": DS, "gridPos": {"h": 12, "w": 24, "x": 0, "y": 26},
        "targets": [
            {"datasource": DS, "refId": "info", "expr": info_query(zone_keys), "format": "table",
             "instant": True, "range": False},
            {"datasource": DS, "refId": "health", "expr": health_all(keys=set(zone_keys)) or "vector(-2)",
             "format": "table", "instant": True, "range": False},
        ],
        "transformations": [
            {"id": "joinByField", "options": {"byField": "asset", "mode": "outer"}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Value #info": True, "zone": True},
                "indexByName": {"order": 0, "title": 1, "type": 2, "layer": 3, "runs_on": 4,
                                "Value #health": 5, "ui": 6, "asset": 7},
                "renameByName": {"title": "asset", "asset": "key", "runs_on": "runs on",
                                 "Value #health": "health", "ui": "UI"}}},
            {"id": "sortBy", "options": {"sort": [{"field": "order"}]}},
        ],
        "fieldConfig": {"defaults": {"custom": {"align": "left"}}, "overrides": [
            hidden("order"), hidden("key"),
            link_column("asset", ASSET_PAGE + "${__data.fields.key}", 340),
            link_column("UI", "${__value.raw}"), health_column("health")]},
        "options": {"showHeader": True, "cellHeight": "sm"},
    }
    return dashboard(zone_uid(zkey), f"Platform zone: {ZONE_TITLE[zkey]}",
                     f"The zone {ZONE_TITLE[zkey]}: its map and its assets (catalogue.yaml, TAE-139).",
                     [canvas, table])


# --- Level 3: one asset -----------------------------------------------------

def relation_info(direction):
    """depends_on and stores_in relations as series: from, to, the other
    asset's title, and the relation."""
    rows = []
    for r in RELATIONS:
        if r["type"] == "routes_to" and direction == "dep":
            continue
        other = r["to"] if direction in ("dep", "out") else r["from"]
        rows.append(labelled("vector(1)", {
            "from": r["from"], "to": r["to"], "relation": r["type"].replace("_", " "),
            "other": other, "title": BY_KEY[other]["title"] if other in BY_KEY else other.capitalize()}))
    return " or ".join(rows)


def related_table(title, desc, direction, y, x):
    me = "to" if direction == "in" else "from"
    return {
        "type": "table", "title": title, "description": desc,
        "datasource": DS, "gridPos": {"h": 9, "w": 12, "x": x, "y": y},
        "targets": [
            {"datasource": DS, "refId": "rel", "format": "table", "instant": True, "range": False,
             "expr": f"({relation_info(direction)}){only('asset', me)}"},
            {"datasource": DS, "refId": "health", "format": "table", "instant": True, "range": False,
             "expr": health_all(label="other")},
        ],
        "transformations": [
            {"id": "joinByField", "options": {"byField": "other", "mode": "outer"}},
            {"id": "filterByValue", "options": {"filters": [{"fieldName": "relation", "config": {"id": "isNull"}}],
                                                "type": "exclude", "match": "any"}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Value #rel": True,
                                  "from": True, "to": True},
                "indexByName": {"title": 0, "relation": 1, "Value #health": 2, "other": 3},
                "renameByName": {"title": "asset", "Value #health": "health", "other": "key"}}},
        ],
        "fieldConfig": {"defaults": {"custom": {"align": "left"}}, "overrides": [
            hidden("key"), link_column("asset", ASSET_PAGE + "${__data.fields.key}"), health_column("health")]},
        "options": {"showHeader": True, "cellHeight": "sm"},
    }


def asset_page():
    var = {
        "name": "asset", "label": "Asset", "type": "custom", "hide": 0, "multi": False, "includeAll": False,
        "query": ", ".join(f"{a['title']} : {a['key']}" for a in ASSETS if not a.get("planned")),
        "current": {"text": ASSETS[0]["title"], "value": ASSETS[0]["key"]},
    }
    with_addresses = [a for a in ASSETS if a.get("addresses")]
    traffic = lambda side, other: " or ".join(
        labelled(f'sum by ({other}) (rate(beyla_network_flow_bytes_total{{{side}=~"{q("|".join(a["addresses"]))}"}}[5m]))',
                 {"asset": a["key"]}) for a in with_addresses)
    panels = [
        {"type": "stat", "title": "Health", "datasource": DS, "gridPos": {"h": 5, "w": 6, "x": 0, "y": 0},
         "targets": [{"datasource": DS, "refId": "h", "expr": f"({health_all()}){only('asset', 'asset')}",
                      "instant": True, "range": False, "legendFormat": "health"}],
         "fieldConfig": {"defaults": {"mappings": MAPPINGS, "color": {"mode": "fixed", "fixedColor": GREY}},
                         "overrides": []},
         "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                     "textMode": "value", "colorMode": "background", "graphMode": "none"}},
        {"type": "table", "title": "Facts", "datasource": DS, "gridPos": {"h": 5, "w": 18, "x": 6, "y": 0},
         "targets": [{"datasource": DS, "refId": "info", "format": "table", "instant": True, "range": False,
                      "expr": f"({info_query()}){only('asset', 'asset')}"}],
         "transformations": [{"id": "organize", "options": {
             "excludeByName": {"Time": True, "Value": True, "order": True, "asset": True},
             "indexByName": {"title": 0, "type": 1, "layer": 2, "zone": 3, "runs_on": 4, "ui": 5},
             "renameByName": {"title": "asset", "runs_on": "runs on", "ui": "UI"}}}],
         "fieldConfig": {"defaults": {"custom": {"align": "left"}}, "overrides": [link_column("UI", "${__value.raw}")]},
         "options": {"showHeader": True, "cellHeight": "sm"}},
        {"type": "state-timeline", "title": "Health over time", "datasource": DS,
         "gridPos": {"h": 4, "w": 24, "x": 0, "y": 5},
         "targets": [{"datasource": DS, "refId": "h", "expr": f"({health_all()}){only('asset', 'asset')}",
                      "legendFormat": "health", "range": True, "instant": False}],
         "fieldConfig": {"defaults": {"mappings": MAPPINGS, "color": {"mode": "thresholds"}, "thresholds": THRESHOLDS},
                         "overrides": []},
         "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8}},
        related_table("Depends on", "What this asset needs to work, and where it keeps its data.", "dep", 9, 0),
        related_table("Used by", "What needs this asset, routes to it or keeps its data in it.", "in", 9, 12),
        {"type": "table", "title": "Runs here", "description": "Assets that run on this one.",
         "datasource": DS, "gridPos": {"h": 7, "w": 12, "x": 0, "y": 18},
         "targets": [{"datasource": DS, "refId": "info", "format": "table", "instant": True, "range": False,
                      "expr": "(" + " or ".join(labelled("vector(1)", {"asset": a["key"], "title": a["title"],
                                                                       "host_asset": a["runs_on"]})
                                                for a in ASSETS if a.get("runs_on")) + ")" + only("asset", "host_asset")},
                     {"datasource": DS, "refId": "health", "format": "table", "instant": True, "range": False,
                      "expr": health_all()}],
         "transformations": [
             {"id": "joinByField", "options": {"byField": "asset", "mode": "outer"}},
             {"id": "filterByValue", "options": {"filters": [{"fieldName": "title", "config": {"id": "isNull"}}],
                                                 "type": "exclude", "match": "any"}},
             {"id": "organize", "options": {
                 "excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Value #info": True, "host_asset": True},
                 "indexByName": {"title": 0, "Value #health": 1, "asset": 2},
                 "renameByName": {"title": "asset", "Value #health": "health", "asset": "key"}}}],
         "fieldConfig": {"defaults": {"custom": {"align": "left"}}, "overrides": [
             hidden("key"), link_column("asset", ASSET_PAGE + "${__data.fields.key}"), health_column("health")]},
         "options": {"showHeader": True, "cellHeight": "sm"}},
        {"type": "timeseries", "title": "Traffic in and out (Beyla)",
         "description": ("Bytes/s to and from this asset's addresses, by the other address (Beyla on the "
                         "host: VM taps, the VPC interface, the mgmt pods). Empty for an asset whose traffic "
                         "Beyla does not see, such as a service inside shared."),
         "datasource": DS, "gridPos": {"h": 7, "w": 12, "x": 12, "y": 18},
         "targets": [
             {"datasource": DS, "refId": "in", "legendFormat": "in from {{src_address}}", "range": True,
              "expr": f"({traffic('dst_address', 'src_address')}){only('asset', 'asset')}"},
             {"datasource": DS, "refId": "out", "legendFormat": "out to {{dst_address}}", "range": True,
              "expr": f"({traffic('src_address', 'dst_address')}){only('asset', 'asset')}"}],
         "fieldConfig": {"defaults": {"unit": "Bps", "custom": {"fillOpacity": 10}}, "overrides": []},
         "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["lastNotNull"]}}},
    ]
    zone_links = [{"title": f"{ZONE_TITLE[z]} map", "type": "link", "url": f"/d/{zone_uid(z)}", "icon": "dashboard"}
                  for z in mapped_zones()]
    return dashboard("platform-asset", "Platform asset",
                     "One asset of the platform: health, dependencies, what runs on it, traffic (catalogue.yaml).",
                     panels, [var],
                     [{"title": "Platform catalogue", "type": "link", "url": "/d/platform-catalogue",
                       "icon": "dashboard"}] + zone_links)


def outputs():
    out = {"platform-catalogue.json": catalogue(), "platform-asset.json": asset_page()}
    for z in mapped_zones():
        out[f"{zone_uid(z)}.json"] = zone_map(z)
    return {k: json.dumps(v, indent=2) + "\n" for k, v in out.items()}


if __name__ == "__main__":
    stale = []
    for name, text in outputs().items():
        f = HERE / name
        if "--check" in sys.argv:
            if not f.exists() or f.read_text() != text:
                stale.append(name)
        else:
            f.write_text(text)
            print(f"wrote {name}")
    if stale:
        print("stale, run gen_catalogue.py: " + ", ".join(stale))
        sys.exit(1)
