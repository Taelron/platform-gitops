#!/usr/bin/env python3
"""Check that the architecture map (architecture.yaml) and the catalogue
(catalogue.yaml) cover the platform.

    python3 check_architecture.py <path to a platform-infra checkout>

Fails when:
  - an Argo CD application in shared/apps/ has no box and is not under
    not_drawn.apps;
  - an Ansible role of platform-infra (ansible/roles/) has no box and is not
    under not_drawn.roles;
  - an nftables flow of platform-infra (ansible/group_vars/all/network.yml,
    nft_flows) has no arrow and is not under not_drawn.flows;
  - the map names an application or a role that no longer exists, or an
    arrow joins a box that does not exist;
  - an application or role has no asset in catalogue.yaml, or an asset
    runs on an asset or sits in a zone that does not exist;
  - platform-topology.json or platform-catalogue.json is not what its
    generator produces.

Run by .github/workflows/check.yml on every pull request and every day.
"""
import pathlib
import subprocess
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent


def main(infra):
    arch = yaml.safe_load((HERE / "architecture.yaml").read_text())
    boxes, arrows, nd = arch["boxes"], arch["arrows"], arch["not_drawn"]
    bad = []

    apps = set()
    for f in sorted((REPO / "shared" / "apps").glob("*.yaml")):
        for d in yaml.safe_load_all(f.read_text()):
            if isinstance(d, dict) and d.get("kind") == "Application":
                apps.add(d["metadata"]["name"])
    # The root application lives outside shared/apps.
    for f in sorted((REPO / "bootstrap").glob("*.yaml")) if (REPO / "bootstrap").is_dir() else []:
        for d in yaml.safe_load_all(f.read_text()):
            if isinstance(d, dict) and d.get("kind") == "Application":
                apps.add(d["metadata"]["name"])
    mapped_apps = {a for b in boxes for a in b.get("apps", [])} | set(nd["apps"])
    bad += [f"Argo CD application {a}: no box in architecture.yaml" for a in sorted(apps - mapped_apps)]
    bad += [f"architecture.yaml names application {a}, which does not exist"
            for a in sorted(mapped_apps - apps)]

    roles = {p.name for p in (infra / "ansible" / "roles").iterdir() if p.is_dir()}
    mapped_roles = {r for b in boxes for r in b.get("roles", [])} | set(nd["roles"])
    bad += [f"Ansible role {r}: no box in architecture.yaml" for r in sorted(roles - mapped_roles)]
    bad += [f"architecture.yaml names role {r}, which does not exist"
            for r in sorted(mapped_roles - roles)]

    network = yaml.safe_load((infra / "ansible" / "group_vars" / "all" / "network.yml").read_text())
    flows = {f["id"] for f in network["nft_flows"]}
    mapped_flows = {f for a in arrows for f in a.get("flows", [])} | {int(k) for k in nd["flows"]}
    bad += [f"nftables flow {f}: no arrow in architecture.yaml" for f in sorted(flows - mapped_flows)]

    # The catalogue (catalogue.yaml): every application and role is an asset,
    # every runs_on and zone exists.
    cat = yaml.safe_load((HERE / "catalogue.yaml").read_text())
    assets, nl = cat["assets"], cat["not_listed"]
    listed_apps = {a for x in assets for a in x.get("apps", [])} | set(nl.get("apps", {}))
    bad += [f"Argo CD application {a}: no asset in catalogue.yaml" for a in sorted(apps - listed_apps)]
    bad += [f"catalogue.yaml names application {a}, which does not exist"
            for a in sorted(listed_apps - apps)]
    listed_roles = {r for x in assets for r in x.get("roles", [])} | set(nl.get("roles", {}))
    bad += [f"Ansible role {r}: no asset in catalogue.yaml" for r in sorted(roles - listed_roles)]
    bad += [f"catalogue.yaml names role {r}, which does not exist"
            for r in sorted(listed_roles - roles)]
    rel_flows = {f for r in cat["relations"] for f in r.get("flows", [])} | {int(k) for k in nl.get("flows", {})}
    bad += [f"nftables flow {f}: no relation in catalogue.yaml" for f in sorted(flows - rel_flows)]
    asset_keys = {x["key"] for x in assets}
    bad += [f"relation {r['from']} -> {r['to']}: no such asset" for r in cat["relations"]
            if (r["from"] not in asset_keys and r["from"] != "internet") or r["to"] not in asset_keys]
    bad += [f"relation {r['from']} -> {r['to']}: type {r['type']} is not routes_to, depends_on or stores_in"
            for r in cat["relations"] if r["type"] not in ("routes_to", "depends_on", "stores_in")]
    zone_keys = {z["key"] for z in cat["zones"]}
    bad += [f"asset {x['key']}: runs_on {x['runs_on']} is no asset"
            for x in assets if x.get("runs_on") and x["runs_on"] not in asset_keys]
    bad += [f"asset {x['key']}: zone {x['zone']} is no zone" for x in assets if x["zone"] not in zone_keys]

    keys = {b["key"] for b in boxes}
    bad += [f"arrow {a['from']} -> {a['to']}: no such box"
            for a in arrows if a["from"] not in keys or a["to"] not in keys]

    generated = subprocess.run([sys.executable, str(HERE / "gen_topology.py")],
                               capture_output=True, text=True, check=True).stdout
    if generated != (HERE / "platform-topology.json").read_text():
        bad.append("platform-topology.json is stale: run gen_topology.py > platform-topology.json")
    check = subprocess.run([sys.executable, str(HERE / "gen_catalogue.py"), "--check"],
                           capture_output=True, text=True)
    if check.returncode:
        bad.append(check.stdout.strip())

    print("\n".join(bad) or "ok: every application, role and flow is on the map and in the catalogue")
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(pathlib.Path(sys.argv[1])))
