#!/usr/bin/env python3
"""Generate platform-topology.json, the Platform topology dashboard.

    python3 gen_topology.py > platform-topology.json

Edit this file, not the JSON; Argo CD reads only the JSON (kustomization.yaml).

Who talks to whom on the host and its VMs, from Beyla's network flows in the
host's Alloy (beyla_network_flow_bytes_total: src_address, dst_address,
src_cidr, dst_cidr), drawn as Grafana node graphs: one by zone, one by
address. Addresses are named from Platform Design Decisions (Zones, Where
services listen). Host-to-host traffic over lo is not seen.
"""
import json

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


def services_graph(title, desc, x, y, w=24, h=18):
    """Node graph by name: every address a rule names joins its name's node,
    every other address joins "internet"; flows under 1 B/s are left out."""
    pairs = f"sum by (src_address, dst_address) ({RATE})"
    named = titled(titled(pairs, "src_address", "source", "internet"), "dst_address", "target", "internet")
    edges = f'label_join(sum by (source, target) ({named}) > 1, "id", "->", "source", "target")'
    by_src = titled(f"sum by (src_address) ({RATE})", "src_address", "id", "internet")
    by_dst = titled(f"sum by (dst_address) ({RATE})", "dst_address", "id", "internet")
    nodes = (f'label_replace((sum by (id) ({by_src}) or sum by (id) ({by_dst})) > 1, '
             f'"title", "$1", "id", "(.*)")')
    panel = node_graph(title, desc, "src_address", "dst_address", titled, x, y, w, h)
    panel["targets"][0]["expr"] = nodes
    panel["targets"][1]["expr"] = edges
    return panel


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


panels = [
    node_graph("Zones", "Bytes/s between the platform's zones (Platform Design Decisions, Zones).",
               "src_cidr", "dst_cidr", zoned, 0, 0, h=12),
    services_graph("Services",
                   "Bytes/s between the platform's services, named from Platform Design Decisions "
                   "(Zones, Where services listen); every public address is one node, internet. "
                   "Flows under 1 B/s are left out; the table below has every address. "
                   "Host-to-host traffic (over lo) is not seen.", 0, 12),
    table("Flows", 0, 30),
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
