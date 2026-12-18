"""Builds proxmox.json, a focused dashboard for the Proxmox VE host "pve".

Run from this folder:  python build_proxmox.py
Edit the panels here, not the JSON: the JSON is generated.

Data source: node_exporter installed on the host itself (apt package
prometheus-node-exporter), scraped through observability/extras/scrapeconfig-proxmox.yaml
as job "proxmox-node". It sees the hardware and the host OS (CPU, RAM, disks,
temperatures, network), but not the individual VMs: for that the Proxmox API is needed.
"""

from dashlib import bargauge, row, stat, target, thresholds, timeseries, write

H = 'job="proxmox-node"'
# Physical disks only: LVM creates one dm-* device per VM disk, which would be noise.
DISKS = 'device=~"sd[a-z]+|nvme[0-9]+n[0-9]+|vd[a-z]+|hd[a-z]+"'
# Bridges and physical NICs; tap*/veth*/fw* are per-guest virtual interfaces.
NICS = 'device=~"vmbr.*|en.*|eth.*|wl.*"'
FS = 'fstype!~"tmpfs|ramfs|overlay|squashfs|fuse.*|nsfs|efivarfs", mountpoint!~"/run.*|/boot/efi"'

pct = thresholds((0, "green"), (0.75, "orange"), (0.9, "red"))
temp = thresholds((0, "green"), (70, "orange"), (85, "red"))
panels = []

# ------------------------------------------------------------------ health ----
y = 0
panels.append(row("Host pve - is it OK?", y))
y += 1
up = stat("Up", "1 when Prometheus can scrape node_exporter on the host.",
          f'up{{{H}}}', x=0, y=y, steps=thresholds((0, "red"), (1, "green")))
up["fieldConfig"]["defaults"]["mappings"] = [
    {"type": "value", "options": {"0": {"text": "DOWN"}, "1": {"text": "UP"}}}]
panels.append(up)
panels.append(stat("Uptime", "Time since the host last booted.",
                   f'time() - node_boot_time_seconds{{{H}}}', x=3, y=y, unit="s",
                   steps=thresholds((0, "blue"))))
panels.append(stat("CPU", "Share of CPU time not idle, all cores, 5-minute average.",
                   f'1 - avg(rate(node_cpu_seconds_total{{{H},mode="idle"}}[5m]))',
                   x=6, y=y, unit="percentunit", steps=pct))
panels.append(stat("RAM", "1 - MemAvailable/MemTotal. On a hypervisor this is mostly the VMs' memory.",
                   f'1 - node_memory_MemAvailable_bytes{{{H}}} / node_memory_MemTotal_bytes{{{H}}}',
                   x=9, y=y, unit="percentunit", steps=pct))
panels.append(stat("Swap used", "Swap in use. A little is fine; a growing number means the host is short on RAM and VMs will slow down.",
                   f'node_memory_SwapTotal_bytes{{{H}}} - node_memory_SwapFree_bytes{{{H}}}',
                   x=12, y=y, unit="bytes", decimals=1,
                   steps=thresholds((0, "green"), (512 * 1024 ** 2, "orange"), (2 * 1024 ** 3, "red"))))
panels.append(stat("Root disk", "Used space on / (Proxmox itself, ISOs, templates and backups on storage 'local').",
                   f'1 - node_filesystem_avail_bytes{{{H},mountpoint="/"}} / node_filesystem_size_bytes{{{H},mountpoint="/"}}',
                   x=15, y=y, unit="percentunit", steps=pct))
panels.append(stat("CPU temperature", "Hottest CPU sensor (coretemp). The i5-9500T throttles at 100 C; above 85 C check fans and dust.",
                   f'max(node_hwmon_temp_celsius{{{H}}} * on(chip, sensor) group_left(label) node_hwmon_sensor_label{{{H},label=~"Package.*|Core.*"}}) '
                   f'or max(node_hwmon_temp_celsius{{{H}}})',
                   x=18, y=y, unit="celsius", steps=temp))
panels.append(stat("Load (5m) per core", "5-minute load average divided by the number of cores. Above 1 means work is waiting for a CPU.",
                   f'node_load5{{{H}}} / scalar(count(node_cpu_seconds_total{{{H},mode="idle"}}))',
                   x=21, y=y, unit="none", decimals=2,
                   steps=thresholds((0, "green"), (0.8, "orange"), (1.2, "red"))))
y += 4

# ------------------------------------------------------------- cpu & ram ----
panels.append(row("CPU and memory", y))
y += 1
panels.append(timeseries(
    "CPU by mode", "Where CPU time goes. user = VMs and programs, system = kernel, iowait = waiting for disks (high iowait means the disk is the bottleneck, not the CPU).",
    [target(f'sum by (mode)(rate(node_cpu_seconds_total{{{H},mode!~"idle"}}[5m])) '
            f'/ scalar(count(node_cpu_seconds_total{{{H},mode="idle"}}))', "{{mode}}")],
    x=0, y=y, w=12, maxv=1, stack=True))
panels.append(timeseries(
    "Memory", "Used = MemTotal - MemAvailable (real pressure). Cache can be freed when VMs need it.",
    [target(f'node_memory_MemTotal_bytes{{{H}}} - node_memory_MemAvailable_bytes{{{H}}}', "used", ref="A"),
     target(f'node_memory_Cached_bytes{{{H}}} + node_memory_Buffers_bytes{{{H}}}', "cache + buffers", ref="B"),
     target(f'node_memory_MemTotal_bytes{{{H}}}', "total", ref="C")],
    x=12, y=y, w=12, unit="bytes"))
