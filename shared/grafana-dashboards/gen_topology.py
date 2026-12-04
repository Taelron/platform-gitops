#!/usr/bin/env python3
"""Generate platform-topology.json, the Platform topology dashboard.

    python3 gen_topology.py > platform-topology.json

Edit this file or architecture.yaml, not the JSON; Argo CD reads only the JSON
(kustomization.yaml). check_architecture.py checks the JSON is up to date.

Panels:
  - Architecture: a Canvas map of the platform as designed, laid out by hand
    in architecture.yaml; each box coloured by its health, each arrow
    labelled with its bytes/s.
  - Not on the map: what runs but has no box in architecture.yaml.
  - Flows: every flow Beyla sees, by address.
  - Zones: bytes/s between the zones, as a node graph.
Flows come from Beyla in the host's Alloy (beyla_network_flow_bytes_total:
src_address, dst_address, src_cidr, dst_cidr). Addresses are named from
Platform Design Decisions (Zones, Where services listen). Host-to-host
traffic over lo is not seen.
"""
import json
import pathlib

import yaml

DS = {"type": "prometheus", "uid": "mimir"}
# A fixed 5-minute window: Alloy scrapes every 60 s, so a shorter one (as
# $__rate_interval can be) holds a single sample and rate() returns nothing.
RATE = "rate(beyla_network_flow_bytes_total[5m])"

# Address -> title, first match wins (PromQL regexes, anchored by label_replace).
NAMES = [
    (r"10\.20\.1\.10", "host (VPC NIC, HAProxy)"),
    (r"10\.20\.[12]\..*", "load balancer"),
    (r"192\.168\.10\.1", "host on br-mgmt"),
    (r"192\.168\.10\.11", "PostgreSQL"),
    (r"192\.168\.10\.12", "AAP"),
    (r"192\.168\.10\.13", "Rancher (agents)"),
    (r"192\.168\.10\.14", "Garage"),
]
for num, zone in (("20", "shared"), ("30", "test"), ("40", "demo")):
    NAMES += [
        (rf"192\.168\.{num}\.1", f"host on br-{zone}"),
        (rf"192\.168\.{num}\.10", f"{zone} API"),
        (rf"192\.168\.{num}\.200", f"{zone} public gateway"),
        (rf"192\.168\.{num}\.201", f"{zone} internal gateway"),
        (rf"192\.168\.{num}\.(.*)", f"{zone} node .$1"),
    ]
NAMES += [
    (r"10\.42\.(.*)", "mgmt pods"),
    (r"10\.43\.0\.1", "k3s API (service)"),
    (r"10\.43\.(.*)", "k3s services"),
    (r"10\.20\.0\.2", "AWS resolver"),
    (r"169\.254\.(.*)", "instance metadata"),
]

ZONES = [
    (r"10\.20\.0\.0/16", "VPC"),
    (r"192\.168\.10\.0/24", "mgmt (host services)"),
    (r"192\.168\.20\.0/24", "shared"),
    (r"192\.168\.30\.0/24", "test"),
    (r"192\.168\.40\.0/24", "demo"),
    (r"10\.42\.0\.0/16", "mgmt pods (k3s)"),
]


def titled(expr, src_label, title_label="title", default=None):
    """Wrap expr with label_replace calls giving title_label from src_label.

    An address no rule names gets default, or keeps its own value."""
    if default:
        out = f'label_replace({expr}, "{title_label}", "{default}", "{src_label}", ".*")'
    else:
        out = f'label_replace({expr}, "{title_label}", "$1", "{src_label}", "(.*)")'
    for regex, title in reversed(NAMES):
        out = f'label_replace({out}, "{title_label}", "{title}", "{src_label}", "{pq(regex)}")'
    return out


def pq(regex):
    """A regex inside a PromQL double-quoted string: backslashes doubled."""
    return regex.replace("\\", "\\\\")


def zoned(expr, src_label, title_label="title"):
    out = f'label_replace({expr}, "{title_label}", "outside", "{src_label}", "")'
    for regex, title in reversed(ZONES):
        out = f'label_replace({out}, "{title_label}", "{title}", "{src_label}", "{pq(regex)}")'
    return out


