# PVE CPU • GPU • Memory Modern Monitor

![Version](https://img.shields.io/badge/version-0.2.3-blue)
![Proxmox VE](https://img.shields.io/badge/Proxmox%20VE-9.x-E57000)
![Python](https://img.shields.io/badge/Python-3-3776AB)
![NVIDIA](https://img.shields.io/badge/NVIDIA-GPU-76B900)
![AMD](https://img.shields.io/badge/AMD-GPU-ED1C24)
![Intel](https://img.shields.io/badge/Intel-GPU-0071C5)
![Languages](https://img.shields.io/badge/Language-PT--BR%20%7C%20EN-blue)
[![GitHub stars](https://img.shields.io/github/stars/BlackMix/pve-cpu--gpu-memory-modern-monitor)](https://github.com/BlackMix/pve-cpu--gpu-memory-modern-monitor/stargazers)

Real-time hardware monitoring integrated directly into the Proxmox VE host and LXC container **Summary** pages. Inspired by the Unraid dashboard, this project provides detailed CPU, RAM, and NVIDIA, AMD, and Intel GPU monitoring without requiring a separate dashboard, Docker, or Grafana.

![PVE CPU GPU Memory Modern Monitor — visual demonstration](assets/image.png)

*Illustrative promotional image; the metrics and topology displayed by the plugin depend on the server's actual hardware.*

> **v0.2.3:** Adds optional per-logical-CPU LXC utilization via Linux `perf_event_open` software CPU-clock counters scoped to the container cgroup. No extra packages or sysctl changes. Requires kernel support and permission to open perf events. Falls back to Not supported for unavailable counters. Updates from intact v0.2.2 restart only the collector.

> **v0.2.2:** Restores the independent NVIDIA host metrics query; obtains device minors from the NVIDIA procfs interface by PCI bus ID. Missing minor numbers no longer discard host metrics. NVIDIA query failures are logged at most once per minute. Also fixes the effective CPU set on PVE namespace cgroups (`/ns`), restores a grouped core grid for LXCs, and adds explicitly labelled shared-device GPU utilization alongside container compute VRAM. Per-thread container CPU and exclusive GPU engine usage remain unsupported. Upgrade from an intact v0.2.0/0.2.1 requires only a collector restart.

> **v0.2.1:** Fixes LXC Summary discovery and retries transient insertion failures. Adds browser diagnostics (`window.PVEHardwareMonitor.diagnostics()`). Upgrading from an intact v0.2.0 does not require a PVE service restart.

> **v0.2.0:** LXC hardware monitoring with CPU, Memory and GPU cards, cgroup v2 counters, explicit GPU device mappings and NVIDIA compute VRAM attribution. Preserves the host dashboard, SVG vendor logos, EN/PT-BR, responsive equal-height cards, gradients and readable installer. Upgrading to this version requires a guarded restart of the PVE management services because the authenticated API changes.

## Features

### CPU — real-time core and thread monitoring

- Individual utilization of all logical CPUs, updated every second.
- Threads grouped by physical core and socket.
- Sequential display numbering (`Core 00`, `Core 01`, etc.), with the original hardware identifier preserved in the tooltip.
- Per-logical-CPU clock frequency and the highest temperature reported by available sensors.
- Utilization bars with smooth transitions and independent dynamic colors for each thread.

| Color | Thread utilization |
| --- | --- |
| 🟢 Green | Below 30% |
| 🟡 Yellow | 30% to 55%, inclusive |
| 🟠 Orange | Above 55% up to and including 90% |
| 🔴 Red | Above 90% |

### RAM

- Total, used, free, and available memory.
- Linux cache, buffers, and swap.
- Segmented bar showing memory distribution.
- ZFS ARC cache displayed separately, without double counting.

Linux cache is calculated as `Cached + SReclaimable - Shmem`. Available memory is a kernel estimate, not an additional segment of the bar.

### GPU — NVIDIA, AMD, and Intel

- GPU utilization, VRAM, temperature, fan speed, and power consumption, when available.
- Automatic PCI detection of integrated and discrete GPUs, including mixed vendors.
- Embedded SVG vendor logos; no external icon requests.
- Passthrough devices using `vfio-pci` or `pci-stub` are detected, but host telemetry may be unavailable.
- Missing metrics display “Not supported” (or “Não suportado” in Portuguese), rather than a false zero. The GPU card is hidden if no supported vendor is detected.
- Local VRAM history of up to 60 samples, without disk storage.
- GPU sampling approximately every two seconds plus collection time; optional Intel tooling can increase the interval.
- Multicolor gradients for GPU usage, VRAM, temperature, and power; the fan bar remains blue. The VRAM chart preserves historical utilization colors.

| Color | GPU / VRAM / power scale |
| --- | --- |
| Green | Below 30% |
| Yellow | 30% to less than 55% |
| Orange | 55% to less than 90% |
| Red | 90% or more |

The temperature visualization uses a 0–85 °C reference scale, not an official thermal safety limit. Power is relative to the limit reported by the driver.

| Metric | NVIDIA | AMD | Intel |
| --- | --- | --- | --- |
| PCI detection | Yes | Yes | Yes |
| Utilization | `nvidia-smi` | `gpu_busy_percent` | `i915`: optional `intel_gpu_top` (busiest engine); `xe`: not implemented |
| VRAM / history | Driver-dependent | `mem_info_vram_*` | Not implemented in this version |
| Temperature, power, fan | Driver-dependent | `hwmon`, where available | `hwmon`, where available |

The plugin does not install GPU drivers or infer VRAM from shared system memory. AMD and Intel collection has been tested with simulated data, not physical GPUs.

### LXC — per-container monitoring (new in v0.2.0)

Open the Summary page of any non-template LXC. The same three cards appear without installing an agent inside the container. QEMU VMs are not supported by this release.

| Card | Container-scoped metrics |
| --- | --- |
| CPU | Effective cpuset (actual logical CPU IDs), physical topology of that set, effective CPU quota/capacity aggregate CPU utilization from `cpu.stat` deltas, and per-logical-CPU utilization via cgroup-scoped perf counters when supported |
| Memory | `memory.current`, effective `memory.max`, file/reclaimable-slab cache excluding shmem, usage excluding cache, headroom to limit, swap usage/limit, anonymous/shared/kernel memory |
| GPU | Explicit device mappings; NVIDIA compute VRAM attributed using process cgroups, per-device VRAM capacity, multicolor history, physical temperature/fan/power clearly marked as shared |

CPU IDs show scheduling eligibility, not dedicated cores. Per-logical-CPU utilization uses cgroup-scoped software CPU-clock counters when available (100% = one logical CPU busy with the container during the sampling interval). Missing counters are marked Not supported; the aggregate cgroup v2 CPU usage continues working. Kernel support (`CONFIG_PERF_EVENTS`, `CONFIG_CGROUP_PERF`) and perf permissions are required. Counter coverage is capped at 4096 descriptors or the process limit minus 128, whichever is lower. No kernel parameters are changed. CPU percentage is normalized to the smaller of allowed logical CPU count and effective quota; short-window bursts may exceed 100%. Host CPU utilization is never substituted. Memory headroom is a limit calculation, not host free memory; cache and kernel accounting details can overlap.

If per-thread utilization remains unavailable, inspect `journalctl -u pve-hardware-monitor -n 50 --no-pager` for perf permission or kernel errors. Do not weaken host security settings just to enable these counters. The first sample after a counter opens is intentionally unavailable.

The collector recognizes standard `/sys/fs/cgroup/lxc/<id>` and `/sys/fs/cgroup/lxc.payload.<id>` (also `lxc.payload/<id>`) hierarchies. Missing/inactive cgroups display unavailable metrics. GPU detection recognizes explicit `devN` or `lxc.mount.entry` mappings of `/dev/nvidiaN`, `/dev/dri/cardN`, `/dev/dri/renderDN` or `/dev/dri`; a device allow rule alone is not treated as a mapping. Custom device names/hooks and live configuration changes not represented by these mappings may not be detected. Configured access does not guarantee working drivers or permissions inside the guest.

NVIDIA VRAM is the observed sum of compute allocations reported by `nvidia-smi` for processes whose host cgroup belongs to the LXC; graphics allocations, MPS/other accounting limitations and driver-reserved memory are not covered. Physical GPU memory capacity is not a dedicated container limit. Per-container GPU engine usage and AMD/Intel per-container VRAM attribution are not implemented; they show **Not supported / Não suportado**. Temperature, fan and power describe the shared physical device, not the container's exclusive usage. The GPU card remains present when no GPU is mapped.

### Languages

The interface follows the Proxmox language preference (`PVELangCookie` or `Proxmox.defaultLang`). Brazilian Portuguese and English are supported; other languages fall back to English. No Proxmox translation files are modified.

### Proxmox integration

- Responsive, collapsible panel with automatic height recalculation and equal-height cards within each row.
- Visual compatibility with light and dark themes.
- Preserves the original Summary charts and components.
- Authenticated host API requiring `Sys.Audit`; LXC API requiring `VM.Audit` for the requested VMID.
- Lightweight Python 3 collector managed by systemd.
- No additional ports, external telemetry, Docker, or compilation required.

## Requirements

- Proxmox VE 9.x (developed for the PVE 9.3.1 structure; other versions must pass the compatibility check).
- `root` access directly on the Proxmox host, not inside an LXC container or VM.
- Python 3, Perl, systemd, and standard Debian utilities.
- Optional GPU drivers and tools: NVIDIA `nvidia-smi`, AMD `amdgpu`, Intel `i915` / `xe` (optional `intel-gpu-tools` for i915 utilization), and `pciutils` for detailed PCI names.
- Git for the recommended checkout method, or curl for standalone source retrieval.
- SSH or console access for recovery, if needed.

> [!WARNING]
> This is an unofficial extension that modifies internal Proxmox files. Perform the installation during a maintenance window, with no restores, backups, or migrations in progress. The installer may restart management services and temporarily interrupt the web interface and console sessions. It does not request a host reboot or shut down VMs or LXC containers.

## Installation

### Recommended — review the source before running

Clone the repository on the Proxmox host (requires Git):

```bash
git clone https://github.com/BlackMix/pve-cpu--gpu-memory-modern-monitor.git
cd pve-cpu--gpu-memory-modern-monitor
```

Review [`install.sh`](install.sh), [`install.py`](install.py), and the [`src/`](src/) directory before executing anything as root. For reproducible deployments, check out a reviewed release tag or full commit SHA first.

```bash
bash install.sh check
bash install.sh install
```

The installer uses the local source tree and does not need network access in this mode. It does not contain an embedded archive or Base64 payload.

### Standalone launcher

The [readable install.sh](https://github.com/BlackMix/pve-cpu--gpu-memory-modern-monitor/blob/main/install.sh) can also be downloaded separately. If the source tree is not present beside the script, it retrieves a single source archive from the project's GitHub repository. Set `PHM_REF` to a reviewed tag or full commit SHA; the default is `main`. A downloaded launcher does not, by itself, verify the trustworthiness of the downloaded code. Prefer the local checkout method to review all files before running them as root.

### After installation

Select the desired node or LXC in the Proxmox web interface and open **Summary**. Perform a hard refresh to bypass the browser cache: `Ctrl + Shift + R` on Windows/Linux or `Command + Shift + R` on macOS.

## Updating

From the existing checkout, fetch and review the changes before installing (if using a pinned commit, explicitly select the new reviewed revision instead):

```bash
git pull --ff-only
bash install.sh check
bash install.sh install
```

The installer recognizes the original JavaScript blocks from versions 0.1.0 through 0.2.1 and the current version, and previous collectors/API patches when byte-identical to known versions. Upgrading from 0.1.7 changes the Perl API, so the installer must restart `pvedaemon` and `pveproxy` after its preflight checks. Unknown changes are rejected. No separate hotfixes are required. If the Perl API is unchanged, `pvedaemon` and `pveproxy` are not restarted; the collector is restarted only if necessary.

## Management

Run these commands from the reviewed project checkout:

| Command | Description |
| --- | --- |
| `bash install.sh --version` | Display the installer version |
| `bash install.sh check` | Check installation compatibility and safety |
| `bash install.sh status` | Check plugin status |
| `bash install.sh repair` | Reapply patches after a compatible PVE update |
| `bash install.sh activate` | Reload the API after checking the services |
| `bash install.sh uninstall` | Remove the plugin and recognized code blocks |

### Repair after a Proxmox update

Proxmox updates may overwrite modified files. Patches are not reapplied automatically. From a reviewed compatible checkout, run:

```bash
bash install.sh check
bash install.sh repair
```

### Uninstallation

```bash
bash install.sh uninstall
```

Or, if you are already using the local source code:

```bash
bash uninstall.sh
```

## Safety and recovery

Before restarting Proxmox management services, when necessary, the installer checks for running PVE tasks, processes blocked in the `D` state, systemd jobs, and service status. This check is conservative and does not eliminate the possibility of a task starting immediately afterward.

Backups are stored in `/var/backups/pve-hardware-monitor/`. If a failure occurs, the installer attempts to restore the modified files and collector state. If a restart fails, it does not repeatedly attempt to restart the services. Investigate the cause before running `activate`.

Do not restore internal files from an older Proxmox version over a newer version.

## Troubleshooting

**Collector service and logs:**

```bash
systemctl status pve-hardware-monitor --no-pager
journalctl -u pve-hardware-monitor -n 50 --no-pager
```

**Retrieve metrics through the local API:**

```bash
pvesh get /nodes/$(hostname -s)/hardware-monitor --output-format json-pretty
```

The authenticated `GET /api2/json/nodes/{node}/hardware-monitor` endpoint reads the metrics snapshot from `/run/pve-hardware-monitor/metrics.json`. The file is written atomically, contains no credentials, and snapshots older than 15 seconds are rejected.

**Retrieve LXC metrics (example CT 201):**

```bash
pvesh get /nodes/$(hostname -s)/hardware-monitor-lxc --vmid 201 --output-format json-pretty
```

`GET /api2/json/nodes/{node}/hardware-monitor-lxc?vmid=201` checks `VM.Audit` for `/vms/201`. Private snapshots are written under `/run/pve-hardware-monitor/lxc/` (root-only). The endpoint checks freshness, local LXC configuration, VMID and configuration fingerprint before returning data. No raw process IDs, process names or configuration contents are exposed. Shared GPU sensor values reflect device-wide activity.

**HTTP 501 error (Method not implemented):** If `pvesh` works but the HTTPS API returns 501, the services may still be using an older version of the Perl module. Check the services, storage, and pending tasks first:

```bash
systemctl status pvedaemon pveproxy --no-pager
systemctl list-jobs
```

Only run `bash install.sh activate` when the host is healthy and no tasks are in progress. UI-only updates do not require restarting PVE services.

## Architecture

```mermaid
flowchart TD
    UI[Proxmox Summary / ExtJS] --> API[Authenticated Proxmox API]
    API --> JSON[JSON snapshot in /run]
    COL[Python 3 collector / systemd] --> JSON
    COL --> CPU[CPU / proc and sysfs]
    COL --> RAM[Memory / proc/meminfo]
    COL --> GPU[GPU / PCI / sysfs / nvidia-smi]
    COL --> CT[LXC cgroup v2 and mapped devices]
    COL --> PRIVATE[Private LXC snapshots]
    API --> PRIVATE
```

## Project structure

```text
.
├── assets/
│   └── image.png
├── src/
│   ├── dashboard.js
│   ├── collector.py
│   ├── endpoint.pm
│   ├── pve-hardware-monitor.service
│   └── legacy/
├── scripts/
│   └── build-installer.py
├── tests/
├── install.py
├── install.sh
├── uninstall.sh
└── README.md
```

## Development

The installer uses the source files directly. No installer generation is necessary after changing the collector or UI. Run the following checks before publishing:

```bash
python3 -m unittest discover -s tests -v
node --check src/dashboard.js
bash -n install.sh
```

Optional visual test (requires Playwright and Chromium at `/usr/bin/chromium`):

```bash
python3 tests/smoke_ui.py
python3 tests/smoke_lxc.py
```

## Compatibility and limitations

This project is experimental and is not an official part of Proxmox VE. Previous fixes have been used on a PVE 9.3.1 host; v0.2.0 has not yet been validated on a live Proxmox host. LXC accounting and GPU mapping tests use synthetic cgroup and GPU data; authorization is checked in the patch source, not against a live PVE ACL engine. Local tests cover Linux metric collection, idempotency, recognition of previous patches, rollback, color thresholds, simulated preflight checks, and Chromium rendering with simulated ExtJS. Compatibility with future versions is not guaranteed.

Technical reference: [proxmox/pve-manager](https://github.com/proxmox/pve-manager) (`Summary.js` and `Nodes.pm`). The project does not depend on PVE-mods. SVG vendor logos are derived from [Simple Icons](https://github.com/simple-icons/simple-icons). Trademarks belong to their respective owners; no vendor affiliation or endorsement is implied.

## Contributing

Suggestions, fixes, and improvements are welcome. When reporting an issue, include the Proxmox version (`pveversion -v`), the plugin version, and relevant logs, with sensitive information removed.

- [Report an issue or suggest an improvement](https://github.com/BlackMix/pve-cpu--gpu-memory-modern-monitor/issues)
- [Submit a pull request](https://github.com/BlackMix/pve-cpu--gpu-memory-modern-monitor/pulls)

---

Developed by [BlackMix / Mix Dev](https://github.com/BlackMix).

If you find this project useful, consider giving the [repository](https://github.com/BlackMix/pve-cpu--gpu-memory-modern-monitor) a ⭐.