panels[-1]["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": "total"}, "properties": [
    {"id": "custom.fillOpacity", "value": 0},
    {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
    {"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]}]
y += 8
panels.append(timeseries(
    "Load average", "Number of processes running or waiting for CPU/disk. Compare with the dashed line (number of cores).",
    [target(f'node_load1{{{H}}}', "1m", ref="A"), target(f'node_load5{{{H}}}', "5m", ref="B"),
     target(f'node_load15{{{H}}}', "15m", ref="C"),
     target(f'count(node_cpu_seconds_total{{{H},mode="idle"}})', "cores", ref="D")],
    x=0, y=y, w=8, unit="short"))
panels[-1]["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": "cores"}, "properties": [
    {"id": "custom.fillOpacity", "value": 0},
    {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
    {"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]}]
panels.append(timeseries(
    "Pressure (PSI)", "Share of time at least one task was stalled waiting for CPU, memory or I/O. This is the most direct 'is the host struggling?' signal; near 0 is good.",
    [target(f'rate(node_pressure_cpu_waiting_seconds_total{{{H}}}[5m])', "CPU", ref="A"),
     target(f'rate(node_pressure_memory_waiting_seconds_total{{{H}}}[5m])', "memory", ref="B"),
     target(f'rate(node_pressure_io_waiting_seconds_total{{{H}}}[5m])', "I/O", ref="C")],
    x=8, y=y, w=8, maxv=None))
panels.append(timeseries(
    "Temperatures", "Every hardware sensor node_exporter can read (CPU package and cores, NVMe, chipset).",
    [target(f'node_hwmon_temp_celsius{{{H}}} * on(chip, sensor) group_left(label) node_hwmon_sensor_label{{{H}}} '
            # 'or on(chip, sensor)' adds only the sensors that have no label (instead of every sensor
            # twice); label_replace gives those the sensor name as their label.
            f'or on(chip, sensor) label_replace(node_hwmon_temp_celsius{{{H}}}, "label", "$1", "sensor", "(.*)")',
            "{{label}} ({{chip}})")],
    x=16, y=y, w=8, unit="celsius", steps=temp))
panels[-1]["fieldConfig"]["defaults"].pop("min")
y += 8

# ------------------------------------------------------- disks & network ----
panels.append(row("Disks and network", y))
y += 1
panels.append(bargauge(
    "Filesystems used", "Used space per mounted filesystem. The VM disks on local-lvm (LVM thin) are not a filesystem, so they do not show here: check the thin pool in the Proxmox UI or with 'lvs'.",
    [target(f'1 - node_filesystem_avail_bytes{{{H},{FS}}} / node_filesystem_size_bytes{{{H},{FS}}}',
            "{{mountpoint}}", instant=True)],
    x=0, y=y, w=8, steps=pct))
panels.append(timeseries(
    "Disk throughput", "Bytes per second per physical disk. Writes are drawn below zero.",
    [target(f'rate(node_disk_read_bytes_total{{{H},{DISKS}}}[5m])', "{{device}} read", ref="A"),
     target(f'rate(node_disk_written_bytes_total{{{H},{DISKS}}}[5m]) * -1', "{{device}} write", ref="B")],
    x=8, y=y, w=8, unit="Bps"))
panels[-1]["fieldConfig"]["defaults"].pop("min")
panels.append(timeseries(
    "Disk busy", "Share of time the disk was handling requests. Near 100% means the disk is saturated and every VM on it waits.",
    [target(f'rate(node_disk_io_time_seconds_total{{{H},{DISKS}}}[5m])', "{{device}}")],
    x=16, y=y, w=8, maxv=1, steps=thresholds((0, "green"), (0.8, "red"))))
y += 8
panels.append(timeseries(
    "Network", "Traffic on the bridge(s) and physical NIC(s). vmbr0 carries all guest traffic. Receive is drawn below zero.",
    [target(f'rate(node_network_receive_bytes_total{{{H},{NICS}}}[5m]) * -1', "{{device}} in", ref="A"),
     target(f'rate(node_network_transmit_bytes_total{{{H},{NICS}}}[5m])', "{{device}} out", ref="B")],
    x=0, y=y, w=16, unit="Bps"))
panels[-1]["fieldConfig"]["defaults"].pop("min")
panels.append(timeseries(
    "Network errors and drops", "Packets dropped or received with errors per second. Should be 0; anything else points at a cable, NIC or switch port.",
    [target(f'sum by (device)(rate(node_network_receive_errs_total{{{H},{NICS}}}[5m]) + rate(node_network_transmit_errs_total{{{H},{NICS}}}[5m]))',
            "{{device}} errors", ref="A"),
     target(f'sum by (device)(rate(node_network_receive_drop_total{{{H},{NICS}}}[5m]) + rate(node_network_transmit_drop_total{{{H},{NICS}}}[5m]))',
            "{{device}} drops", ref="B")],
    x=16, y=y, w=8, unit="pps"))
y += 8

dashboard = {
    "uid": "homelab-proxmox",
    "title": "Proxmox Host",
    "description": "Focused view of the Proxmox VE host hardware: CPU, memory, temperatures, disks and network.",
    "tags": ["proxmox", "homelab"],
    "timezone": "browser",
    "editable": True,
    "graphTooltip": 1,
    "refresh": "30s",
    "schemaVersion": 41,
    "time": {"from": "now-6h", "to": "now"},
    "links": [{"title": "Kubernetes cluster", "type": "link", "url": "/d/homelab-k8s", "icon": "dashboard",
               "keepTime": True, "targetBlank": False, "tooltip": "", "asDropdown": False,
               "includeVars": False, "tags": []}],
    "templating": {"list": []},
    "annotations": {"list": []},
    "panels": panels,
}

write(dashboard, "proxmox.json")