def node_graph(title, desc, src, dst, namer, x, y, w=24, h=16):
    # Edges: Grafana's node graph finds them by a field *named* source (a
    # transformation's rename only changes the display name), so the query
    # itself names source, target and id.
    # A flow without a zone (an address outside every CIDR) gets "outside".
    edges = (
        'label_join(sum by (source, target) ('
        'label_replace(label_replace('
        'label_replace(label_replace(%s, "source", "$1", "%s", "(.*)"), "target", "$1", "%s", "(.*)"), '
        '"source", "outside", "source", ""), "target", "outside", "target", "")'
        '), "id", "->", "source", "target")' % (RATE, src, dst)
    )
    by_src = 'label_replace(sum by (%s) (%s), "id", "$1", "%s", "(.*)")' % (src, RATE, src)
    by_dst = 'label_replace(sum by (%s) (%s), "id", "$1", "%s", "(.*)")' % (dst, RATE, dst)
    nodes = 'sum by (id, title) (label_replace(%s or %s, "id", "outside", "id", ""))' % (
        namer(by_src, "id"), namer(by_dst, "id"))
    return {
        "type": "nodeGraph",
        "title": title,
        "description": desc,
        "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [
            {"datasource": DS, "refId": "nodes", "expr": nodes, "format": "table",
             "instant": True, "range": False},
            {"datasource": DS, "refId": "edges", "expr": edges, "format": "table",
             "instant": True, "range": False},
        ],
        # Only the value is renamed (mainstat); the graph needs no rename.
        "transformations": [
            {"id": "organize", "options": {
                "excludeByName": {"Time": True},
                "renameByName": {"Value": "mainstat", "Value #nodes": "mainstat",
                                 "Value #edges": "mainstat"}}},
        ],
        "fieldConfig": {"defaults": {"unit": "Bps", "decimals": 0}, "overrides": [
            {"matcher": {"id": "byName", "options": "mainstat"},
             "properties": [{"id": "unit", "value": "Bps"}, {"id": "decimals", "value": 0},
                            {"id": "displayName", "value": "bytes/s"}]}]},
        "options": {"nodes": {"mainStatUnit": "Bps"}, "edges": {"mainStatUnit": "Bps"}},
    }


def table(title, x, y, w=24, h=12):
    expr = titled(titled(f"sum by (src_address, dst_address) ({RATE})", "src_address", "from"),
                  "dst_address", "to")
    return {
        "type": "table",
        "title": title,
        "description": "The same flows as a list, busiest first.",
        "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [{"datasource": DS, "refId": "A", "expr": f"sort_desc({expr})",
                     "format": "table", "instant": True, "range": False}],
        "transformations": [
            {"id": "organize", "options": {
                "excludeByName": {"Time": True},
                "indexByName": {"from": 0, "src_address": 1, "to": 2, "dst_address": 3, "Value": 4},
                "renameByName": {"Value": "bytes/s", "src_address": "from address",
                                 "dst_address": "to address"}}},
        ],
        "fieldConfig": {"defaults": {}, "overrides": [
            {"matcher": {"id": "byName", "options": "bytes/s"},
             "properties": [{"id": "unit", "value": "Bps"}, {"id": "decimals", "value": 0}]}]},
        "options": {"showHeader": True, "sortBy": [{"displayName": "bytes/s", "desc": True}]},
    }


# --- Architecture map (Canvas), from architecture.yaml ----------------------

ARCH = yaml.safe_load((pathlib.Path(__file__).parent / "architecture.yaml").read_text())
GREY = "#5a5a5a"
SCALE = {"horizontal": "scale", "vertical": "scale"}


def place(at):
    # With the "scale" constraint, Canvas reads the placement as percentages
    # of the panel, so the map keeps its layout at any panel size.
    x, y, w, h = at
    return {"left": x, "top": y, "right": 100 - x - w, "bottom": 100 - y - h}


def namespaces_health(ns):
    """1 when every Deployment, StatefulSet and DaemonSet of the namespaces is
    fully ready, the lowest ratio otherwise (kube-state-metrics, shared)."""
    sel = f'{{cluster="shared", namespace=~"{"|".join(ns)}"}}'
    return (f"min("
            f"kube_deployment_status_replicas_available{sel} / (kube_deployment_spec_replicas{sel} > 0)"
            f" or kube_statefulset_status_replicas_ready{sel} / (kube_statefulset_replicas{sel} > 0)"
            f" or kube_daemonset_status_number_ready{sel}"
            f" / (kube_daemonset_status_desired_number_scheduled{sel} > 0))")


def flow_rate(pairs):
    """Bytes/s between pairs of address regexes, both directions (Beyla)."""
    terms = []
    for a, b in pairs:
        for s, d in ((a, b), (b, a)):
            terms.append(f'(sum(rate(beyla_network_flow_bytes_total{{src_address=~"{pq(s)}", '
                         f'dst_address=~"{pq(d)}"}}[5m])) or vector(0))')
    return " + ".join(terms)


def keyed(exprs):
    """One query for many values: each expression gets a label "key", which
    names its field (legend {{key}}); one query instead of dozens keeps Mimir
    under its limit of outstanding requests."""
    return " or ".join(f'label_replace({e}, "key", "{k}", "", "")' for k, e in exprs)


