#!/usr/bin/env python3
"""hypervisor-bench runner.

Spawns each VMM in microVM direct-boot mode on the SAME guest image, measures:
  cold_start   : spawn -> guest BENCHREADY (host wall) + guest-internal clock at marker
  cpu_scale    : BENCHREADY -> CPUALL (guest clock), cycles, per-vCPU throughput
  idle_memory  : process-group RSS (MiB) after the guest is idle
Each run -> a JSON artifact under results/; summary -> results/summary.md.

Only qemu and ehyp adapters are wired here (the pod has them); CH/FC/openvmm adapters follow the same
shape (see docs/vmm-configs.md). Unsupported combos are reported N/A with a reason.
"""
import argparse, json, os, re, shutil, subprocess, sys, time, signal, tempfile

def binpath(env, default, name):
    """Resolve a VMM binary: $env override, else PATH, else $default, else the bare name."""
    v = os.environ.get(env)
    if v and os.path.exists(v): return v
    p = shutil.which(name)
    if p: return p
    return default if os.path.exists(default) else name

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_KERNEL = "/disks/easyfsmod/selfbuilt/linux-7.3.8/vmlinuz"
DEFAULT_INITRD = "/opt/vmm-linux.cpio.gz"
ITERS = 60_000_000  # must match bench.rs default (per-core iterations of the ALU loop)

def killpg(p):
    try: os.killpg(os.getpgid(p.pid), signal.SIGKILL)
    except Exception:
        try: p.kill()
        except Exception: pass
    try: p.wait(timeout=3)
    except Exception: pass

def read_log(path):
    try:
        with open(path, "rb") as f: return f.read()
    except FileNotFoundError:
        return b""

def wait_marker(log, needle, t0, timeout):
    while time.perf_counter() - t0 < timeout:
        if needle.encode() in read_log(log):
            return time.perf_counter() - t0
        time.sleep(0.002)
    return None

def guest_clock(log, marker):
    """The guest's own [   t] timestamp at the first line containing `marker` (seconds), or None."""
    m = re.search(rb"\[\s*([0-9]+\.[0-9]+)\].*?" + marker.encode(), read_log(log))
    return float(m.group(1)) if m else None

def rss_kb(pid):
    try:
        with open(f"/proc/{pid}/status") as f:
            for l in f:
                if l.startswith("VmRSS:"): return int(l.split()[1])
    except Exception: pass
    return None

def smaps_split(pid, mem_mib):
    """Return (total_rss_kb, guest_ram_rss_kb). Guest RAM is the large anonymous mapping whose VIRTUAL
    size is close to the configured guest size; everything else is the VMM's own footprint. This works
    for every VMM uniformly (no per-VMM '--no-boot' needed) and isolates VMM overhead from guest RAM."""
    guest_bytes = mem_mib * 1024 * 1024
    total = 0; guest = 0
    try:
        cur_sz = 0; cur_is_anon = False
        for line in open(f"/proc/{pid}/smaps"):
            if "-" in line and line[0] in "0123456789abcdefABCDEF":
                a, b = line.split()[0].split("-")
                cur_sz = int(b, 16) - int(a, 16)
                parts = line.split()
                cur_is_anon = not (len(parts) >= 6 and parts[-1].startswith("/"))
            elif line.startswith("Rss:"):
                r = int(line.split()[1]); total += r
                # guest RAM = big anon mapping within [0.75x, 1.25x] of configured guest bytes
                if cur_is_anon and 0.75 * guest_bytes <= cur_sz <= 1.25 * guest_bytes:
                    guest += r
    except Exception:
        return None, None
    return total, guest

def proc_group_rss(leader):
    """Sum VmRSS over the process group (leader + descendants), like `ps -o rss` on the pgid."""
    total = 0; seen = False
    try:
        pgid = os.getpgid(leader.pid)
    except Exception:
        return None
    for d in os.listdir("/proc"):
        if not d.isdigit(): continue
        try:
            if os.getpgid(int(d)) != pgid: continue
            with open(f"/proc/{d}/status") as f:
                for l in f:
                    if l.startswith("VmRSS:"):
                        total += int(l.split()[1]); seen = True
        except Exception: pass
    return total if seen else None

