#!/usr/bin/env python3
"""Device-level VMM benchmark runner.

Boots the same static-musl device benchmark guest (`guests/dev/bench_dev.c`) on each VMM with the
same virtual device, runs one workload, and parses the guest's `RESULT <mode> ...` line.

Uniform protocol: the guest prints `BENCHREADY` and then one `RESULT <mode> status=OK ...` line; the
numbers are guest-internal (CLOCK_MONOTONIC, us around the transfer loop), so the comparison is
independent of host scheduling jitter. Every VMM is launched sequentially on the same host so no two
VMs compete for memory bandwidth.

Supported matrix (N/A reasons are recorded in the artifact, never fabricated):
  serial  qemu / ehyp / cloud-hypervisor / firecracker
  blk     qemu / ehyp / cloud-hypervisor / firecracker
  rng     qemu / ehyp / cloud-hypervisor / firecracker
  net     qemu (user slirp) / ehyp (in-process slirp); CH/FC require a TAP they can own (N/A here)
  pmem    ehyp / cloud-hypervisor / firecracker; qemu microvm NFIT conflicts with low RAM (N/A)
  p9      qemu (virtio-9p-device) / ehyp; CH/FC have no 9p device
  vsock   ehyp / cloud-hypervisor / firecracker; qemu needs /dev/vhost-vsock (N/A here)
  input   qemu (QMP sendkey) / ehyp (daemon `key`)

Usage:
  dev_bench.py --vmm qemu,ehyp,cloud-hypervisor,firecracker --workload serial,blk,rng,...
  dev_bench.py --workload all --reps 5 --out results/dev
"""
import argparse, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "runner"))
import hb  # noqa: E402  (binpath / read_log / wait_marker / killpg)

DEFAULT_KERNEL = "/tmp/hbker"
DEFAULT_INITRD = "/tmp/hb-initrd.cpio.gz"
PORT_NET = 47590
PORT_VSOCK = 12345

# Default workload payloads (bytes / seconds). Matches the guest argument ABI.
WORKLOADS = {
    "serial": {"amount": 1 << 20},
    "blk": {"amount": 64 << 20, "bs": 1 << 20, "qd": 1},
    "rng": {"amount": 16 << 20},
    "net": {"amount": 4 << 20},
    "pmem": {"amount": 64 << 20},
    "p9": {"amount": 16 << 20, "iters": 16},
    "vsock": {"amount": 4 << 20},
    "input": {"amount": 4},
    "cpu": {"ncpu": "auto", "iters": 20000000},
    "membw": {"mb": 64, "reps": 16, "threads": "auto"},
    "iommu": {"amount": 64 << 20, "bs": 1 << 20, "qd": 1},
    "seed": {"amount": 16 << 20},
    "balloon": {"amount": 4},
    "hotplug": {"amount": 10},
}

# Which VMMs implement each device.
SUPPORT = {
    "serial": {"qemu", "ehyp", "cloud-hypervisor", "firecracker"},
    "blk": {"qemu", "ehyp", "cloud-hypervisor", "firecracker"},
    "rng": {"qemu", "ehyp", "cloud-hypervisor", "firecracker"},
    "net": {"qemu", "ehyp"},
    "pmem": {"ehyp", "cloud-hypervisor", "firecracker"},
    "p9": {"qemu", "ehyp"},
    "vsock": {"ehyp", "cloud-hypervisor", "firecracker"},
    "input": {"qemu", "ehyp"},
    "cpu": {"qemu", "ehyp", "cloud-hypervisor", "firecracker"},
    "membw": {"qemu", "ehyp", "cloud-hypervisor", "firecracker"},
    "iommu": {"qemu", "ehyp"},
    "seed": {"qemu", "ehyp"},
    "balloon": {"qemu", "ehyp", "cloud-hypervisor", "firecracker"},
    "hotplug": {"ehyp"},
}
NA_REASON = {
    ("net", "cloud-hypervisor"): "CH net requires a TAP the VMM owns; the container has no shared TAP",
    ("net", "firecracker"): "FC net requires a TAP the VMM owns; the container has no shared TAP",
    ("pmem", "qemu"): "qemu microvm virtio-pmem NFIT overlaps low RAM (nd_pmem could not reserve region)",
    ("p9", "cloud-hypervisor"): "cloud-hypervisor has no virtio-9p device",
    ("p9", "firecracker"): "firecracker has no virtio-9p device",
    ("vsock", "qemu"): "qemu vhost-vsock needs /dev/vhost-vsock (not present in this container)",
}


