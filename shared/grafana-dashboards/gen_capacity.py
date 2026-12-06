#!/usr/bin/env python3
"""Generate platform-capacity.json, the Platform capacity dashboard.

    python3 gen_capacity.py > platform-capacity.json

Edit this file, not the JSON; Argo CD reads only the JSON (kustomization.yaml).
"""
import json

DS = {"type": "prometheus", "uid": "mimir"}
HOST = 'host="platform-aws-01"'
FS = 'fstype=~"xfs|ext4", mountpoint!~"/boot|/var/lib/containers/.*"'
panels = []
pid = [0]


def nid():
    pid[0] += 1
    return pid[0]


def row(title, y):
    panels.append({"type": "row", "title": title, "id": nid(), "collapsed": False,
                   "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})


def target(expr, legend="", instant=False):
    t = {"datasource": DS, "expr": expr, "refId": "A", "legendFormat": legend}
    if instant:
        t["instant"] = True
        t["range"] = False
    return t


def stat(title, expr, unit, x, y, w=4, h=4, thresholds=None, desc=""):
    panels.append({
        "type": "stat", "title": title, "id": nid(), "datasource": DS, "description": desc,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [target(expr)],
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background",
                    "graphMode": "area", "textMode": "value"},
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 1,
                                     "thresholds": {"mode": "absolute", "steps": thresholds or [
                                         {"color": "green", "value": None},
                                         {"color": "orange", "value": 70},
                                         {"color": "red", "value": 85}]}},
                        "overrides": []},
    })


def ts(title, targets, unit, x, y, w=12, h=9, stack=True, desc=""):
    panels.append({
        "type": "timeseries", "title": title, "id": nid(), "datasource": DS, "description": desc,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [dict(t, refId=chr(65 + i)) for i, t in enumerate(targets)],
        "options": {"legend": {"displayMode": "table", "placement": "right",
                               "calcs": ["mean", "max", "lastNotNull"], "sortBy": "Mean", "sortDesc": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
        "fieldConfig": {"defaults": {"unit": unit, "custom": {
            "stacking": {"mode": "normal" if stack else "none"}, "fillOpacity": 30 if stack else 0,
            "lineWidth": 1, "showPoints": "never"}}, "overrides": []},
    })


def bargauge(title, expr, legend, unit, x, y, w=12, h=9, desc=""):
    panels.append({
        "type": "bargauge", "title": title, "id": nid(), "datasource": DS, "description": desc,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [target(expr, legend, instant=True)],
        "options": {"orientation": "horizontal", "displayMode": "gradient",
                    "reduceOptions": {"calcs": ["lastNotNull"]}, "showUnfilled": True},
        "fieldConfig": {"defaults": {"unit": unit, "min": 0, "max": 100, "decimals": 0,
                                     "thresholds": {"mode": "absolute", "steps": [
                                         {"color": "green", "value": None},
                                         {"color": "orange", "value": 70},
                                         {"color": "red", "value": 85}]}},
                        "overrides": []},
    })


# --- Host --------------------------------------------------------------------
row("Host platform-aws-01 (16 vCPU, 128 GB)", 0)
stat("CPU used", f'100 * (1 - avg(rate(node_cpu_seconds_total{{{HOST}, mode="idle"}}[5m])))', "percent", 0, 1)
stat("Memory used", f'100 * (1 - node_memory_MemAvailable_bytes{{{HOST}}} / node_memory_MemTotal_bytes{{{HOST}}})',
     "percent", 4, 1)
stat("Memory available", f'node_memory_MemAvailable_bytes{{{HOST}}}', "bytes", 8, 1,
     thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 20 * 2**30},
                 {"color": "green", "value": 45 * 2**30}],
     desc="Memory the host can still give, VMs included. test and demo need 40 GB (16 + 24, sizing table).")
stat("Idle cores, 1 h average", f'sum(rate(node_cpu_seconds_total{{{HOST}, mode="idle"}}[1h]))', "none", 12, 1,
     thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 4}, {"color": "green", "value": 8}],
     desc="Cores left unused on average. vCPUs are shared about 1.6 to 1 (sizing table).")
stat("Load, 15 min", f'node_load15{{{HOST}}}', "none", 16, 1,
     thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 12}, {"color": "red", "value": 16}])