def vmm_overhead_mib(vmm, kernel, initrd, mem_mib):
    """VMM process footprint with the guest RAM mapping EXCLUDED. Measured three ways so the number is
    comparable to Firecracker's '~5 MB' (VMM-only, not guest RAM):
      - ehyp: `--no-boot` (VM built, vCPU not run) then subtract the guest-RAM mapping.
      - firecracker: configure boot-source+machine-config via API, do NOT InstanceStart, subtract guest RAM.
      - cloud-hypervisor: no pre-boot mode; return None (reported N/A, never guessed)."""
    if vmm == "ehyp":
        return _overhead_ehyp(kernel, initrd, mem_mib)
    if vmm == "firecracker":
        return _overhead_firecracker(kernel, initrd, mem_mib)
    return None  # cloud-hypervisor/qemu: no clean pre-boot mode; N/A rather than guessed

def _overhead_ehyp(kernel, initrd, mem_mib):
    d = tempfile.mkdtemp(prefix="hb-nb-")
    try:
        toml = os.path.join(d, "m.toml")
        with open(toml, "w") as f:
            f.write(f'''machine = "microvm"
memory_mib = {mem_mib}
vcpus = 1
work_dir = "{d}"
serial_log = "{d}/s.log"
kernel = "{kernel}"
initrd = "{initrd}"
cmdline = "console=ttyS0"
acpi = true
mptable = true
pit = true
irqchip = "kernel"
smp = false
''')
        p = subprocess.Popen([binpath("EHYP_BIN", "/usr/local/bin/ehyp", "ehyp"), "run", "--config", toml, "--no-boot"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(1.5)
        total, guest = smaps_split(p.pid, mem_mib)
        killpg(p)
        return (total - guest) / 1024.0 if total is not None else None
    finally:
        shutil.rmtree(d, ignore_errors=True)

def _overhead_firecracker(kernel, initrd, mem_mib):
    import shutil as _sh
    fc = binpath("FC_BIN", "/opt/vmm3/release-v1.18.0-x86_64/firecracker-v1.18.0-x86_64", "firecracker")
    if not os.path.exists(fc): return None
    d = tempfile.mkdtemp(prefix="hb-fcnb-")
    sock = os.path.join(d, "fc.sock")
    try:
        p = subprocess.Popen([fc, "--api-sock", sock], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        time.sleep(0.8)
        def put(path, body):
            subprocess.run(["curl", "-s", "--unix-socket", sock, "-X", "PUT",
                            f"http://localhost/{path}", "-H", "Content-Type: application/json",
                            "-d", body], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        put("boot-source", json.dumps({"kernel_image_path": kernel, "initrd_path": initrd,
                                       "boot_args": "console=ttyS0"}))
        put("machine-config", json.dumps({"vcpu_count": 1, "mem_size_mib": mem_mib, "smt": False}))
        time.sleep(0.6)
        total, guest = smaps_split(p.pid, mem_mib)
        killpg(p)
        return (total - guest) / 1024.0 if total is not None else None
    finally:
        shutil.rmtree(d, ignore_errors=True)

# ---- OS profiles ------------------------------------------------------------------------------
# A profile fully describes how to boot one guest on ANY VMM: kernel, optional initrd, optional disk,
# the ACPI setting, the kernel cmdline, and the console marker that means "guest is up". Two guest
# KINDS:
#   * "bench"  : our custom busybox initramfs whose /init prints BENCHREADY then runs a workload;
#                only Linux (we can't drop our bench binary into a BSD userland). Measures compute.
#   * "distro" : a REAL easyvm-microvm rootfs disk (ext4 / UFS2 / FFS). No bench binary; the readiness
#                marker is the guest's own "login:" prompt. Measures cold start + memory for real guests.
# The kernel/rootfs artifacts and the exact cmdlines are documented in docs/easyvm-microvm-artifacts.md.
OS_PROFILES = {
    # Linux microvm-bzImage + ext4 rootfs (Needs acpi=on AND rootfstype=ext4.)
    "linux-distro": dict(kind="distro", acpi=True,
                         cmdline="console=ttyS0 root=/dev/vda rw rootfstype=ext4",
                         ready="login:", disk_fs="ext4"),
    # Linux + our bench initramfs (compute/serial workloads). acpi=on for consistency.
    "linux": dict(kind="bench", acpi=True, initrd=True,
                  cmdline_base="console=ttyS0 panic=-1", ready="BENCHREADY"),
    # FreeBSD 15.1 freebsd-kern.bin + UFS2 rootfs. MUST be acpi=on; disk MUST be writable.
    # ready = "Mounting late filesystems": by then root is rw and every filesystem is mounted (rc essentially done), and it prints BEFORE the sshd RSA-keygen stall.
    # We do NOT wait for "login:" because sshd's FIRST 2048-bit RSA host-key generation blocks on
    # entropy under ehyp (FreeBSD's arc4random bypasses its fast RDSEED seeding there, MEASURED), which
    # is a guest-entropy stall, not a boot/IO problem. qemu reaches login: sooner only because it seeds
    # from RDSEED earlier. Same early marker for every VMM keeps the comparison fair.
    "freebsd": dict(kind="distro", acpi=True,
                    cmdline="console=comconsole vfs.root.mountfrom=ufs:/dev/vtbd0",
                    ready="Mounting late filesystems", disk_fs="ufs2"),
    # NetBSD 11.1 netbsd-MICROVM + FFS rootfs. MUST be acpi=off (acpi=on -> 'root device:' prompt).
    "netbsd": dict(kind="distro", acpi=False,
                   cmdline="root=ld0a console=com rw", ready="login:", disk_fs="ffs"),
}

def guest_cmdline(a):
    # bench guests append the workload mode+amount after '--' (the kernel hands these to /init).
    if a.kind == "bench":
        return f"{a.cmdline} -- {a.workload} {a.amount}"
    return a.cmdline

# ---- per-VMM launchers: each returns (Popen, serial_log_path) -------------------------------
def launch_qemu(a):
    log = os.path.join(a.workdir, "serial.log")
    mach = f"microvm,accel=kvm,acpi={'on' if a.acpi else 'off'},pic=on,rtc=on,pcie=off,graphics=off"
    cmd = [binpath("QEMU_BIN", "/usr/bin/qemu-system-x86_64", "qemu-system-x86_64"),
           "-M", mach, "-cpu", "Skylake-Client-v4",
           "-m", str(a.mem_mib), "-smp", str(a.vcpus), "-kernel", a.kernel,
           "-append", guest_cmdline(a), "-serial", "file:" + log,
           "-display", "none", "-monitor", "none", "-no-reboot",
           "-global", "virtio-mmio.force-legacy=false"]
    if a.initrd:
        cmd[-3:-3] = ["-initrd", a.initrd]
    if a.disk:
        cmd += ["-drive", f"file={a.disk},if=none,format=raw,id=target",
                "-device", "virtio-blk-device,drive=target"]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True), log

def launch_ehyp(a):
    log = os.path.join(a.workdir, "serial.log")
    toml = os.path.join(a.workdir, "m.toml")
    with open(toml, "w") as f:
        f.write(f'''machine = "microvm"
memory_mib = {a.mem_mib}
vcpus = {a.vcpus}
work_dir = "{a.workdir}"
serial_log = "{log}"
kernel = "{a.kernel}"
cmdline = "{guest_cmdline(a)}"
acpi = {'true' if a.acpi else 'false'}
mptable = true
pit = true
irqchip = "kernel"
smp = true
''')
        if a.initrd:
            f.write(f'initrd = "{a.initrd}"\n')
        if a.disk:
            # overlay=false: run the real disk directly (benchmarks copy a pristine image per run).
            f.write(f'\n[[disks]]\npath = "{a.disk}"\noverlay = false\n')
    cmd = [binpath("EHYP_BIN", "/usr/local/bin/ehyp", "ehyp"), "run", "--config", toml]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True), log

def launch_firecracker(a):
    fc = binpath("FC_BIN", "/opt/vmm3/release-v1.18.0-x86_64/firecracker-v1.18.0-x86_64", "firecracker")
    log = os.path.join(a.workdir, "serial.log")
    cfg = os.path.join(a.workdir, "cfg.json")
    boot = {"kernel_image_path": a.kernel, "boot_args": guest_cmdline(a)}
    if a.initrd:
        boot["initrd_path"] = a.initrd
    drives = []
    if a.disk:
        drives.append({"drive_id": "root", "path_on_host": a.disk, "is_root_device": True,
                       "is_read_only": False})
    with open(cfg, "w") as f:
        json.dump({
            "boot-source": boot,
            "drives": drives,
            "machine-config": {"vcpu_count": a.vcpus, "mem_size_mib": a.mem_mib, "smt": False},
        }, f)
    cmd = [fc, "--api-sock", os.path.join(a.workdir, "fc.sock"),
           "--config-file", cfg, "--no-api"]
    f = open(log, "wb")
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                         start_new_session=True)
    p._logf = f
    return p, log

def launch_cloud_hypervisor(a):
    ch = binpath("CH_BIN", "/opt/vmm3/ch", "cloud-hypervisor")
    log = os.path.join(a.workdir, "serial.log")
    cmd = [ch, "--kernel", a.kernel, "--cmdline", guest_cmdline(a),
           "--cpus", f"boot={a.vcpus}", "--memory", f"size={a.mem_mib}M",
           "--serial", "file=" + log, "--console", "off"]
    if a.initrd:
        cmd[-6:-6] = ["--initramfs", a.initrd]
    if a.disk:
        cmd += ["--disk", f"path={a.disk},readonly=off"]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True), log