class _Listener:
    """Host-side listener that accepts one stream and counts bytes."""

    def __init__(self, kind, path_or_port, timeout=20.0):
        self.kind = kind
        self.path_or_port = path_or_port
        self.timeout = timeout
        self.bytes = 0
        self.connected = False
        self.error = None
        self._sock = None
        self._thread = None
        self.ready = threading.Event()
        self._stop = False

    def start(self):
        if self.kind == "tcp":
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", self.path_or_port))
        else:
            if os.path.exists(self.path_or_port):
                os.unlink(self.path_or_port)
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(self.path_or_port)
        s.listen(1)
        s.settimeout(0.2)
        self._sock = s
        self.ready.set()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        deadline = time.time() + self.timeout
        conn = None
        while time.time() < deadline and not self._stop:
            try:
                conn, _ = self._sock.accept()
                break
            except socket.timeout:
                continue
            except OSError:
                break
        if conn is None:
            self.error = "timeout waiting for guest connection"
            return
        self.connected = True
        conn.settimeout(0.5)
        while time.time() < deadline and not self._stop:
            try:
                d = conn.recv(65536)
                if not d:
                    break
                self.bytes += len(d)
            except socket.timeout:
                continue
            except OSError as e:
                self.error = str(e)
                break
        try:
            conn.close()
        except OSError:
            pass

    def stop(self):
        self._stop = True
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass
        if self._thread:
            self._thread.join(timeout=1.0)
        if self.kind == "unix" and os.path.exists(self.path_or_port):
            try:
                os.unlink(self.path_or_port)
            except OSError:
                pass


class A:
    pass


def guest_cmdline(a):
    w = a.workload
    if w == "serial":
        payload = f"serial {a.amount}"
    elif w == "blk":
        payload = f"blk /dev/vda {a.amount} {a.bs} {a.qd} r"
    elif w == "rng":
        payload = f"rng {a.amount}"
    elif w == "net":
        payload = f"net 10.0.2.2 {PORT_NET} {a.amount}"
    elif w == "pmem":
        payload = f"pmem /dev/pmem0 {a.amount}"
    elif w == "p9":
        payload = f"p9 hostshare read {a.iters}"
    elif w == "vsock":
        payload = f"vsock {a.port} {a.amount}"
    elif w == "input":
        payload = f"input {a.input_dev} {a.amount}"
    elif w == "cpu":
        n = a.ncpu if a.ncpu and a.ncpu != "auto" else a.vcpus
        payload = f"cpu {n} {a.iters}"
    elif w == "membw":
        t = a.threads if a.threads and a.threads != "auto" else a.vcpus
        payload = f"membw {a.mb} {a.reps_mem} {t}"
    elif w == "iommu":
        payload = f"blk /dev/vda {a.amount} {a.bs} {a.qd} r"
    elif w == "seed":
        payload = f"seed /dev/vda {a.amount}"
    elif w == "balloon":
        payload = f"balloon {a.amount}"
    elif w == "hotplug":
        payload = f"hotplug {a.amount}"
    else:
        payload = "serial 1024"
    return f"console=ttyS0 panic=-1 -- {payload}"


def microvm_common(a):
    return a.workload in ("serial", "blk", "rng", "net", "pmem", "p9", "vsock", "input")


