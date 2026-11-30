#!/usr/bin/env python3
"""Local read-only hardware sampling. No listening socket or external dependencies."""
import json
import ctypes
import errno
import platform
import resource
import struct
from functools import lru_cache
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

OUT = Path('/run/pve-hardware-monitor/metrics.json')
CPU = Path('/sys/devices/system/cpu')
LOG = logging.getLogger('pve-hardware-monitor')


def read(path, default=''):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def number(value):
    try:
        n = float(value)
        return n if n == n and abs(n) != float('inf') else None
    except (ValueError, TypeError):
        return None


def stat(text):
    result = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields or not re.fullmatch(r'cpu\d*', fields[0]):
            continue
        try:
            v = list(map(int, fields[1:9])) # guest time is already in user/nice
            if len(v) < 4:
                continue
            result[fields[0]] = (sum(v), sum(v[3:5]))
        except ValueError:
            continue
    return result


def percent(old, new):
    if old is None or new is None:
        return None
    total, idle = new[0]-old[0], new[1]-old[1]
    if total <= 0 or idle < 0:
        return None
    return round(100 * max(0, min(1, (total-idle)/total)), 1)


def memory(text):
    m = {}
    for line in text.splitlines():
        match = re.match(r'^(\w+):\s+(\d+)\s+kB$', line)
        if match:
            m[match[1]] = int(match[2])*1024
    total = m.get('MemTotal', 0)
    free = min(total, m.get('MemFree', 0))
    # Cached includes shmem, which is not normally reclaimable file cache.
    cache = min(total-free, max(0, m.get('Cached', 0) + m.get('SReclaimable', 0) - m.get('Shmem', 0)))
    buffers = min(total-free-cache, m.get('Buffers', 0))
    return dict(total=total, free=free, cache=cache, buffers=buffers,
                used=total-free-cache-buffers, available=m.get('MemAvailable'),
                swap_total=m.get('SwapTotal', 0), swap_used=max(0, m.get('SwapTotal', 0)-m.get('SwapFree', 0)),
                shmem=m.get('Shmem', 0))


def topology():
    result = {}
    for p in CPU.glob('cpu[0-9]*'):
        if not re.fullmatch(r'cpu\d+', p.name):
            continue
        i = int(p.name[3:])
        package = read(p/'topology/physical_package_id')
        core = read(p/'topology/core_id')
        result[i] = (package if package not in ('', '-1') else '?', core if core not in ('', '-1') else str(i))
    return result


def cpuinfo():
    model = ''
    freq = {}
    for block in read('/proc/cpuinfo').split('\n\n'):
        d = dict((k.strip(), v.strip()) for k, v in (x.split(':',1) for x in block.splitlines() if ':' in x))
        model = model or d.get('model name', d.get('Hardware', ''))
        if d.get('processor','').isdigit():
            freq[int(d['processor'])] = number(d.get('cpu MHz'))
    return model or 'CPU', freq


def temperatures():
    out = []
    for p in Path('/sys/class/hwmon').glob('hwmon*'):
        driver = read(p/'name')
        if driver not in ('coretemp','k10temp','zenpower','cpu_thermal','x86_pkg_temp','acpitz'):
            continue
        for f in p.glob('temp*_input'):
            val = number(read(f))
            if val is not None and -20000 <= val <= 150000:
                label = read(f.with_name(f.name.replace('_input','_label')), f.stem)
                out.append(dict(label=f'{driver}: {label}', c=round(val/1000, 1)))
    return out


def arc_size():
    for line in read('/proc/spl/kstat/zfs/arcstats').splitlines():
        f = line.split()
        if len(f) == 3 and f[0] == 'size' and f[2].isdigit():
            return int(f[2])
    return None

GPU_FIELDS = ('index','name','pci.bus_id','driver_version','utilization.gpu','memory.used','memory.total','temperature.gpu','fan.speed','power.draw','power.limit')
PCI = Path('/sys/bus/pci/devices')
VENDORS = {'0x10de':'NVIDIA', '0x1002':'AMD', '0x8086':'Intel'}
METRICS = ('usage','vram_used','vram_total','temp','fan','power','power_limit')
BIN_PATH = '/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin'


