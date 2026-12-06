#!/usr/bin/env python3
"""Check that the catalogue (catalogue.yaml) covers the platform.

    python3 check_catalogue.py <path to a platform-infra checkout>

Fails when:
  - an Argo CD application in shared/apps/ or bootstrap/, or an Ansible role
    of platform-infra (ansible/roles/), is no asset and not under
    not_listed;
  - an nftables flow of platform-infra (ansible/group_vars/all/network.yml,
    nft_flows) is in no relation and not under not_listed.flows;
  - the catalogue names an application or a role that no longer exists;
  - an asset runs on an asset, or sits in a zone, that does not exist;
  - a relation joins an asset that does not exist, or has an unknown type;
  - a generated dashboard is stale (gen_catalogue.py --check,
    gen_topology.py).

Run by .github/workflows/check.yml on every pull request and every day.
"""
import pathlib
import subprocess
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
TYPES = ("routes_to", "depends_on", "stores_in")


def applications():
    apps = set()
    for folder in (REPO / "shared" / "apps", REPO / "bootstrap"):
        for f in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
            for d in yaml.safe_load_all(f.read_text()):
                if isinstance(d, dict) and d.get("kind") == "Application":
                    apps.add(d["metadata"]["name"])
    return apps


def main(infra):
    cat = yaml.safe_load((HERE / "catalogue.yaml").read_text())
    assets, relations, nl = cat["assets"], cat["relations"], cat["not_listed"]
    bad = []

    apps = applications()
    listed = {a for x in assets for a in x.get("apps", [])} | set(nl.get("apps", {}))
    bad += [f"Argo CD application {a}: no asset in catalogue.yaml" for a in sorted(apps - listed)]
    bad += [f"catalogue.yaml names application {a}, which does not exist" for a in sorted(listed - apps)]

    roles = {p.name for p in (infra / "ansible" / "roles").iterdir() if p.is_dir()}
    listed = {r for x in assets for r in x.get("roles", [])} | set(nl.get("roles", {}))
    bad += [f"Ansible role {r}: no asset in catalogue.yaml" for r in sorted(roles - listed)]
    bad += [f"catalogue.yaml names role {r}, which does not exist" for r in sorted(listed - roles)]

    network = yaml.safe_load((infra / "ansible" / "group_vars" / "all" / "network.yml").read_text())
    flows = {f["id"] for f in network["nft_flows"]}
    listed = {f for r in relations for f in r.get("flows", [])} | {int(k) for k in nl.get("flows", {})}
    bad += [f"nftables flow {f}: no relation in catalogue.yaml" for f in sorted(flows - listed)]

    keys = {x["key"] for x in assets}
    zones = {z["key"] for z in cat["zones"]}
    bad += [f"asset {x['key']}: runs_on {x['runs_on']} is no asset"
            for x in assets if x.get("runs_on") and x["runs_on"] not in keys]
    bad += [f"asset {x['key']}: zone {x['zone']} is no zone" for x in assets if x["zone"] not in zones]
    bad += [f"relation {r['from']} -> {r['to']}: no such asset" for r in relations
            if (r["from"] not in keys and r["from"] != "internet") or r["to"] not in keys]
    bad += [f"relation {r['from']} -> {r['to']}: type {r['type']} is not one of {', '.join(TYPES)}"
            for r in relations if r["type"] not in TYPES]

    check = subprocess.run([sys.executable, str(HERE / "gen_catalogue.py"), "--check"],
                           capture_output=True, text=True)
    if check.returncode:
        bad.append(check.stdout.strip() or check.stderr.strip())
    topology = subprocess.run([sys.executable, str(HERE / "gen_topology.py")],
                              capture_output=True, text=True, check=True).stdout
    if topology != (HERE / "platform-topology.json").read_text():
        bad.append("platform-topology.json is stale: run gen_topology.py > platform-topology.json")

    print("\n".join(bad) or "ok: every application, role and flow is in the catalogue")
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(pathlib.Path(sys.argv[1])))