def launch_qemu(a):
    log = os.path.join(a.workdir, "serial.log")
    q35 = a.machine == "q35"
    if q35:
        mach = "q35,accel=kvm"
        suffix = "-pci"
        extra_global = []
    else:
        mach = "microvm,accel=kvm,acpi=on,pic=on,rtc=on,pcie=off,graphics=off"
        suffix = "-device"
        extra_global = ["-global", "virtio-mmio.force-legacy=false"]
    cmd = [hb.binpath("QEMU_BIN", "/usr/bin/qemu-system-x86_64", "qemu-system-x86_64"),
           "-M", mach, "-cpu", "Skylake-Client-v4", "-m", str(a.mem_mib), "-smp", str(a.vcpus),
           "-kernel", a.kernel, "-initrd", a.initrd, "-append", guest_cmdline(a),
           "-serial", "file:" + log, "-display", "none", "-no-reboot"] + extra_global
    if a.workload == "input":
        cmd += ["-monitor", "unix:" + a.mon_sock + ",server,nowait"]
    else:
        cmd += ["-monitor", "none"]
    w = a.workload
    # q35 is a PC machine: it needs a disk; use the disk for blk and a tiny dummy otherwise so the
    # device set matches ehyp q35 (which validates the same rule).
    if w in ("blk", "iommu"):
        disk = a.disk
        if w == "blk":
            cmd += ["-drive", f"file={disk},if=none,format=raw,id=target",
                    "-device", f"virtio-blk{suffix},drive=target"]
        elif w == "iommu":
            cmd += ["-drive", f"file={disk},if=none,format=raw,id=target"]
        else:
            cmd += ["-drive", f"file={disk},if=none,format=raw,id=dummy",
                    "-device", f"virtio-blk{suffix},drive=dummy"]
    if w == "rng":
        cmd += ["-device", f"virtio-rng{suffix}"]
    elif w == "net":
        cmd += ["-netdev", "user,id=n0", "-device", f"virtio-net{suffix},netdev=n0"]
    elif w == "p9":
        cmd += ["-fsdev", f"local,id=fs0,path={a.share},security_model=none,readonly=on",
                "-device", f"virtio-9p{suffix},fsdev=fs0,mount_tag=hostshare"]
    elif w == "pmem":
        cmd += ["-object", f"memory-backend-file,id=m0,mem-path={a.pmem},size=16M,share=on",
                "-device", f"virtio-pmem{suffix},memdev=m0"]
    elif w == "input":
        cmd += ["-device", f"virtio-keyboard{suffix}"]
    elif w == "iommu":
        # virtio-iommu + virtio-blk with iommu_platform=on (DMA translated through the vIOMMU)
        cmd += ["-device", "virtio-iommu-pci", "-device", "virtio-blk-pci,drive=target,iommu_platform=on,disable-legacy=on"]
    elif w == "seed":
        seed = os.path.join(a.workdir, "seed.raw")
        with open(seed, "wb") as f:
            f.write(b"\0" * (16 << 20))
        cmd += ["-drive", f"file={seed},if=none,format=raw,id=seed", "-device", f"virtio-blk{suffix},drive=seed"]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True), log


def launch_ehyp(a):
    log = os.path.join(a.workdir, "serial.log")
    toml = os.path.join(a.workdir, "m.toml")
    q35 = a.machine == "q35"
    if q35:
        lines = [
            'machine = "q35"',
            f"memory_mib = {a.mem_mib}",
            f"vcpus = {a.vcpus}",
            f'work_dir = "{a.workdir}"',
            f'serial_log = "{log}"',
            f'kernel = "{a.kernel}"',
            f'initrd = "{a.initrd}"',
            f'cmdline = "{guest_cmdline(a)}"',
            f'irqchip = "{getattr(a, "irqchip", "kernel")}"',
        ]
    else:
        lines = [
            'machine = "microvm"',
            f"memory_mib = {a.mem_mib}",
            f"vcpus = {a.vcpus}",
            f'work_dir = "{a.workdir}"',
            f'serial_log = "{log}"',
            f'kernel = "{a.kernel}"',
            f'initrd = "{a.initrd}"',
            f'cmdline = "{guest_cmdline(a)}"',
            "mptable = true",
            "pit = true",
            f'irqchip = "{getattr(a, "irqchip", "kernel")}"',
            "smp = true",
        ]
    w = a.workload
    if w == "blk":
        lines += [f'[[disks]]', f'path = "{a.disk}"', "overlay = false"]
    elif q35 and a.dummy_disk and w not in ("seed", "hotplug", "iommu"):
        lines += [f'[[disks]]', f'path = "{a.dummy_disk}"', "overlay = false"]
    if w == "rng":
        lines += ["[virtio.rng]", "enabled = true"]
    elif w == "net":
        lines += ["[network]", 'device = "virtio-net"']
    elif w == "pmem":
        lines += ["[virtio.pmem]", "enabled = true", f'path = "{a.pmem}"', "size_mib = 16"]
    elif w == "p9":
        lines += ["[virtio.9p]", "enabled = true", 'tag = "hostshare"',
                  f'share = "{a.share}"', "readonly = true"]
    elif w == "vsock":
        lines += ["[virtio.vsock]", "enabled = true", "cid = 3",
                  f'listen = "tcp:127.0.0.1:{a.port}"']
    elif w == "input":
        lines += ["[display]", 'device = "virtio-gpu"', "[input]", "virtio_input = true"]
    elif w == "iommu":
        lines += ["[virtio.iommu]", "enabled = true", 'devices = ["virtio-blk"]']
        lines += [f'[[disks]]', f'path = "{a.disk}"', "overlay = false"]
    elif w == "seed":
        seed = os.path.join(a.workdir, "seed.raw")
        with open(seed, "wb") as f:
            f.write(b"\0" * (16 << 20))
        lines += [f'[[disks]]', f'path = "{seed}"', "overlay = false"]
    elif w == "balloon":
        lines += ["balloon = true"]
    elif w == "hotplug":
        if a.machine == "microvm":
            lines += ["hotplug = true"]
            lines += [f'[[disks]]', f'path = "{a.disk}"', "overlay = false"]
        else:
            lines += [f'[[disks]]', f'path = "{a.disk}"', "overlay = false"]
    with open(toml, "w") as f:
        f.write("\n".join(lines) + "\n")
    if w in ("input", "hotplug", "balloon"):
        # daemon so the runner can drive the control API over HTTP
        cmd = [hb.binpath("EHYP_BIN", "/usr/local/bin/ehyp", "ehyp"), "serve",
               "--config", toml, "--listen", f"127.0.0.1:{a.http_port}"]
    else:
        cmd = [hb.binpath("EHYP_BIN", "/usr/local/bin/ehyp", "ehyp"), "run", "--config", toml]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True), log


