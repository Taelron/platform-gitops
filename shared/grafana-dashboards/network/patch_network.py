#!/usr/bin/env python3
"""Fit Cilium's Hubble dashboards to this platform, in place.

    python3 patch_network.py

Run it after downloading a new revision of the dashboards (kustomization.yaml
says which); running it again changes nothing.

  - Rate windows: [1m] becomes [$__rate_interval]. Alloy scrapes every 60 s,
    so a 1-minute window never holds two samples and rate() returns nothing.
  - The cluster variable reads hubble_flows_processed_total: the dashboards
    read cilium_version, a Cilium agent metric that is not scraped here (only
    Hubble's, port 9965), so the variable stayed empty and matched nothing.
  - Panels on metrics Hubble does not produce here say so in their
    description: DNS (needs Cilium's DNS proxy, under an L7 DNS policy), HTTP
    and port distribution (not enabled; Kiali shows HTTP for the mesh).
"""
import json
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
ABSENT = {
    "hubble_dns_": "No data on this platform: Hubble counts DNS only through Cilium's "
                   "DNS proxy, which needs an L7 DNS policy (not in place).",
    "hubble_http_": "No data on this platform: Hubble's HTTP metrics are not enabled; "
                    "Kiali shows HTTP for the workloads in the mesh.",
    "hubble_port_distribution_": "No data on this platform: Hubble's port-distribution "
                                 "metric is not enabled.",
}
NOTE = ("Patched for the Taelron Platform by patch_network.py: rate windows of "
        "$__rate_interval (60 s scrapes), the cluster variable from Hubble's own "
        "metrics. DNS, HTTP and port panels have no data here; each says why.")


def patch(d):
    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("expr"), str):
                o["expr"] = o["expr"].replace("[1m]", "[$__rate_interval]")
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(d)
    for v in d.get("templating", {}).get("list", []):
        if v.get("name") == "cluster":
            q = "label_values(hubble_flows_processed_total, cluster)"
            v["definition"] = q
            v["query"] = {"query": q, "refId": "StandardVariableQuery"}
    for p in d.get("panels", []) + [q for r in d.get("panels", []) for q in r.get("panels", [])]:
        exprs = " ".join(t.get("expr", "") for t in p.get("targets", []))
        for prefix, why in ABSENT.items():
            if re.search(prefix, exprs):
                p["description"] = why
                break
    d["description"] = NOTE
    return d


for f in sorted(HERE.glob("hubble-*.json")):
    text = f.read_text()
    # Written with a 2-space indent: upstream's overview mixes 4 and 2
    # spaces, so read its changes with git diff -w.
    out = json.dumps(patch(json.loads(text)), indent=2, ensure_ascii=False)
    f.write_text(out + ("\n" if text.endswith("\n") else ""))
    print(f"patched {f.name}")