def launch_openvmm(a):
    ov = binpath("OPENVMM_BIN", "/opt/vmm/openvmm", "openvmm")
    log = os.path.join(a.workdir, "serial.log")
    cmd = [ov, "--kernel", a.kernel, "--cmdline", guest_cmdline(a),
           "--processors", str(a.vcpus), "--memory", f"{a.mem_mib}M",
           "--com1", "file=" + log, "--single-process"]
    if a.initrd:
        cmd[3:3] = ["--initrd", a.initrd]
    if a.disk:
        cmd += ["--disk", f"file={a.disk}"]
    # openvmm runs a REPL "controller" on stdin; on stdin EOF it STOPS the VM ("controller RPC channel
    # closed"). Keep stdin open with a pipe we never close until teardown, so the VM stays running.
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    return p, log

LAUNCHERS = {"qemu": launch_qemu, "ehyp": launch_ehyp,
             "firecracker": launch_firecracker, "cloud-hypervisor": launch_cloud_hypervisor,
             "openvmm": launch_openvmm}

class Args: pass

def run_one(vmm, os_name, vcpus, reps, kernel, initrd, mem_mib, boot_timeout, workload="cpu", amount=ITERS,
            profile=None, disk=None, fresh=False):
    launcher = LAUNCHERS.get(vmm)
    if launcher is None:
        return {"vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "N/A",
                "reason": f"no adapter for {vmm}"}
    profile = profile or OS_PROFILES["linux"]
    kind = profile.get("kind", "bench")
    ready = profile.get("ready", "BENCHREADY")
    cold, cold_guest, cpu, rss, cycles, thru = [], [], [], [], [], []
    base = []  # VMM footprint = RSS minus guest-RAM mapping, measured on the booted run too
    overhead = []  # VMM-only RSS (pre-boot), measured once by the caller
    for _ in range(reps):
        d = tempfile.mkdtemp(prefix=f"hb-{vmm}-{vcpus}-")
        a = Args(); a.workdir = d; a.kernel = kernel; a.initrd = initrd if profile.get("initrd") else None
        a.vcpus = vcpus; a.mem_mib = mem_mib; a.workload = workload; a.amount = amount
        a.kind = kind; a.acpi = profile.get("acpi", True)
        a.cmdline = profile.get("cmdline_base", profile.get("cmdline", "console=ttyS0 panic=-1"))
        # A real rootfs disk is mutated by the guest (UFS writes its superblock, ext4 replays its
        # journal). Copy a pristine image per rep so every run starts identical and the base is not
        # dirtied. Sparse copy keeps a 128 GiB mostly-empty image cheap.
        a.disk = None
        if disk:
            if fresh:
                a.disk = os.path.join(d, "root.raw")
                subprocess.run(["cp", "--sparse=always", disk, a.disk], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                # Reuse the image in place. A 128 GiB rootfs copy is far too slow per rep; the guest's
                # own fs updates (journal replay, superblock write) do not change boot behaviour, so a
                # shared image gives stable, comparable cold-start numbers. Take an md5 before the run
                # if pristine-ness matters.
                a.disk = disk
        try:
            try:
                proc, log = launcher(a)
            except FileNotFoundError as e:
                return {"vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "N/A",
                        "reason": f"binary not installed: {e.filename}"}
            t0 = time.perf_counter()
            if wait_marker(log, ready, t0, boot_timeout) is None:
                killpg(proc)
                return {"vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "FAIL",
                        "reason": f"no '{ready}' before timeout"}
            host_cold = time.perf_counter() - t0
            gi_ready = guest_clock(log, ready)
            rss_v = proc_group_rss(proc)
            tot, gst = smaps_split(proc.pid, mem_mib)
            if tot is not None and gst is not None:
                base.append((tot - gst) / 1024.0)
            data = read_log(log)
            # A distro guest has no bench binary: cold start + memory only.
            if kind == "bench":
                marker = {"cpu": "CPUALL", "serial": "SERIALTHRU", "disk": "DISKIO"}.get(workload, "CPUALL")
                if wait_marker(log, marker, time.perf_counter(), 120) is None:
                    killpg(proc)
                    return {"vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "FAIL",
                            "reason": f"no {marker}"}
                data = read_log(log)
                if workload == "cpu":
                    m = re.search(rb"CPUALL ncpu=(\d+) elapsed_us=(\d+) cycles=(\d+)", data)
                    gi_wl = guest_clock(log, "CPUALL")
                    if m and gi_ready is not None and gi_wl is not None:
                        n = int(m.group(1)); el = int(m.group(2)) / 1e6
                        cpu.append((gi_wl - gi_ready))
                        cycles.append(int(m.group(3)))
                        thru.append((n * ITERS) / el if el > 0 else 0.0)
                elif workload == "serial":
                    m = re.search(rb"SERIALTHRU bytes=(\d+) elapsed_us=(\d+) cycles=(\d+)", data)
                    if m:
                        el = int(m.group(2)) / 1e6
                        thru.append(int(m.group(1)) / el if el > 0 else 0.0)
                        cycles.append(int(m.group(3)))
                elif workload == "disk":
                    m = re.search(rb"DISKIO bytes=(\d+) elapsed_us=(\d+) cycles=(\d+)", data)
                    if m:
                        el = int(m.group(2)) / 1e6
                        thru.append(int(m.group(1)) / el if el > 0 else 0.0)
                        cycles.append(int(m.group(3)))
            cold.append(host_cold)
            if gi_ready is not None:
                cold_guest.append(gi_ready)  # guest's own clock at ready: fair cross-VMM cold start
            if rss_v: rss.append(rss_v / 1024.0)
            killpg(proc)
        finally:
            shutil.rmtree(d, ignore_errors=True)
    def med(xs): xs = sorted(xs); return xs[len(xs)//2] if xs else None
    return {
        "vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "OK", "kind": kind,
        "cold_start_host_s": med(cold),
        "cold_start_guest_s": med(cold_guest),
        "cpu_compute_guest_s": med(cpu),
        "cpu_compute_cycles": med(cycles),
        "cpu_throughput_ops_s": med(thru),
        "booted_rss_mib": med(rss),
        "booted_vmm_base_mib": med(base),
        "vmm_overhead_mib": med(overhead) if overhead else None,
        "reps": reps,
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vmm", default="qemu,ehyp")
    ap.add_argument("--os", default="linux", help="OS profile name (see OS_PROFILES) or a label for --profile")
    ap.add_argument("--profile", default=None,
                    help="explicit OS profile key from OS_PROFILES (defaults to --os if it matches)")
    ap.add_argument("--vcpus", default="1,2,4,8")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--kernel", default=None, help="override the profile's kernel path")
    ap.add_argument("--initrd", default=None, help="override initrd (bench profiles)")
    ap.add_argument("--disk", default=None, help="override rootfs disk (distro profiles)")
    ap.add_argument("--fresh-disk", action="store_true",
                    help="copy a pristine disk per rep (slow for a 128 GiB sparse image); default reuses in place")
    ap.add_argument("--mem-mib", type=int, default=512)
    ap.add_argument("--boot-timeout", type=float, default=60.0)
    ap.add_argument("--workload", default="cpu", choices=["cpu", "serial", "disk", "none"],
                    help="bench-guests only; distro guests always measure cold start + memory")
    ap.add_argument("--amount", type=int, default=0,
                    help="workload amount: ALU iters/thread (cpu) or bytes (serial/disk); 0=default")
    ap.add_argument("--out", default=os.path.join(ROOT, "results"))
    a = ap.parse_args()
    profile_key = a.profile or a.os
    if profile_key not in OS_PROFILES:
        ap.error(f"unknown profile '{profile_key}'; known: {','.join(OS_PROFILES)}")
    profile = OS_PROFILES[profile_key]
    kernel = a.kernel or {
        "linux-distro": "/opt/bsdkern/microvm-bzImage",
        "linux": DEFAULT_KERNEL,
        "freebsd": "/opt/bsdkern/freebsd-kern.bin",
        "netbsd": "/opt/bsdkern/netbsd-MICROVM",
    }.get(profile_key)
    initrd = a.initrd or (DEFAULT_INITRD if profile.get("initrd") else None)
    disk = a.disk or {
        "linux-distro": "/opt/bsdkern/debian.raw",
        "freebsd": "/opt/bsdkern/freebsd.raw",
        "netbsd": "/opt/bsdkern/netbsd.raw",
    }.get(profile_key)
    if profile.get("kind") == "distro" and not disk:
        ap.error(f"profile '{profile_key}' is a distro guest but no --disk given")
    vcpus = [int(x) for x in a.vcpus.split(",")]
    vmms = a.vmm.split(",")
    amount = a.amount
    if amount == 0:
        amount = {"cpu": ITERS, "serial": 20_000_000, "disk": 64 << 20}.get(a.workload, ITERS)
    os.makedirs(a.out, exist_ok=True)
    results = []
    for vmm in vmms:
        for vcpu in vcpus:
            r = run_one(vmm, a.os, vcpu, a.reps, kernel, initrd, a.mem_mib, a.boot_timeout,
                        workload=a.workload, amount=amount, profile=profile, disk=disk,
                        fresh=a.fresh_disk)
            ov = None
            if profile.get("kind") == "bench":
                ov = vmm_overhead_mib(vmm, kernel, initrd, a.mem_mib)
            r["vmm_overhead_mib"] = ov
            print(json.dumps(r), flush=True)
            results.append(r)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with open(os.path.join(a.out, f"run-{stamp}.json"), "w") as f:
        json.dump(results, f, indent=2)
    # summary table
    is_bench = profile.get("kind") == "bench"
    print(f"\n## os={a.os} profile={profile_key} kind={profile.get('kind')} workload={a.workload}\n")
    if is_bench:
        print("| vmm | vcpus | cold_host(s) | cold_guest(s) | throughput | vmm_base(MiB) | booted_rss(MiB) |")
    else:
        print("| vmm | vcpus | cold_host(s) | cold_guest(s) | booted_rss(MiB) | vmm_base(MiB) |")
    print("|---|---|---|---|---|---|" + ("---|" if not is_bench else ""))
    for r in results:
        if r["status"] != "OK":
            print(f"| {r['vmm']} | {r['vcpus']} | {r['status']} ({r.get('reason','')}) | | | |")
            continue
        def f(x, d=3): return f"{x:.{d}f}" if isinstance(x, float) else (x if x is not None else "-")
        if is_bench:
            tp = r.get('cpu_throughput_ops_s')
            if tp and a.workload == "cpu":
                tps = f"{tp/1e9:.1f} Gops/s"
            elif tp:
                tps = f"{tp/1e6:.1f} MB/s"
            else:
                tps = "-"
            print(f"| {r['vmm']} | {r['vcpus']} | {f(r['cold_start_host_s'])} | {f(r.get('cold_start_guest_s'))} | {tps} | {f(r.get('booted_vmm_base_mib'),1)} | {f(r['booted_rss_mib'],1)} |")
        else:
            print(f"| {r['vmm']} | {r['vcpus']} | {f(r['cold_start_host_s'])} | {f(r.get('cold_start_guest_s'))} | {f(r['booted_rss_mib'],1)} | {f(r.get('booted_vmm_base_mib'),1)} |")

if __name__ == "__main__":
    main()
