#!/usr/bin/env python3
"""Fit the community dashboards of the host's PostgreSQL and BIND, in place.

    python3 patch_host.py

Run it after downloading a new revision (kustomization.yaml says which);
running it again changes nothing.

postgresql.json (grafana.com 9628, "PostgreSQL Database"):
  - its namespace and release variables read Kubernetes labels
    (kubernetes_namespace, release) that the host's metrics do not have:
    both are removed, the queries no longer filter on release, and instance
    comes from pg_up (Alloy's exporter, job integrations/postgres).
  - CPU, memory, open files and start time read the exporter's own process
    metrics, which an exporter inside Alloy does not have: they read
    PostgreSQL's processes instead (Alloy's process exporter, group
    postgresql).

bind.json (grafana.com 12309, "Bind9 Exporter DNS"):
  - rate windows of [120s] become [$__rate_interval]: two samples at most
    with Alloy's 60 s scrapes.
  - the host panels (node_*) expect node_exporter at bind_exporter's
    address: they read the host's Alloy (job integrations/unix) through a
    variable host, from bind_up's host label.
"""
import json
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
NOTE = ("Patched for the Taelron Platform by patch_host.py (grafana-dashboards/host). "
        "Panels on events that have not happened yet, or on DNSSEC validation, "
        "which BIND does not do here, stay empty.")


def walk_exprs(o, fix):
    if isinstance(o, dict):
        if isinstance(o.get("expr"), str):
            o["expr"] = fix(o["expr"])
        for v in o.values():
            walk_exprs(v, fix)
    elif isinstance(o, list):
        for v in o:
            walk_exprs(v, fix)


PG_PROCESS = {
    "process_cpu_seconds_total": 'namedprocess_namegroup_cpu_seconds_total{groupname="postgresql"}',
    "process_resident_memory_bytes": 'namedprocess_namegroup_memory_bytes{groupname="postgresql", memtype="resident"}',
    "process_virtual_memory_bytes": 'namedprocess_namegroup_memory_bytes{groupname="postgresql", memtype="virtual"}',
    "process_open_fds": 'namedprocess_namegroup_open_filedesc{groupname="postgresql"}',
    "pg_postmaster_start_time_seconds": 'namedprocess_namegroup_oldest_start_time_seconds{groupname="postgresql"}',
}


def pg_expr(e):
    e = re.sub(r'release="\$release",\s*', "", e)
    for old, new in PG_PROCESS.items():
        e = re.sub(old + r'\{[^}]*\}', new, e)
    # Memory is a gauge: the upstream rate() of it is dropped.
    e = re.sub(r'rate\((namedprocess_namegroup_memory_bytes\{[^}]*\})\[[^]]+\]\)', r"\1", e)
    return e


def postgresql(d):
    walk_exprs(d, pg_expr)
    keep = []
    for v in d["templating"]["list"]:
        if v.get("name") in ("namespace", "release"):
            continue
        if v.get("name") == "instance":
            q = "label_values(pg_up, instance)"
            v.update({"query": {"query": q, "refId": "StandardVariableQuery"},
                      "definition": q, "regex": ""})
        keep.append(v)
    d["templating"]["list"] = keep
    return d


def bind_expr(e):
    e = e.replace("[120s]", "[$__rate_interval]")
    if "node_" in e:
        e = re.sub(r'instance=~"\$node:?\.\*"', 'job="integrations/unix", host="$host"', e)
    return e


def bind(d):
    walk_exprs(d, bind_expr)
    names = [v.get("name") for v in d["templating"]["list"]]
    if "host" not in names:
        q = "label_values(bind_up, host)"
        d["templating"]["list"].append({
            "name": "host", "label": "Host", "type": "query", "hide": 0,
            "datasource": {"type": "prometheus", "uid": "$datasource"},
            "query": {"query": q, "refId": "StandardVariableQuery"}, "definition": q,
            "refresh": 1, "includeAll": False, "multi": False, "options": [], "current": {}})
    return d


for name, fix in (("postgresql.json", postgresql), ("bind.json", bind)):
    f = HERE / name
    d = fix(json.loads(f.read_text()))
    d["description"] = NOTE
    f.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n")
    print(f"patched {name}")