stat("Root disk used", f'100 * (1 - node_filesystem_avail_bytes{{{HOST}, mountpoint="/"}} '
                       f'/ node_filesystem_size_bytes{{{HOST}, mountpoint="/"}})', "percent", 20, 1)
ts("CPU per service and VM (cores)",
   [target(f'sum by (groupname) (rate(namedprocess_namegroup_cpu_seconds_total{{{HOST}}}[5m]))', "{{groupname}}")],
   "none", 0, 5, desc="Groups from the host's Alloy (process exporter): vm:<domain> is a cluster node.")
ts("Memory per service and VM (resident)",
   [target(f'sum by (groupname) (namedprocess_namegroup_memory_bytes{{{HOST}, memtype="resident"}})', "{{groupname}}")],
   "bytes", 12, 5)
bargauge("Volumes used", f'100 * (1 - node_filesystem_avail_bytes{{{HOST}, {FS}}} / node_filesystem_size_bytes{{{HOST}, {FS}}})',
         "{{mountpoint}}", "percent", 0, 14, desc="Each EBS volume of the host: OS, k3s, PostgreSQL, AAP, Garage, cluster pools.")
ts("Disk throughput per volume",
   [target(f'sum by (device) (rate(node_disk_read_bytes_total{{{HOST}}}[5m]) + rate(node_disk_written_bytes_total{{{HOST}}}[5m]))',
           "{{device}}")], "Bps", 12, 14, stack=False,
   desc="gp3 gives each volume 125 MB/s and 3,000 IOPS (decision 14).")

# --- Clusters ----------------------------------------------------------------
row("Clusters (nodes, requests against allocatable)", 23)
ts("Node CPU used (cores)",
   [target('sum by (cluster, instance) (rate(node_cpu_seconds_total{cluster!="", mode!="idle"}[5m]))',
           "{{cluster}} {{instance}}")], "none", 0, 24, stack=False)
ts("Node memory used",
   [target('node_memory_MemTotal_bytes{cluster!=""} - node_memory_MemAvailable_bytes{cluster!=""}',
           "{{cluster}} {{instance}}")], "bytes", 12, 24, stack=False)
bargauge("CPU requested / allocatable",
         '100 * sum by (cluster) (kube_pod_container_resource_requests{resource="cpu"}) '
         '/ sum by (cluster) (kube_node_status_allocatable{resource="cpu"})',
         "{{cluster}}", "percent", 0, 33, h=6,
         desc="What pods reserve, from kube-state-metrics. Above 100 % no new pod is scheduled.")
bargauge("Memory requested / allocatable",
         '100 * sum by (cluster) (kube_pod_container_resource_requests{resource="memory"}) '
         '/ sum by (cluster) (kube_node_status_allocatable{resource="memory"})',
         "{{cluster}}", "percent", 12, 33, h=6)

# --- Sizing --------------------------------------------------------------------
row("Sizing table (Platform Design Decisions)", 39)
panels.append({
    "type": "text", "title": "Planned", "id": nid(), "gridPos": {"h": 8, "w": 24, "x": 0, "y": 40},
    "options": {"mode": "markdown", "content": (
        "| Where | What | vCPU | RAM GB |\n|--|--|--|--|\n"
        "| Host | RHEL, HAProxy, BIND, PostgreSQL, Garage, Alloy | 2 | 8 |\n"
        "| Host | AAP 2.7 | 4 | 16 |\n"
        "| Host | k3s with Rancher Manager | 4 | 12 |\n"
        "| KVM | shared | 6 | 24 |\n"
        "| KVM | test (planned) | 4 | 16 |\n"
        "| KVM | demo (planned) | 6 | 24 |\n"
        "| | **Total, of 16 vCPU and 128 GB** | **26** | **100** |\n\n"
        "Compare with the measured groups above; resize from what Alloy measures (sizing table).")},
})

dashboard = {
    "title": "Platform capacity",
    "uid": "platform-capacity",
    "description": "What the host and the clusters use, to size test and demo (TAE-139).",
    "tags": ["platform", "capacity"],
    "timezone": "browser",
    "schemaVersion": 39,
    "editable": False,
    "refresh": "1m",
    "time": {"from": "now-24h", "to": "now"},
    "panels": panels,
    "templating": {"list": []},
}
print(json.dumps(dashboard, indent=2))
