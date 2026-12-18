"""Builds k8s-cluster.json, a single focused dashboard for the homelab cluster.

Run from this folder:  python build_k8s_cluster.py
Edit the panels here, not the JSON: the JSON is generated.

Data sources (all from kube-prometheus-stack):
  node_*  -> node-exporter (one pod per node, the VM itself)
  kube_*  -> kube-state-metrics (what the API server says: desired vs actual)
  container_* -> cAdvisor inside the kubelet (real usage per container)
"""

from dashlib import bargauge, row, stat, table, target, thresholds, timeseries, write

# node-exporter labels series by "instance" (IP:9100). Joining with node_uname_info
# copies its "nodename" label over, so legends show k8s-cp-1 instead of an IP.
BY_NODE = "* on(instance) group_left(nodename) node_uname_info"
NET_DEVICES = 'device!~"lo|cali.*|veth.*|tunl.*|vxlan.*|docker.*|kube.*"'

def requested_share(resource):
    # A node where no pod sets requests has no series at all, and the division would drop it.
    # "or ... * 0" fills in 0 for those nodes, so every node shows up.
    alloc = f'sum by (node)(kube_node_status_allocatable{{resource="{resource}"}})'
    req = f'sum by (node)(kube_pod_container_resource_requests{{resource="{resource}"}})'
    return f'({req} or {alloc} * 0) / {alloc}'


panels = []

# ---------------------------------------------------------------- health ----
y = 0
panels.append(row("Is the cluster OK?", y))
y += 1
health = [
    ("Nodes NotReady", "Nodes whose Ready condition is not true. Should be 0.",
     'count(kube_node_info) - sum(kube_node_status_condition{condition="Ready",status="true"})'),
    ("Pods stuck", "Pods in phase Pending, Failed or Unknown (not scheduled, crashed out, or node lost).",
     'sum(kube_pod_status_phase{phase=~"Pending|Failed|Unknown"})'),
    ("Containers not ready", "Running containers that fail their readiness probe. Completed Job pods are ignored.",
     'count(kube_pod_container_status_ready == 0 unless on(namespace,pod) (kube_pod_status_phase{phase="Succeeded"} == 1)) or vector(0)'),
    ("Restarts (1h)", "Container restarts in the last hour. A few after a node reboot are normal; a steady climb is a crash loop.",
     'round(sum(increase(kube_pod_container_status_restarts_total[1h])))'),
    ("OOM kills (24h)", "Processes killed by the Linux kernel for lack of memory on any node, last 24 h. This is what made worker-1 flap.",
     'sum(increase(node_vmstat_oom_kill[24h]))'),
    ("Deployments degraded", "Deployments with fewer available replicas than desired.",
     'count(kube_deployment_status_replicas_available < kube_deployment_spec_replicas) or vector(0)'),
    ("Alerts firing", "Prometheus alerts currently firing (Watchdog and InfoInhibitor are always on by design and are excluded). Details in Alerting > Alert rules.",
     'count(ALERTS{alertstate="firing",alertname!~"Watchdog|InfoInhibitor"}) or vector(0)'),
]
for i, (t, d, e) in enumerate(health):
    panels.append(stat(t, d, e, x=i * 3, y=y))
panels.append(stat(
    "Cluster memory used", "Memory in use across all nodes (MemTotal - MemAvailable), as a share of total.",
    '1 - sum(node_memory_MemAvailable_bytes) / sum(node_memory_MemTotal_bytes)',
    x=21, y=y, unit="percentunit",
    steps=thresholds((0, "green"), (0.75, "orange"), (0.9, "red"))))
y += 4

# ----------------------------------------------------------------- nodes ----
panels.append(row("Nodes", y))
y += 1
usage_steps = thresholds((0, "green"), (0.8, "red"))
panels.append(timeseries(
    "CPU usage per node", "Share of the node's CPU time not spent idle, averaged over 5 minutes.",
    [target(f'(1 - avg by (instance)(rate(node_cpu_seconds_total{{mode="idle"}}[5m]))) {BY_NODE}',
            "{{nodename}}")], x=0, y=y, maxv=1, steps=usage_steps))
panels.append(timeseries(
    "Memory usage per node",
    "1 - MemAvailable/MemTotal. MemAvailable counts page cache the kernel can free, so this is real pressure, not just 'used'.",
    [target(f'(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) {BY_NODE}',
            "{{nodename}}")], x=8, y=y, maxv=1, steps=usage_steps))