def canonical_bus(bus):
    match = re.fullmatch(r'([0-9a-fA-F]{4,8}):([0-9a-fA-F]{2}):([0-9a-fA-F]{2})\.([0-7])', str(bus))
    if match:
        return f'{int(match[1],16):04x}:{match[2].lower()}:{match[3].lower()}.{match[4]}'
    return str(bus).lower()


@lru_cache(maxsize=128)
def pci_name(bus, vendor, device):
    exe = shutil.which('lspci', path=BIN_PATH)
    if exe:
        try:
            out = subprocess.run([exe,'-D','-s',bus], capture_output=True,text=True,timeout=1,check=True).stdout.strip()
            if ': ' in out:
                return out.split(': ',1)[1]
        except (OSError, subprocess.SubprocessError):
            pass
    return f'{vendor} GPU ({device or bus})'


def discover_gpus():
    devices = {}
    for p in sorted(PCI.glob('*')):
        vendor = VENDORS.get(read(p/'vendor').lower())
        # PCI display controller (VGA, 3D, other display). Exclude audio functions.
        if not vendor or not read(p/'class').lower().startswith('0x03'):
            continue
        bus = canonical_bus(p.name)
        driver = (p/'driver').resolve().name if (p/'driver').is_symlink() else None
        cards = sorted(c for c in (p/'drm').glob('card*') if re.fullmatch(r'card\d+',c.name))
        devices[bus] = (p, cards, dict(bus=bus, vendor=vendor, name=pci_name(bus,vendor,read(p/'device')),driver=driver,
                                     passthrough=driver in ('vfio-pci','pci-stub'), **dict.fromkeys(METRICS)))
        if vendor == 'NVIDIA' and driver == 'nvidia':
            devices[bus][2]['minor'] = nvidia_minor(bus)
    return devices


NVIDIA_PROC = Path('/proc/driver/nvidia/gpus')
_nvidia_last_warning = None


def nvidia_minor(bus):
    # The NVML enumeration index is not the device minor. Match by PCI bus.
    if not re.fullmatch(r'[0-9a-f]{4,8}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]', bus):
        return None
    text = read(NVIDIA_PROC / bus / 'information')
    match = re.search(r'^Device Minor:\s*([0-9]+)\s*$', text, re.MULTILINE)
    return match.group(1) if match else None


def nvidia_warning(message):
    # Avoid writing the same failure to the journal every two seconds.
    global _nvidia_last_warning
    now = time.monotonic()
    if _nvidia_last_warning is None or now - _nvidia_last_warning >= 60:
        LOG.warning('NVIDIA metrics: %s', message)
        _nvidia_last_warning = now