def launch_cloud_hypervisor(a):
    ch = hb.binpath("CH_BIN", "/tmp/ch-static", "cloud-hypervisor")
    log = os.path.join(a.workdir, "serial.log")
    cmd = [ch, "--kernel", a.kernel, "--initramfs", a.initrd,
           "--cmdline", guest_cmdline(a), "--cpus", f"boot={a.vcpus}", "--memory", f"size={a.mem_mib}M",
           "--serial", "file=" + log, "--console", "off"]
    w = a.workload
    if w == "blk":
        cmd += ["--disk", f"path={a.disk},image_type=raw,readonly=off"]
    elif w == "rng":
        cmd += ["--rng", "src=/dev/urandom"]
    elif w == "pmem":
        cmd += ["--pmem", f"file={a.pmem},size=16M"]
    elif w == "vsock":
        cmd += ["--vsock", f"cid=3,socket={a.vsock_sock}"]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True), log


def launch_firecracker(a):
    fc = hb.binpath("FC_BIN", "/tmp/firecracker", "firecracker")
    log = os.path.join(a.workdir, "serial.log")
    cfg = os.path.join(a.workdir, "cfg.json")
    boot = {"kernel_image_path": a.kernel, "initrd_path": a.initrd, "boot_args": guest_cmdline(a)}
    body = {
        "boot-source": boot,
        "drives": [],
        "machine-config": {"vcpu_count": a.vcpus, "mem_size_mib": a.mem_mib, "smt": False},
    }
    w = a.workload
    if w == "blk":
        body["drives"].append({"drive_id": "root", "path_on_host": a.disk,
                               "is_root_device": True, "is_read_only": False})
    elif w == "rng":
        body["entropy"] = {}
    elif w == "pmem":
        body["pmem"] = [{"id": "p0", "path_on_host": a.pmem,
                         "root_device": False, "read_only": False}]
    elif w == "vsock":
        body["vsock"] = {"vsock_id": "vs1", "guest_cid": 3, "uds_path": a.vsock_sock}
    with open(cfg, "w") as f:
        json.dump(body, f)
    cmd = [fc, "--api-sock", os.path.join(a.workdir, "fc.sock"),
           "--config-file", cfg, "--no-api"]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=open(log, "wb"),
                            stderr=subprocess.STDOUT, start_new_session=True), log


LAUNCHERS = {"qemu": launch_qemu, "ehyp": launch_ehyp,
             "cloud-hypervisor": launch_cloud_hypervisor, "firecracker": launch_firecracker}


def parse_result(data, workload):
    # The guest emits one RESULT line on /dev/console (no kmsg echo since the guest writes only to
    # the console). Take the last complete line for this workload and parse its key=value fields.
    # The iommu workload reuses the blk workload string (same guest loop, DMA via vIOMMU).
    wl = "blk" if workload == "iommu" else workload
    best = None
    for m in re.finditer(rb"RESULT " + wl.encode() + rb" status=(\w+)([^\r\n\x00]*)", data):
        status = m.group(1).decode()
        rest = m.group(2).decode("ascii", "replace")
        kv = {}
        for pat in re.finditer(r"(\w+)=(-?\d+)", rest):
            kv[pat.group(1)] = int(pat.group(2))
        # Accept status-only results (e.g. `RESULT balloon status=OK`).
        best = (status, kv)
    if best is None:
        return None
    status, kv = best
    return {"status": status, **kv}


