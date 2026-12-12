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
    """VMM process RSS with the VM built but NOT booted (guest RAM untouched) — the figure comparable to
    Firecracker's '~5 MB' claim (which is the VMM's own footprint, NOT guest RAM). Only ehyp exposes a
    --no-boot mode here; others fall back to measuring the smallest-boot RSS (documented)."""
    if vmm != "ehyp":
        return None  # unknown without per-VMM support; reported as N/A rather than guessed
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
        p = subprocess.Popen(["ehyp", "run", "--config", toml, "--no-boot"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(1.5)
        kb = proc_group_rss(p)
        killpg(p)
        return kb / 1024.0 if kb else None
    finally:
        shutil.rmtree(d, ignore_errors=True)

# ---- per-VMM launchers: each returns (Popen, serial_log_path) -------------------------------
def launch_qemu(a):
    log = os.path.join(a.workdir, "serial.log")
    cmd = ["qemu-system-x86_64", "-M", "microvm,accel=kvm", "-cpu", "Skylake-Client",
           "-m", str(a.mem_mib), "-smp", str(a.vcpus), "-kernel", a.kernel, "-initrd", a.initrd,
           "-append", "console=ttyS0 panic=-1", "-serial", "file:" + log,
           "-display", "none", "-monitor", "none", "-no-reboot"]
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
initrd = "{a.initrd}"
cmdline = "console=ttyS0 panic=-1"
acpi = true
mptable = true
pit = true
irqchip = "kernel"
smp = true
''')
    cmd = ["ehyp", "run", "--config", toml]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True), log

LAUNCHERS = {"qemu": launch_qemu, "ehyp": launch_ehyp}

class Args: pass

def run_one(vmm, os_name, vcpus, reps, kernel, initrd, mem_mib, boot_timeout):
    launcher = LAUNCHERS.get(vmm)
    if launcher is None:
        return {"vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "N/A",
                "reason": f"no adapter for {vmm}"}
    cold, cpu, rss, cycles, thru = [], [], [], [], []
    overhead = []  # VMM-only RSS (no-boot), measured once
    for _ in range(reps):
        d = tempfile.mkdtemp(prefix=f"hb-{vmm}-{vcpus}-")
        a = Args(); a.workdir = d; a.kernel = kernel; a.initrd = initrd
        a.vcpus = vcpus; a.mem_mib = mem_mib
        try:
            proc, log = launcher(a)
            t0 = time.perf_counter()
            if wait_marker(log, "BENCHREADY", t0, boot_timeout) is None:
                killpg(proc)
                return {"vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "FAIL",
                        "reason": "no BENCHREADY before timeout"}
            host_cold = time.perf_counter() - t0
            gi_ready = guest_clock(log, "BENCHREADY")
            # wait for CPUALL
            if wait_marker(log, "CPUALL", time.perf_counter(), 60) is None:
                killpg(proc)
                return {"vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "FAIL",
                        "reason": "no CPUALL"}
            rss_v = proc_group_rss(proc)
            m = re.search(rb"CPUALL ncpu=(\d+) elapsed_us=(\d+) cycles=(\d+)", read_log(log))
            gi_cpuall = guest_clock(log, "CPUALL")
            if m and gi_ready is not None and gi_cpuall is not None:
                n = int(m.group(1)); el = int(m.group(2)) / 1e6
                cpu.append((gi_cpuall - gi_ready))
                cycles.append(int(m.group(3)))
                # throughput = total ALU iterations completed / elapsed (iters is fixed per core)
                thru.append((n * ITERS) / el if el > 0 else 0.0)
            cold.append(host_cold)
            if rss_v: rss.append(rss_v / 1024.0)
            killpg(proc)
        finally:
            shutil.rmtree(d, ignore_errors=True)
    def med(xs): xs = sorted(xs); return xs[len(xs)//2] if xs else None
    return {
        "vmm": vmm, "os": os_name, "vcpus": vcpus, "status": "OK",
        "cold_start_host_s": med(cold),
        "cpu_compute_guest_s": med(cpu),
        "cpu_compute_cycles": med(cycles),
        "cpu_throughput_ops_s": med(thru),
        "booted_rss_mib": med(rss),
        "vmm_overhead_mib": med(overhead) if overhead else None,
        "reps": reps,
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vmm", default="qemu,ehyp")
    ap.add_argument("--os", default="linux")
    ap.add_argument("--vcpus", default="1,2,4,8")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--kernel", default=DEFAULT_KERNEL)
    ap.add_argument("--initrd", default=DEFAULT_INITRD)
    ap.add_argument("--mem-mib", type=int, default=512)
    ap.add_argument("--boot-timeout", type=float, default=30.0)
    ap.add_argument("--out", default=os.path.join(ROOT, "results"))
    a = ap.parse_args()
    vcpus = [int(x) for x in a.vcpus.split(",")]
    vmms = a.vmm.split(",")
    os.makedirs(a.out, exist_ok=True)
    results = []
    for vmm in vmms:
        ov = vmm_overhead_mib(vmm, a.kernel, a.initrd, a.mem_mib)
        for vcpu in vcpus:
            r = run_one(vmm, a.os, vcpu, a.reps, a.kernel, a.initrd, a.mem_mib, a.boot_timeout)
            r["vmm_overhead_mib"] = ov
            print(json.dumps(r), flush=True)
            results.append(r)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with open(os.path.join(a.out, f"run-{stamp}.json"), "w") as f:
        json.dump(results, f, indent=2)
    # summary table
    print("\n## cold start (host s) / compute (guest s) / idle RSS (MiB)\n")
    print("| vmm | vcpus | cold_start(s) | compute(s) | throughput(Gops/s) | vmm_overhead(MiB) | booted_rss(MiB) |")
    print("|---|---|---|---|---|---|---|")
    for r in results:
        if r["status"] != "OK":
            print(f"| {r['vmm']} | {r['vcpus']} | {r['status']} ({r.get('reason','')}) | | | |")
        else:
            def f(x, d=3): return f"{x:.{d}f}" if isinstance(x, float) else (x if x is not None else "-")
            tp = r.get('cpu_throughput_ops_s')
            tps = f"{tp/1e9:.1f}" if tp else "-"
            print(f"| {r['vmm']} | {r['vcpus']} | {f(r['cold_start_host_s'])} | {f(r['cpu_compute_guest_s'])} | {tps} | {f(r.get('vmm_overhead_mib'),1)} | {f(r['booted_rss_mib'],1)} |")

if __name__ == "__main__":
    main()