def query_nvidia():
    exe = shutil.which('nvidia-smi', path=BIN_PATH)
    if not exe:
        return []
    import csv
    try:
        p = subprocess.run([exe, '--query-gpu='+','.join(GPU_FIELDS), '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=3, check=True, env={**os.environ,'LC_ALL':'C'})
        result = []
        for row in csv.reader(p.stdout.splitlines(), skipinitialspace=True):
            if len(row) != len(GPU_FIELDS):
                nvidia_warning('Unexpected CSV field count; inspect nvidia-smi output.')
                continue
            idx, name, bus, driver, usage, used, total, temp, fan, power, limit = (field.strip() for field in row)
            bus = canonical_bus(bus)
            result.append(dict(index=idx, minor=nvidia_minor(bus), name=name, bus=bus, vendor='NVIDIA', driver=driver, usage=number(usage),
                vram_used=number(used), vram_total=number(total), temp=number(temp), fan=number(fan),
                power=number(power), power_limit=number(limit),passthrough=False))
        return result
    except subprocess.CalledProcessError as error:
        nvidia_warning(f'nvidia-smi exited {error.returncode}: {(error.stderr or error.stdout or "no error output").strip()[:500]}')
    except (OSError, subprocess.SubprocessError) as error:
        nvidia_warning(str(error))
    return []


def scaled(path, divisor=1):
    val = number(read(path))
    return val/divisor if val is not None and val >= 0 else None


def first_value(paths, divisor=1):
    for path in paths:
        val = scaled(path, divisor)
        if val is not None:
            return val
    return None


def hwmon_metrics(p, g):
    # Use only sensors underneath this PCI device, never CPU/package sensors.
    for hw in sorted((p/'hwmon').glob('hwmon*')):
        for key, names, div in [('temp',('temp1_input',),1000),('power',('power1_average','power1_input'),1000000),('power_limit',('power1_cap',),1000000)]:
            if g[key] is None:
                g[key] = first_value([hw/n for n in names],div)
        # PWM is a requested duty cycle, not measured fan speed. Use RPM ratio only when maximum is exposed.
        rpm, maximum = scaled(hw/'fan1_input'), scaled(hw/'fan1_max')
        if g['fan'] is None and rpm is not None and maximum is not None and maximum>0:
            g['fan'] = min(100,100*rpm/maximum)


def intel_engine_usage(text):
    # intel_gpu_top streams an array; a timeout may leave the last object incomplete.
    # Accept complete samples only, and use busiest engine (not summed engine percentages).
    decoder = json.JSONDecoder()
    latest = None
    pos = 0
    while pos < len(text):
        while pos < len(text) and text[pos] in ' \r\n\t[,]':
            pos += 1
        if pos >= len(text):
            break
        try:
            sample, pos = decoder.raw_decode(text,pos)
        except ValueError:
            break
        engines = sample.get('engines') if isinstance(sample,dict) else None
        if not isinstance(engines,dict):
            continue
        values = [number(e.get('busy')) for e in engines.values() if isinstance(e,dict)]
        values = [v for v in values if v is not None and 0<=v<=100]
        if values:
            latest = max(values)
    return latest


def intel_usage(card):
    exe = shutil.which('intel_gpu_top',path=BIN_PATH)
    if not exe:
        return None
    # Bound the command, even on versions with no sample-count option.
    try:
        p = subprocess.run([exe,'-J','-s','500','-o','-','-d',f'drm:/dev/dri/{card.name}'],capture_output=True,text=True,timeout=2.5,env={**os.environ,'LC_ALL':'C'})
        text = p.stdout
    except subprocess.TimeoutExpired as e:
        text = e.stdout or ''
    except OSError:
        return None
    if isinstance(text,bytes):
        text = text.decode(errors='replace')
    return intel_engine_usage(text)


def query_gpus():
    devices = discover_gpus()
    nvidia = {g['bus']:g for g in query_nvidia()}
    result = []
    for bus,(p,cards,g) in devices.items():
        if bus in nvidia:
            g = nvidia.pop(bus)
        elif not g['passthrough']:
            if g['vendor']=='AMD' and g['driver']=='amdgpu':
                g['usage'] = scaled(p/'gpu_busy_percent')
                g['vram_used'] = scaled(p/'mem_info_vram_used',1048576)
                g['vram_total'] = scaled(p/'mem_info_vram_total',1048576)
            elif g['vendor']=='Intel' and g['driver'] in ('i915','xe'):
                # Do not substitute shared system RAM or per-process allocations for VRAM.
                # Optional i915 engine sampling; xe has no portable equivalent here.
                if g['driver']=='i915' and cards:
                    g['usage'] = intel_usage(cards[0])
            if g['driver'] in ('amdgpu','i915','xe','nouveau','nvidia'):
                hwmon_metrics(p,g)
        result.append(g)
    result.extend(nvidia.values())
    return sorted(result,key=lambda g:g['bus']), None


# LXC metrics: read host cgroup v2 counters, never execute code inside a guest.
CGROUP = Path('/sys/fs/cgroup')
CT_CONFIG = Path('/etc/pve/local/lxc')
PROC = Path('/proc')


def kv_counters(text):
    result = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) == 2 and f[1].isdigit():
            result[f[0]] = int(f[1])
    return result


def int_file(path):
    value = read(path)
    return int(value) if value.isdigit() else None


def cpu_list(text):
    result = set()
    for part in text.split(','):
        if re.fullmatch(r'\d+(?:-\d+)?', part):
            lo, _, hi = part.partition('-')
            a, b = int(lo), int(hi or lo)
            if 0 <= a <= b <= 65535:
                result.update(range(a, b+1))
    return result


def ct_cgroup(vmid):
    # PVE's default lxc/<id> and upstream LXC's lxc.payload.<id>.
    # Refuse unrelated cgroups and inactive payloads.
    for p in (CGROUP/'lxc'/str(vmid), CGROUP/f'lxc.payload.{vmid}', CGROUP/'lxc.payload'/str(vmid)):
        if (p/'cpu.stat').is_file() and kv_counters(read(p/'cgroup.events')).get('populated') == 1:
            return p
    return None


def limits_path(cg):
    while cg != CGROUP and CGROUP in cg.parents:
        yield cg
        cg = cg.parent


def effective_limit(cg, filename):
    values = [v for p in limits_path(cg) if (v := int_file(p/filename)) is not None]
    return min(values) if values else None


def cpu_capacity(cg, allowed):
    quotas = []
    for p in limits_path(cg):
        fields = read(p/'cpu.max').split()
        if len(fields) == 2 and all(v.isdigit() for v in fields) and int(fields[1]) > 0:
            quotas.append(int(fields[0])/int(fields[1]))
    return min([len(allowed), *quotas]) if allowed else None


def ct_memory(cg):
    current = int_file(cg/'memory.current')
    total = effective_limit(cg, 'memory.max')
    stats = kv_counters(read(cg/'memory.stat'))
    cache = min(current, max(0,stats['file']-stats.get('shmem',0))+stats.get('slab_reclaimable',0)) if current is not None and 'file' in stats else None
    return dict(total=total, current=current, used=current-cache if cache is not None else None,
                cache=cache, buffers=None, free=max(0,total-current) if total is not None and current is not None else None,
                available=None, swap_total=effective_limit(cg,'memory.swap.max'), swap_used=int_file(cg/'memory.swap.current'),
                anon=stats.get('anon'), shmem=stats.get('shmem'), kernel=stats.get('kernel'))


def configured_gpu_paths(config):
    """Only explicit active device mappings; a cgroup allow rule alone is not evidence."""
    paths = set()
    for line in config.splitlines():
        if line.startswith('['):
            break # snapshots / pending config are not live mappings
        m = re.match(r'^dev\d+:\s*(?:path=)?([^,\s]+)',line)
        if not m:
            m = re.match(r'^lxc\.mount\.entry:\s*(\S+)',line)
        if m:
            path = m.group(1)
            if re.fullmatch(r'/dev/(?:nvidia\d+|dri(?:/(?:card\d+|renderD\d+))?)',path):
                paths.add(path)
    return paths


def mapped_gpus(config, gpus):
    paths = configured_gpu_paths(config)
    for g in gpus:
        if g.get('passthrough'):
            continue # VFIO device is not a shared LXC device
        minor = str(g.get('minor',''))
        nvidia_match = g.get('vendor')=='NVIDIA' and minor.isdigit() and f'/dev/nvidia{minor}' in paths
        bus = g.get('bus','')
        if not re.fullmatch(r'[0-9a-f]{4,8}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]',bus):
            continue
        drm = {f'/dev/dri/{p.name}' for p in (PCI/bus/'drm').glob('*') if re.fullmatch(r'card\d+|renderD\d+',p.name)}
        if nvidia_match or paths.intersection(drm) or ('/dev/dri' in paths and drm):
            yield g


def process_cgroup(pid):
    if not str(pid).isdigit():
        return None
    for line in read(PROC/str(pid)/'cgroup').splitlines():
        if line.startswith('0::/'):
            return line[3:]
    return None


def nvidia_compute_sample(gpus):
    """Observed compute allocations only, not graphics, reserved memory or SM utilization."""
    import csv
    if not any(g.get('vendor')=='NVIDIA' and not g.get('passthrough') for g in gpus):
        return None
    exe = shutil.which('nvidia-smi',path=BIN_PATH)
    if not exe:
        return None
    def query(arg):
        result = subprocess.run([exe,arg,'--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=3,check=True,env={**os.environ,'LC_ALL':'C'})
        return list(csv.reader(result.stdout.splitlines(),skipinitialspace=True))
    try:
        buses = {row[0].strip():canonical_bus(row[1].strip()) for row in query('--query-gpu=uuid,pci.bus_id') if len(row)==2}
        rows = query('--query-compute-apps=gpu_uuid,pid,used_gpu_memory')
        entries = []
        incomplete = set()
        for row in rows:
            if not row or not any(row):
                continue
            if len(row)!=3 or row[0].strip() not in buses:
                return None # unsupported output, not an idle GPU
            bus = buses[row[0].strip()]
            cg = process_cgroup(row[1].strip())
            mem = number(row[2].strip())
            if cg is None or mem is None or mem < 0:
                incomplete.add(bus)
                continue
            owner = re.match(r'^/(?:lxc/|lxc\.payload[./])([0-9]+)(?:/|$)',cg)
            if owner:
                root = ct_cgroup(owner.group(1))
                if root is not None:
                    prefix = '/' + str(root.relative_to(CGROUP))
                    if cg==prefix or cg.startswith(prefix+'/'):
                        try:
                            entries.append((bus,cg,mem,root.stat().st_ino))
                        except OSError:
                            incomplete.add(bus)
        return dict(buses=set(buses.values()), entries=entries, incomplete=incomplete)
    except (OSError,subprocess.SubprocessError,ValueError):
        return None


def container_gpu(g, cg, compute):
    # Only the physical capacity and explicitly labelled physical sensors are reused.
    # Never copy the host GPU utilization/VRAM usage to a CT.
    result = {k:g.get(k) for k in ('bus','vendor','name','driver','vram_total','temp','fan','power','power_limit')}
    result.update(usage=None,device_usage=g.get('usage') if cg is not None else None,vram_used=None,shared=True,compute_only=g.get('vendor')=='NVIDIA')
    if cg is None:
        for key in ('temp','fan','power','power_limit'):
            result[key] = None
    if compute and g.get('vendor')=='NVIDIA' and cg is not None and g['bus'] in compute['buses'] and g['bus'] not in compute['incomplete']:
        prefix = '/' + str(cg.relative_to(CGROUP))
        generation = cg.stat().st_ino
        result['vram_used'] = sum(mem for bus,path,mem,inode in compute['entries'] if bus==g['bus'] and inode==generation and (path==prefix or path.startswith(prefix+'/')))
    return result


# Counting-only software CPU clock, scoped to a cgroup and a logical CPU.
# No sampling interrupts, BPF, sysctl changes or third-party tools.
def open_cpu_clock(cgroup_fd, cpu):
    nr = {'x86_64': 298, 'aarch64': 241, 'riscv64': 241}.get(platform.machine())
    if nr is None or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise OSError(errno.ENOSYS, 'Unsupported perf syscall ABI')
    # PERF_ATTR_SIZE_VER0 (64 bytes); native endian, zero remaining fields.
    attr = ctypes.create_string_buffer(struct.pack('=II7Q', 1, 64, 0, 0, 0, 0, 0, 0, 0))
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    fd = libc.syscall(ctypes.c_long(nr), ctypes.byref(attr), ctypes.c_int(cgroup_fd),
                      ctypes.c_int(cpu), ctypes.c_int(-1), ctypes.c_ulong(4 | 8))
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return fd


class ContainerCPUClock:
    """One persistent software counter per permitted CPU; owned by CT worker."""
    def __init__(self):
        self.entries = {}
        self.retry = {}
        self.last_log = None
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        self.budget = min(4096, max(0, soft - 128)) if soft != resource.RLIM_INFINITY else 4096

    def drop(self, key):
        entry = self.entries.pop(key, None)
        if entry is not None:
            os.close(entry[0])
        self.retry.pop(key, None)

    def retain(self, active):
        for key in set(self.entries) | set(self.retry):
            if key not in active:
                self.drop(key)

    def sample(self, vmid, cg, allowed):
        now = time.monotonic()
        identity = cg.stat()
        keys = {cpu: (vmid, identity.st_dev, identity.st_ino, cpu) for cpu in allowed}
        wanted = set(keys.values())
        for key in set(self.entries) | set(self.retry):
            if key[0] == vmid and key not in wanted:
                self.drop(key)
        values = dict.fromkeys(allowed)
        warming = False
        for cpu, key in sorted(keys.items()):
            if self.retry.get(key, 0) > now:
                continue
            try:
                if key not in self.entries:
                    if len(self.entries) >= self.budget:
                        raise OSError(errno.EMFILE, 'Perf descriptor budget reached')
                    directory = os.open(cg, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                    try:
                        actual = os.fstat(directory)
                        if (actual.st_dev, actual.st_ino) != key[1:3]:
                            raise OSError(errno.ESTALE, 'Cgroup replaced')
                        fd = open_cpu_clock(directory, cpu)
                    finally:
                        os.close(directory)
                    self.entries[key] = (fd, None, None)
                    self.retry.pop(key, None)
                fd, old, old_at = self.entries[key]
                raw = os.read(fd, 8)
                at = time.monotonic_ns()
                if len(raw) != 8:
                    raise OSError(errno.EIO, 'Incomplete perf counter read')
                count, = struct.unpack('=Q', raw)
                self.entries[key] = (fd, count, at)
                if old is None or at <= old_at or count < old:
                    warming = True
                    continue
                # Divide by elapsed wall time, not cgroup-enabled time.
                # 100% means one logical CPU was busy with this CT for the interval.
                values[cpu] = round(min(100, 100 * (count-old)/(at-old_at)), 1)
            except OSError as exc:
                self.drop(key)
                self.retry[key] = now + 30
                if self.last_log is None or now-self.last_log >= 60:
                    LOG.warning('LXC per-CPU perf unavailable for CT %s CPU %s: %s', vmid, cpu, exc)
                    self.last_log = now
        count = sum(v is not None for v in values.values())
        status = 'ready' if count and count == len(values) else 'partial' if count else 'warming' if warming else 'unsupported'
        return values, status, wanted


def ct_sample(vmid, config_bytes, host_cpu, gpu_state, previous, now, clocks=None, active_clocks=None):
    import hashlib
    config = config_bytes.decode('utf-8',errors='replace')
    cg = ct_cgroup(vmid)
    status = 'running' if cg is not None else 'unavailable'
    threads, usage, capacity, mem = [], None, None, dict.fromkeys(('total','current','used','cache','buffers','free','available','swap_total','swap_used','anon','shmem','kernel'))
    clock_status = 'unsupported'
    if cg is not None:
        # PVE 9 sets the payload affinity on /ns while the parent can retain
        # every host CPU. Use the namespace cpuset, not the parent's.
        payload = cg/'ns' if (cg/'ns'/'cpuset.cpus.effective').is_file() else cg
        allowed = cpu_list(read(payload/'cpuset.cpus.effective'))
        capacity = cpu_capacity(payload,allowed)
        usage_usec = kv_counters(read(cg/'cpu.stat')).get('usage_usec')
        identity = (cg.stat().st_ino,hashlib.sha256(config_bytes).hexdigest())
        old = previous.get(vmid)
        if old and old[0]==identity and usage_usec is not None and old[1] is not None and capacity and capacity==old[3] and now>old[2] and usage_usec>=old[1]:
            usage = round(100*(usage_usec-old[1])/((now-old[2])*1e6*capacity),1)
        previous[vmid] = (identity,usage_usec,now,capacity)
        # IDs / topology are host IDs, not exclusive core ownership or per-thread load.
        topo = {t['id']:t for t in host_cpu.get('threads',[])}
        # Match the host's dense core numbering even when CT affinity has holes.
        first_cpu = {}
        for i,t in sorted(topo.items()):
            first_cpu.setdefault((t['socket'],t['core']), i)
        host_groups = sorted(first_cpu, key=lambda k: (int(k[0]) if str(k[0]).isdigit() else 0, first_cpu[k]))
        dense = {k:i for i,k in enumerate(host_groups)}
        values = {}
        if clocks is not None:
            values, clock_status, keys = clocks.sample(vmid, cg, allowed)
            if active_clocks is not None:
                active_clocks.update(keys)
        threads = []
        for i in sorted(allowed):
            thread = dict(topo.get(i,{'id':i,'socket':'?','core':str(i)}))
            thread.update(usage=values.get(i), mhz=None, core_index=dense.get((thread['socket'],thread['core'])))
            threads.append(thread)
        mem = ct_memory(cg)
    else:
        previous.pop(vmid,None)
    fresh_gpu = gpu_state.get('gpu_timestamp') is not None and time.time()-gpu_state['gpu_timestamp'] <= 15
    fresh_compute = gpu_state.get('compute_timestamp') is not None and time.time()-gpu_state['compute_timestamp'] <= 15
    gpus = [container_gpu(g,cg,gpu_state.get('compute') if fresh_gpu and fresh_compute and cg is not None else None) for g in mapped_gpus(config,gpu_state.get('gpus',[]) if fresh_gpu else [])]
    return dict(version=1,scope='lxc',vmid=int(vmid),status=status,timestamp=time.time(),config_sha256=hashlib.sha256(config_bytes).hexdigest(),
                cpu=dict(model=host_cpu.get('model','CPU'),cores=len({(t['socket'],t['core']) for t in threads}),threads=threads,usage=usage,capacity=capacity,temperatures=[],per_thread_status=clock_status),
                memory=mem,gpus=gpus,gpu_timestamp=gpu_state.get('compute_timestamp') or gpu_state.get('gpu_timestamp'),gpu_error=gpu_state.get('gpu_error') if fresh_gpu else 'sampling_unavailable')


def write_snapshot(path,data,mode=0o644):
    tmp = path.with_suffix('.tmp')
    with tmp.open('w') as f:
        json.dump(data,f,allow_nan=False,separators=(',',':'))
    os.chmod(tmp,mode)
    os.replace(tmp,path)


def ct_worker(state,lock):
    directory = OUT.parent/'lxc'
    directory.mkdir(mode=0o700,exist_ok=True)
    os.chmod(directory,0o700)
    previous = {}
    clocks = ContainerCPUClock()
    while True:
        start = time.monotonic()
        seen = set()
        active_clocks = set()
        try:
            with lock:
                gpu = dict(state)
                host_cpu = gpu.pop('host_cpu',{})
            for conf in CT_CONFIG.glob('*.conf'):
                if not conf.stem.isdigit():
                    continue
                vmid = conf.stem
                try:
                    data = ct_sample(vmid,conf.read_bytes(),host_cpu,gpu,previous,time.monotonic(),clocks,active_clocks)
                    write_snapshot(directory/f'{vmid}.json',data,0o600)
                    seen.add(vmid)
                except (OSError,ValueError):
                    previous.pop(vmid,None)
            for path in directory.glob('*.json'):
                if path.stem not in seen:
                    path.unlink(missing_ok=True)
            for vmid in set(previous)-seen:
                previous.pop(vmid,None)
        except Exception:
            LOG.exception('LXC sampling failed')
        finally:
            clocks.retain(active_clocks)
        time.sleep(max(.05,1-(time.monotonic()-start)))


def gpu_worker(state, lock):
    while True:
        try:
            gpus, error = query_gpus()
            # Host telemetry must survive an attribution failure independently.
            with lock:
                state.update(gpus=gpus, gpu_error=error, gpu_timestamp=time.time())
            try:
                compute = nvidia_compute_sample(gpus)
            except Exception:
                LOG.exception('NVIDIA container attribution failed')
                compute = None
            with lock:
                state['compute'] = compute
                state['compute_timestamp'] = time.time()
        except Exception:
            LOG.exception('GPU sampling failed')
            with lock:
                state.update(gpus=[],gpu_error='sampling_failed',gpu_timestamp=time.time(),compute=None,compute_timestamp=None)
        time.sleep(2)


def main():
    logging.basicConfig(level=logging.INFO)
    OUT.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    state = dict(gpus=[], gpu_error=None, gpu_timestamp=None)
    lock = threading.Lock()
    threading.Thread(target=gpu_worker, args=(state,lock), daemon=True).start()
    threading.Thread(target=ct_worker, args=(state,lock), daemon=True).start()
    old = stat(read('/proc/stat'))
    while True:
        start = time.monotonic()
        try:
            new = stat(read('/proc/stat'))
            topo = topology()
            model, freqs = cpuinfo()
            threads = []
            for name, counters in new.items():
                if name == 'cpu':
                    continue
                i = int(name[3:]); socket, core = topo.get(i, ('?', str(i)))
                khz = number(read(CPU/name/'cpufreq/scaling_cur_freq'))
                threads.append(dict(id=i, socket=socket, core=core, usage=percent(old.get(name), counters), mhz=round(khz/1000,1) if khz is not None else freqs.get(i)))
            threads.sort(key=lambda t:t['id'])
            aggregate = percent(old.get('cpu'), new.get('cpu'))
            old = new
            m = memory(read('/proc/meminfo'))
            m['zfs_arc'] = arc_size()
            with lock:
                gpu = {k:state[k] for k in ('gpus','gpu_error','gpu_timestamp')}
            data = dict(version=1, timestamp=time.time(), cpu=dict(model=model, usage=aggregate, threads=threads,
                       cores=len({(t['socket'],t['core']) for t in threads}), temperatures=temperatures()), memory=m, **gpu)
            with lock:
                state['host_cpu'] = data['cpu']
            write_snapshot(OUT,data)
        except Exception:
            LOG.exception('Sampling failed; previous snapshot retained')
        time.sleep(max(0.05,1-(time.monotonic()-start)))

if __name__ == '__main__':
    main()