panels.append(timeseries(
    "Network traffic per node", "Bytes per second on the physical interfaces (Calico and pod veth interfaces excluded). Receive is drawn below zero.",
    [target(f'sum by (instance)(rate(node_network_receive_bytes_total{{{NET_DEVICES}}}[5m])) {BY_NODE} * -1',
            "{{nodename}} in", ref="A"),
     target(f'sum by (instance)(rate(node_network_transmit_bytes_total{{{NET_DEVICES}}}[5m])) {BY_NODE}',
            "{{nodename}} out", ref="B")],
    x=16, y=y, unit="Bps"))
panels[-1]["fieldConfig"]["defaults"].pop("min")
y += 8
panels.append(bargauge(
    "Root disk used", "Share of the / filesystem in use on each node. Images, logs and local-path volumes all live here.",
    [target('max by (instance)(1 - node_filesystem_avail_bytes{mountpoint="/",fstype!="rootfs"} '
            '/ node_filesystem_size_bytes{mountpoint="/",fstype!="rootfs"}) ' + BY_NODE,
            "{{nodename}}", instant=True)], x=0, y=y, h=7))
panels.append(bargauge(
    "Memory requested vs allocatable",
    "Sum of the memory requests of pods on the node, divided by what the node can hand out. The scheduler uses requests, not real usage: near 100% means no new pod fits, even if the node looks idle.",
    [target(f'{requested_share("memory")}', "{{node}}", instant=True)],
    x=8, y=y, h=7))
panels.append(bargauge(
    "CPU requested vs allocatable", "Same idea as memory: CPU requests on the node / allocatable CPU.",
    [target(f'{requested_share("cpu")}', "{{node}}", instant=True)],
    x=16, y=y, h=7))
y += 7

# ------------------------------------------------------------- workloads ----
panels.append(row("Workloads", y))
y += 1
panels.append(timeseries(
    "Memory by namespace", "Working set memory (what the OOM killer looks at) summed per namespace.",
    [target('sum by (namespace)(container_memory_working_set_bytes{container!="",image!=""})', "{{namespace}}")],
    x=0, y=y, w=12, unit="bytes", stack=True))
panels.append(timeseries(
    "CPU by namespace", "CPU cores in use, summed per namespace (1 = one full core).",
    [target('sum by (namespace)(rate(container_cpu_usage_seconds_total{container!="",image!=""}[5m]))', "{{namespace}}")],
    x=12, y=y, w=12, unit="short", stack=True))
y += 8
panels.append(bargauge(
    "Top 10 pods by memory", "Current working set memory per pod.",
    [target('topk(10, sum by (namespace, pod)(container_memory_working_set_bytes{container!="",image!=""}))',
            "{{namespace}}/{{pod}}", instant=True)],
    x=0, y=y, w=12, h=9, unit="bytes", maxv=None,
    steps=thresholds((0, "blue"), (1024 ** 3, "orange"))))
panels.append(bargauge(
    "Top 10 pods by CPU", "CPU cores in use per pod, 5-minute average.",
    [target('topk(10, sum by (namespace, pod)(rate(container_cpu_usage_seconds_total{container!="",image!=""}[5m])))',
            "{{namespace}}/{{pod}}", instant=True)],
    x=12, y=y, w=12, h=9, unit="short", maxv=None,
    steps=thresholds((0, "blue"), (0.5, "orange"))))
y += 9
panels.append(table(
    "Restarts in selected time range", "Containers that restarted at least once in the dashboard's time range. Change the range top right to look further back.",
    'round(sum by (namespace, pod, container)(increase(kube_pod_container_status_restarts_total[$__range]))) > 0',
    x=0, y=y, columns=["namespace", "pod", "container"], value_name="Restarts"))
panels.append(table(
    "Containers not ready (now)", "Containers failing their readiness probe right now.",
    '(kube_pod_container_status_ready == 0 unless on(namespace,pod) (kube_pod_status_phase{phase="Succeeded"} == 1))',
    x=12, y=y, columns=["namespace", "pod", "container"], value_name="Ready"))
y += 8

dashboard = {
    "uid": "homelab-k8s",
    "title": "Kubernetes Cluster",
    "description": "Focused health view of the homelab cluster: nodes, capacity and problem workloads.",
    "tags": ["kubernetes", "homelab"],
    "timezone": "browser",
    "editable": True,
    "graphTooltip": 1,
    "refresh": "30s",
    "schemaVersion": 41,
    "time": {"from": "now-6h", "to": "now"},
    "links": [{"title": "Proxmox host", "type": "link", "url": "/d/homelab-proxmox", "icon": "dashboard",
               "keepTime": True, "targetBlank": False, "tooltip": "", "asDropdown": False,
               "includeVars": False, "tags": []}],
    "templating": {"list": []},
    "annotations": {"list": []},
    "panels": panels,
}

write(dashboard, "k8s-cluster.json")