def anchors(src, dst):
    """Where an arrow leaves its box and enters the other: the sides facing
    each other (Canvas coordinates: -1..1, y up)."""
    (x1, y1, w1, h1), (x2, y2, w2, h2) = src["at"], dst["at"]
    dx, dy = (x2 + w2 / 2) - (x1 + w1 / 2), (y2 + h2 / 2) - (y1 + h1 / 2)
    if x2 >= x1 + w1 or x1 >= x2 + w2:  # side by side: horizontal
        # Leave at the height both boxes share, so the arrow stays level.
        top, bottom = max(y1, y2), min(y1 + h1, y2 + h2)
        mid = (top + bottom) / 2 if bottom > top else None
        ys = (1 - 2 * (mid - y1) / h1, 1 - 2 * (mid - y2) / h2) if mid else (0, 0)
        sx = 1 if dx > 0 else -1
        return {"x": sx, "y": ys[0]}, {"x": -sx, "y": ys[1]}
    sy = -1 if dy > 0 else 1
    return {"x": 0, "y": sy}, {"x": 0, "y": -sy}


def point(box, p):
    x, y, w, h = box["at"]
    return x + w / 2 + p["x"] * w / 2, y + h / 2 - p["y"] * h / 2


def architecture(x, y, w=24, h=28):
    boxes = {b["key"]: b for b in ARCH["boxes"]}
    health, rates, overrides, elements = [], [], [], []

    for z in ARCH["zones"]:
        elements.append({
            "type": "rectangle", "name": f"zone {z['key']}",
            "config": {"text": {"fixed": z["title"], "mode": "fixed"}, "align": "left",
                       "valign": "top", "size": 12, "color": {"fixed": "text"}},
            "background": {"color": {"fixed": "transparent"}},
            "border": {"color": {"fixed": "#8e8e8e"}, "width": 1, "radius": 6},
            "constraint": SCALE, "placement": place(z["at"]),
        })

    for b in ARCH["boxes"]:
        expr = b.get("health") or (namespaces_health(b["namespaces"]) if b.get("namespaces") else None)
        bg = {"fixed": "transparent" if b.get("later") else GREY}
        if expr:
            health.append((f"h_{b['key']}", expr))
            bg["field"] = f"h_{b['key']}"
        elements.append({
            "type": "rectangle", "name": b["key"],
            "config": {"text": {"fixed": b["title"], "mode": "fixed"}, "align": "center",
                       "valign": "middle", "size": 13,
                       "color": {"fixed": "text" if b.get("later") else "#ffffff"}},
            "background": {"color": bg},
            "border": {"color": {"fixed": "#8e8e8e" if b.get("later") else "transparent"},
                       "width": 1, "radius": 4},
            "constraint": SCALE, "placement": place(b["at"]),
            "connections": [],
        })

    by_name = {e["name"]: e for e in elements}
    for i, a in enumerate(ARCH["arrows"], start=1):
        src, dst = boxes[a["from"]], boxes[a["to"]]
        s, t = anchors(src, dst)
        by_name[a["from"]]["connections"].append({
            "source": s, "target": t, "targetName": a["to"], "path": "straight",
            "color": {"fixed": "#9e9e9e"}, "size": {"fixed": 2, "min": 1, "max": 10},
            "direction": {"fixed": "both" if a.get("both") else "forward"},
        })
        if not a.get("rate"):
            continue
        ref = f"r_{i}"
        rates.append((ref, flow_rate(a["rate"])))
        overrides.append({"matcher": {"id": "byName", "options": ref},
                          "properties": [{"id": "unit", "value": "Bps"},
                                         {"id": "decimals", "value": 1}]})
        # The label sits halfway along the arrow, beside it.
        (sx, sy), (tx, ty) = point(src, s), point(dst, t)
        mx, my = (sx + tx) / 2, (sy + ty) / 2
        vertical = abs(ty - sy) > abs(tx - sx)
        lx, ly = (mx + 1, my - 1.5) if vertical else (mx - 4.5, my - 3.5)
        elements.append({
            "type": "metric-value", "name": f"rate {i}",
            "config": {"text": {"field": ref, "fixed": "", "mode": "field"},
                       "align": "left" if vertical else "center", "valign": "middle",
                       "size": 11, "color": {"fixed": "text"}},
            "background": {"color": {"fixed": "transparent"}},
            "border": {"color": {"fixed": "transparent"}},
            "constraint": SCALE, "placement": place([lx, ly, 9, 3]),
        })
        if a.get("note"):
            elements.append({
                "type": "text", "name": f"note {i}",
                "config": {"text": {"fixed": a["note"], "mode": "fixed"},
                           "align": "right" if vertical else "center", "valign": "middle",
                           "size": 11, "color": {"fixed": "text"}},
                "background": {"color": {"fixed": "transparent"}},
                "border": {"color": {"fixed": "transparent"}},
                "constraint": SCALE,
                "placement": place([lx - 11, ly, 9, 3] if vertical else [lx, ly - 2.5, 9, 3]),
            })

    targets = [
        {"datasource": DS, "refId": "health", "expr": keyed(health), "legendFormat": "{{key}}",
         "instant": True, "range": False, "format": "time_series"},
        {"datasource": DS, "refId": "rates", "expr": keyed(rates), "legendFormat": "{{key}}",
         "instant": True, "range": False, "format": "time_series"},
    ]
    return {
        "type": "canvas",
        "title": "Architecture",
        "description": ("The platform as designed (Platform Design Decisions), drawn from "
                        "architecture.yaml. A box is green when its service is healthy, orange "
                        "when degraded, red when down, grey when nothing measures it. Labels on "
                        "the arrows are bytes/s over 5 minutes, both directions (Beyla on the "
                        "host). Traffic over the host's lo is not seen."),
        "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": targets,
        "fieldConfig": {
            "defaults": {"color": {"mode": "thresholds"}, "thresholds": {"mode": "absolute", "steps": [
                {"color": "red", "value": None}, {"color": "orange", "value": 0.01},
                {"color": "green", "value": 0.999}]}},
            "overrides": overrides,
        },
        "options": {"inlineEditing": False, "showAdvancedTypes": False, "panZoom": False,
                    "infinitePan": False,
                    "root": {"type": "frame", "name": "root", "elements": elements,
                             "background": {"color": {"fixed": "transparent"}},
                             "border": {"color": {"fixed": "transparent"}}},
                    "tooltip": {"mode": "none"}},
    }