def run_one(vmm, workload, a, reps, boot_timeout=20.0):
    if vmm in ("cloud-hypervisor", "firecracker") and a.machine == "q35":
        return {"vmm": vmm, "workload": workload, "status": "N/A",
                "reason": f"{vmm} has no q35 machine type (always its own ACPI+PCI layout)"}
    if vmm not in SUPPORT[workload]:
        return {"vmm": vmm, "workload": workload, "status": "N/A",
                "reason": NA_REASON.get((workload, vmm), "device not implemented")}
    if a.machine == "q35" and workload == "hotplug":
        return {"vmm": vmm, "workload": workload, "status": "N/A",
                "reason": "disk hotplug is implemented on the microvm virtio-mmio slot 6 only (q35 has no PCIe hotplug endpoint)"}
    if a.machine == "q35" and workload == "input" and vmm == "ehyp":
        return {"vmm": vmm, "workload": workload, "status": "N/A",
                "reason": "virtio-input is only wired on microvm/mmio; q35 input uses xHCI/PS2"}
    results = []
    for _ in range(reps):
        d = tempfile.mkdtemp(prefix=f"hbdev-{vmm}-{workload}-")
        p = A()
        p.workdir = d
        p.machine = a.machine
        p.irqchip = a.irqchip
        p.vcpus = a.vcpus
        p.ncpu = a.ncpu
        p.iters = a.iters
        p.mb = a.mb
        p.reps_mem = a.reps_mem
        p.threads = a.threads
        p.dummy_disk = None
        p.kernel = a.kernel
        p.initrd = a.initrd
        p.workload = workload
        p.mem_mib = a.mem_mib
        p.amount = a.amount
        p.bs = a.bs
        p.qd = a.qd
        p.port = PORT_VSOCK
        p.input_dev = "/dev/input/event0"
        p.http_port = a.http_port
        p.mon_sock = os.path.join(d, "mon.sock")
        p.disk = None
        p.share = None
        p.pmem = None
        p.vsock_sock = None
        listener = None
        try:
            p.dummy_disk = os.path.join(d, "dummy.raw")
            subprocess.run(["dd", "if=/dev/zero", f"of={p.dummy_disk}", "bs=1K", "count=64",
                            "status=none"], check=True)
            if workload in ("blk", "iommu", "hotplug", "seed"):
                p.disk = os.path.join(d, "d.raw")
                subprocess.run(["dd", "if=/dev/zero", f"of={p.disk}", "bs=1M", "count=64",
                                "status=none"], check=True)
            elif workload == "pmem":
                p.pmem = os.path.join(d, "p.raw")
                subprocess.run(["dd", "if=/dev/zero", f"of={p.pmem}", "bs=1M", "count=16",
                                "status=none"], check=True)
            elif workload == "p9":
                p.share = os.path.join(d, "share")
                os.makedirs(p.share)
                with open(os.path.join(p.share, "data.bin"), "wb") as f:
                    f.write(os.urandom(16 << 20))
            if workload == "net":
                listener = _Listener("tcp", PORT_NET)
                listener.start()
            elif workload == "vsock":
                if vmm == "ehyp":
                    listener = _Listener("tcp", PORT_VSOCK)
                else:
                    p.vsock_sock = os.path.join(d, "vsock.sock")
                    # FC: uds_path_<port>; CH: <socket>_<port> (guest dst port)
                    listener = _Listener("unix", f"{p.vsock_sock}_{PORT_VSOCK}")
                listener.start()
            proc, log = LAUNCHERS[vmm](p)
            t0 = time.perf_counter()
            if hb.wait_marker(log, "BENCHREADY", t0, boot_timeout) is None:
                hb.killpg(proc)
                results.append({"status": "FAIL", "reason": "no BENCHREADY"})
                continue
            cold_host_s = time.perf_counter() - t0
            try:
                rss_kb = None
                with open(f"/proc/{proc.pid}/status") as _f:
                    for _l in _f:
                        if _l.startswith("VmRSS:"):
                            rss_kb = int(_l.split()[1])
                            break
                rss_mib = (rss_kb / 1024.0) if rss_kb else None
            except Exception:
                rss_mib = None
            if workload == "input":
                time.sleep(0.3)
                if vmm == "ehyp":
                    for key in ("a", "b", "c"):
                        subprocess.run(["curl", "-s", "-X", "POST",
                                        f"http://127.0.0.1:{a.http_port}/api/command",
                                        "-d", json.dumps({"command": "key", "key": key})],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        time.sleep(0.05)
                else:
                    # qemu HMP over the unix monitor (plain text, no QMP handshake)
                    time.sleep(0.2)
                    try:
                        ms = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        ms.connect(p.mon_sock)
                        ms.settimeout(0.5)
                        for key in ("a", "b", "c"):
                            ms.sendall(f"sendkey {key}\n".encode())
                            time.sleep(0.05)
                        ms.close()
                    except OSError as e:
                        results.append({"status": "FAIL", "reason": f"qemu monitor: {e}"})
                        hb.killpg(proc)
                        continue
            if workload == "hotplug":
                # ehyp daemon: attach a second disk via the HTTP control API and time the guest seeing it
                time.sleep(0.2)
                hp = os.path.join(d, "d2.raw")
                subprocess.run(["dd", "if=/dev/zero", f"of={hp}", "bs=1M", "count=1",
                                "status=none"], check=True)
                try:
                    subprocess.run(["curl", "-s", "-X", "POST",
                                    f"http://127.0.0.1:{a.http_port}/api/command",
                                    "-d", json.dumps({"command": "hotplug", "path": hp})],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                except Exception:
                    pass
            if workload == "balloon":
                time.sleep(0.3)
                subprocess.run(["curl", "-s", "-X", "POST",
                                f"http://127.0.0.1:{a.http_port}/api/command",
                                "-d", json.dumps({"command": "balloon", "pages": 65536})],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.5)
                for _ in range(100):
                    out = subprocess.run(["curl", "-s", "-X", "POST",
                                          f"http://127.0.0.1:{a.http_port}/api/command",
                                          "-d", '{"command":"balloon"}'],
                                         capture_output=True).stdout
                    if b'"balloon_actual":65536' in out:
                        break
                    time.sleep(0.05)
            data = hb.read_log(log)
            deadline = time.time() + 20.0
            res = None
            while time.time() < deadline:
                data = hb.read_log(log)
                res = parse_result(data, workload)
                if res is not None:
                    break
                time.sleep(0.05)
            # wait a moment for host listener to drain the connection
            if listener is not None:
                for _ in range(30):
                    if listener.connected and listener.error is None:
                        break
                    time.sleep(0.05)
                time.sleep(0.2)
            hb.killpg(proc)
            if res is None:
                results.append({"status": "FAIL", "reason": "no RESULT line"})
                continue
            if res.get("status") != "OK":
                results.append({"status": "FAIL", "reason": str(res)})
                continue
            res["cold_host_s"] = cold_host_s
            res["booted_rss_mib"] = rss_mib
            results.append(res)
        finally:
            if listener is not None:
                listener.stop()
            shutil.rmtree(d, ignore_errors=True)
    ok = [r for r in results if r.get("status") == "OK"]
    if not ok:
        if results:
            return {"vmm": vmm, "workload": workload, "status": results[0].get("status", "FAIL"),
                    "reason": results[0].get("reason", "")}
        return {"vmm": vmm, "workload": workload, "status": "FAIL", "reason": "no runs"}
    # median by elapsed_us, plus per-run metrics
    ok.sort(key=lambda r: r.get("elapsed_us", 0))
    mid = ok[len(ok) // 2]
    out = {"vmm": vmm, "workload": workload, "status": "OK", "reps": len(ok)}
    for k in ("bytes", "elapsed_us", "ops", "events", "bs", "qd", "ncpu", "iters", "dev_bytes",
              "cpu_us", "cycles", "sum", "threads", "mb_s_guest", "cold_host_s", "booted_rss_mib", "lat_us", "first_us", "last_us"):
        if k in mid:
            out[k] = mid[k]
    if "bytes" in mid and mid.get("elapsed_us", 0) > 0:
        out["mb_s"] = mid["bytes"] / (mid["elapsed_us"] / 1e6) / (1 << 20)
    if "ops" in mid and mid.get("elapsed_us", 0) > 0:
        out["ops_s"] = mid["ops"] / (mid["elapsed_us"] / 1e6)
    if workload == "cpu" and mid.get("ncpu"):
        # throughput in unit-work ops/s: ncpu * iters / elapsed_s (wall) and per-cpu
        el = mid.get("elapsed_us", 1) / 1e6
        total = mid["ncpu"] * mid["iters"]
        out["ops_s"] = total / el if el > 0 else 0
        out["ops_per_cpu_s"] = mid["iters"] / el if el > 0 else 0
        out["guest_mb_s"] = None
    if workload == "membw":
        moved = mid.get("bytes", 0)
        el = mid.get("elapsed_us", 1) / 1e6
        out["mb_s"] = (moved / el / (1 << 20)) if el > 0 else 0
    out["elapsed_us_runs"] = [r.get("elapsed_us") for r in ok]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vmm", default="qemu,ehyp,cloud-hypervisor,firecracker")
    ap.add_argument("--workload", default="serial,blk,rng,net,pmem,p9,vsock,input")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--kernel", default=DEFAULT_KERNEL)
    ap.add_argument("--initrd", default=DEFAULT_INITRD)
    ap.add_argument("--mem-mib", type=int, default=512)
    ap.add_argument("--amount", type=int, default=0)
    ap.add_argument("--bs", type=int, default=0)
    ap.add_argument("--qd", type=int, default=0)
    ap.add_argument("--http-port", type=int, default=18090)
    ap.add_argument("--machine", default="microvm", choices=["microvm", "q35"])
    ap.add_argument("--irqchip", default="kernel", choices=["kernel", "split"],
                    help="ehyp irqchip for microvm configs (default kernel; split = qemu/CH-style)")
    ap.add_argument("--vcpus", type=int, default=1)
    ap.add_argument("--iters", type=int, default=0)
    ap.add_argument("--mb", type=int, default=0)
    ap.add_argument("--out", default=os.path.join(ROOT, "results", "dev"))
    a = ap.parse_args()
    workloads = list(WORKLOADS) if a.workload == "all" else a.workload.split(",")
    vmms = a.vmm.split(",")
    os.makedirs(a.out, exist_ok=True)
    rows = []
    for w in workloads:
        wa = A()
        wa.kernel = a.kernel
        wa.initrd = a.initrd
        wa.mem_mib = a.mem_mib
        wa.amount = a.amount or WORKLOADS[w].get("amount", 0)
        wa.bs = a.bs or WORKLOADS[w].get("bs", 0)
        wa.qd = a.qd or WORKLOADS[w].get("qd", 0)
        wa.iters = a.iters or WORKLOADS[w].get("iters", 0)
        wa.http_port = a.http_port
        wa.machine = a.machine
        wa.irqchip = a.irqchip
        wa.vcpus = a.vcpus
        wa.ncpu = WORKLOADS[w].get("ncpu") if w in WORKLOADS else None
        wa.iters = a.iters or WORKLOADS.get(w, {}).get("iters", 0)
        wa.mb = a.mb or WORKLOADS.get(w, {}).get("mb", 64)
        wa.reps_mem = WORKLOADS.get(w, {}).get("reps", 16)
        wa.threads = WORKLOADS[w].get("threads") if w in WORKLOADS else None
        for vmm in vmms:
            r = run_one(vmm, w, wa, a.reps)
            print(json.dumps(r), flush=True)
            rows.append(r)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(a.out, f"run-{stamp}.json")
    with open(path, "w") as f:
        json.dump(rows, f, indent=2)
    print("\n## device benchmark results\n")
    for w in workloads:
        print(f"### {w}\n")
        print("| vmm | status | MB/s | elapsed_us | bytes | ops/s | notes |")
        print("|---|---|---|---|---|---|---|")
        for r in rows:
            if r["workload"] != w:
                continue
            if r["status"] != "OK":
                print(f"| {r['vmm']} | {r['status']} | - | - | - | - | {r.get('reason','')} |")
                continue
            extra = ""
            if w == "input":
                extra = f" events={r.get('events')} lat_us={r.get('lat_us')}"
            print(f"| {r['vmm']} | OK | {r.get('mb_s', 0):.1f} | {r.get('elapsed_us')} | "
                  f"{r.get('bytes','-')} | {r.get('ops_s', 0):.0f} | runs={r.get('elapsed_us_runs')}{extra} |")
        print()

if __name__ == "__main__":
    main()
