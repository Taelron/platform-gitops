#!/usr/bin/env python3
"""Generate platform-catalogue.json, the dashboard "Platform catalogue".

    python3 gen_catalogue.py > platform-catalogue.json

Edit catalogue.yaml or this file, not the JSON; Argo CD reads only the JSON
(kustomization.yaml). check_architecture.py checks the JSON is up to date.

The platform's overview, level 0: every asset of catalogue.yaml with its
type, layer, zone, what it runs on and its health, and one tile per zone
with the worst health of its assets. The catalogue is not a scraped metric:
each asset's labels are written into the query (label_replace on vector(1)),
so nothing runs to serve it.
"""
import json
import pathlib

import yaml

DS = {"type": "prometheus", "uid": "mimir"}
CAT = yaml.safe_load((pathlib.Path(__file__).parent / "catalogue.yaml").read_text())
ASSETS = CAT["assets"]
BY_KEY = {a["key"]: a for a in ASSETS}
ZONE_ORDER = {z["key"]: i for i, z in enumerate(CAT["zones"])}
LAYERS = ["edge", "network", "identity", "delivery", "data", "observability", "compute"]
TOPOLOGY = "/d/platform-topology"


def q(s):
    """A value inside a PromQL double-quoted string."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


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


def labelled(expr, labels):
    for k, v in labels.items():
        expr = f'label_replace({expr}, "{k}", "{q(v)}", "", "")'
    return expr


def info_query():
    rows = []
    for i, a in enumerate(ASSETS):
        order = f"{ZONE_ORDER[a['zone']]}{LAYERS.index(a['layer'])}{i:03d}"
        title = a["title"] + (" (planned)" if a.get("planned") else "")
        rows.append(labelled("vector(1)", {
            "asset": a["key"], "title": title, "type": a["type"], "layer": a["layer"],
            "zone": next(z["title"] for z in CAT["zones"] if z["key"] == a["zone"]),
            "runs_on": BY_KEY[a["runs_on"]]["title"] if a.get("runs_on") else "",
            "link": a.get("link", TOPOLOGY), "order": order}))
    return " or ".join(rows)


def health_query():
    return " or ".join(labelled(e, {"asset": a["key"]})
                       for a in ASSETS if (e := health_expr(a)))


def zone_expr(z):
    exprs = [health_expr(a) for a in ASSETS if a["zone"] == z["key"] and health_expr(a)]
    if not exprs:
        # A zone with nothing measured yet (test, demo): -1, shown as planned.
        return "vector(-1)"
    return "min(" + " or ".join(labelled(e, {"asset": str(i)}) for i, e in enumerate(exprs)) + ")"


MAPPINGS = [
    {"type": "value", "options": {"-1": {"text": "planned", "color": "#5a5a5a", "index": 0}}},
    {"type": "range", "options": {"from": 0.999, "to": 1, "result": {"text": "healthy", "color": "green", "index": 1}}},
    {"type": "range", "options": {"from": 0.001, "to": 0.999, "result": {"text": "degraded", "color": "orange", "index": 2}}},
    {"type": "range", "options": {"from": 0, "to": 0.001, "result": {"text": "down", "color": "red", "index": 3}}},
    {"type": "special", "options": {"match": "null", "result": {"text": "not measured", "color": "#5a5a5a", "index": 4}}},
]


def zones_panel(y):
    return {
        "type": "stat", "title": "Zones",
        "description": ("Each zone with the worst health of its assets. Click a zone for the "
                        "platform's map."),
        "datasource": DS, "gridPos": {"h": 4, "w": 24, "x": 0, "y": y},
        # One query per zone, so the tiles keep the zones' order.
        "targets": [{"datasource": DS, "refId": z["key"], "expr": zone_expr(z), "legendFormat": z["title"],
                     "instant": True, "range": False, "format": "time_series"} for z in CAT["zones"]],
        "fieldConfig": {"defaults": {"mappings": MAPPINGS, "color": {"mode": "fixed", "fixedColor": "#5a5a5a"},
                                     "links": [{"title": "Platform map", "url": TOPOLOGY}]},
                        "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "orientation": "vertical", "textMode": "value_and_name", "colorMode": "background",
                    "graphMode": "none", "justifyMode": "center", "wideLayout": True},
    }


def assets_panel(y):
    hidden = lambda n: {"matcher": {"id": "byName", "options": n},
                        "properties": [{"id": "custom.hidden", "value": True}]}
    return {
        "type": "table", "title": "Assets",
        "description": ("Every asset of the platform (catalogue.yaml), sorted by zone and layer. "
                        "Health: 1 healthy, below 1 degraded, 0 down; not measured when nothing "
                        "measures it. Click an asset for its own page."),
        "datasource": DS, "gridPos": {"h": 26, "w": 24, "x": 0, "y": y},
        "targets": [
            {"datasource": DS, "refId": "info", "expr": info_query(), "format": "table",
             "instant": True, "range": False},
            {"datasource": DS, "refId": "health", "expr": health_query(), "format": "table",
             "instant": True, "range": False},
        ],
        "transformations": [
            {"id": "joinByField", "options": {"byField": "asset", "mode": "outer"}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Value #info": True},
                "indexByName": {"order": 0, "title": 1, "type": 2, "layer": 3, "zone": 4, "runs_on": 5,
                                "Value #health": 6, "asset": 7, "link": 8},
                "renameByName": {"title": "asset", "asset": "key", "runs_on": "runs on",
                                 "Value #health": "health"}}},
            {"id": "sortBy", "options": {"sort": [{"field": "order"}]}},
        ],
        "fieldConfig": {
            "defaults": {"custom": {"align": "left"}},
            "overrides": [
                hidden("order"), hidden("link"), hidden("key"),
                {"matcher": {"id": "byName", "options": "asset"},
                 "properties": [{"id": "links", "value": [{"title": "Open", "url": "${__data.fields.link}"}]},
                                {"id": "custom.width", "value": 340}]},
                {"matcher": {"id": "byName", "options": "health"},
                 "properties": [{"id": "mappings", "value": MAPPINGS},
                                {"id": "custom.cellOptions", "value": {"type": "color-background"}},
                                {"id": "color", "value": {"mode": "fixed", "fixedColor": "#5a5a5a"}},
                                {"id": "custom.width", "value": 130}]},
            ]},
        "options": {"showHeader": True, "cellHeight": "sm"},
    }


panels = [zones_panel(0), assets_panel(4)]
for i, p in enumerate(panels, start=1):
    p["id"] = i

print(json.dumps({
    "title": "Platform catalogue",
    "uid": "platform-catalogue",
    "description": "Every asset of the platform, where it runs and its health (catalogue.yaml, TAE-139).",
    "tags": ["platform", "catalogue"],
    "timezone": "browser",
    "schemaVersion": 39,
    "editable": False,
    "refresh": "1m",
    "time": {"from": "now-15m", "to": "now"},
    "panels": panels,
    "templating": {"list": []},
}, indent=2))