def not_on_the_map(x, y, w=24, h=8):
    """What runs but has no box: shared's namespaces, the host's process
    groups, private addresses Beyla sees."""
    boxes, nd = ARCH["boxes"], ARCH["not_drawn"]
    ns = sorted({n for b in boxes for n in b.get("namespaces", [])} | set(nd["namespaces"]))
    procs = [p for b in boxes for p in b.get("procs", [])] + nd["procs"]
    addrs = [a for b in boxes for a in b.get("addresses", [])] + nd["addresses"]
    private = r"10\..*|192\.168\..*|172\.(1[6-9]|2[0-9]|3[01])\..*"
    parts = [
        f'count by (name) (label_replace(kube_namespace_created{{cluster="shared", '
        f'namespace!~"{"|".join(ns)}"}}, "name", "namespace $1", "namespace", "(.*)"))',
        f'count by (name) (label_replace(namedprocess_namegroup_num_procs{{groupname!~"'
        f'{pq("|".join(procs))}"}}, "name", "host process $1", "groupname", "(.*)"))',
    ]
    for side in ("src_address", "dst_address"):
        parts.append(
            f'count by (name) (label_replace(rate(beyla_network_flow_bytes_total{{'
            f'{side}=~"{pq(private)}", {side}!~"{pq("|".join(addrs))}"}}[5m]) > 0, '
            f'"name", "address $1", "{side}", "(.*)"))')
    return {
        "type": "table",
        "title": "Not on the map",
        "description": ("Runs on the platform but has no box in architecture.yaml: a namespace "
                        "of shared, a process group of the host, a private address Beyla sees. "
                        "Empty when the map is complete."),
        "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [{"datasource": DS, "refId": "A", "expr": " or ".join(parts),
                     "format": "table", "instant": True, "range": False}],
        "transformations": [{"id": "organize", "options": {
            "excludeByName": {"Time": True, "Value": True},
            "renameByName": {"name": "not on the map"}}}],
        "options": {"showHeader": True},
    }


panels = [
    architecture(0, 0),
    not_on_the_map(0, 28),
    table("Flows", 0, 36),
    node_graph("Zones", "Bytes/s between the platform's zones (Platform Design Decisions, Zones).",
               "src_cidr", "dst_cidr", zoned, 0, 48, h=12),
]
for i, p in enumerate(panels, start=1):
    p["id"] = i

dashboard = {
    "title": "Platform topology",
    "uid": "platform-topology",
    "description": "Who talks to whom on the host and its VMs (Beyla network flows, TAE-139).",
    "tags": ["platform", "network", "topology"],
    "timezone": "browser",
    "schemaVersion": 39,
    "editable": False,
    "refresh": "1m",
    "time": {"from": "now-15m", "to": "now"},
    "panels": panels,
    "templating": {"list": []},
}
print(json.dumps(dashboard, indent=2))
