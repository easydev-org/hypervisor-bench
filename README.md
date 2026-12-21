# hypervisor-bench

A cross-VMM benchmark for **microVM direct-boot** (no firmware) guests, comparing:

| VMM | Version tested | Notes |
|-----|----------------|-------|
| **qemu** | 10.2 `-M microvm` | reference |
| **cloud-hypervisor** | v55 | |
| **firecracker** | v1.18 | |
| **openvmm** | 0.6 (Linux-direct) | |
| **easy-hypervisor** (`ehyp`) | async-rewrite | this project's VMM |

Guests (**direct kernel boot**, no BIOS/UEFI):

| Guest | Kernel | Status per VMM |
|-------|--------|----------------|
| **Linux** (x86_64, bzImage) | 7.x | all 5 |
| **FreeBSD** (microvm kernel) | 15.0 | qemu, CH, FC, ehyp (openvmm = Linux-only direct boot) |
| **NetBSD** (microvm kernel) | 11.1 | qemu, CH, ehyp (FC/openvmm = Linux-only) |
| *(optional)* **Unikraft / wasm3** | | best-effort |

### Measured OS support (real easyvm-microvm distro guests, 1 vCPU, boot to `login:`)

| | Linux (microvm-bzImage+ext4) | NetBSD 11.1 (netbsd-MICROVM+FFS) | FreeBSD 15.1 (freebsd-kern.bin+UFS2) |
|---|---|---|---|
| qemu | ✅ 4.1 s | ✅ 2.3 s | ✅ 2.4 s |
| ehyp | ❌ hangs at mount* | ❌ hangs at mount* | ⚠️ mounts, stalls at RSA keygen |
| firecracker | ✅ (initramfs bench guest) | ❌ Linux-only | ❌ Linux-only |
| cloud-hypervisor | ✅ (initramfs bench guest) | ❌ (not tested / Linux kernel expected) | ❌ |
| openvmm | ✅ (initramfs bench guest) | ❌ Linux-direct-boot only | ❌ |

\* ehyp boots these kernels when root is an **initramfs** (its own bench initramfs) but hangs when
root must be mounted from **virtio-blk** — see `docs/ehyp-distro-virtio-blk-defect.md`. The microvm
`acpi=on` layout is required for Linux/FreeBSD; NetBSD needs `acpi=off`. Exact cmdlines in
`docs/easyvm-microvm-artifacts.md`.

> Unsupported VMM×OS combos are **reported as N/A** (or FAIL with the reason), never silently skipped.

---

## What we measure

The benchmark is built around **one principle**: every number must be reproducible from a single
command, and every guest must be *actually executing* (not just "booted") before we measure.

### Dimensions

1. **Cold start** (`cold_start`) — reported two ways:
   - **`cold_host`** = host wall, process spawn → the readiness marker reaches the host.
   - **`cold_guest`** = the guest's OWN clock at the readiness marker. This is the fair cross-VMM
     figure: it excludes host process startup and, importantly, **serial-drain backlog** (if a VMM's
     UART drains slower than the guest produces boot output, `cold_host` is inflated even though the
     guest is already ready — `cold_guest` is not).
   - Measured at **1 / 2 / 4 / 8 vCPU**. Measured here: ehyp `cold_guest` 0.35→0.29s (flat 1→8 vCPU),
     FC 0.32→0.24s, qemu-microvm ~1.5s.

2. **SMP compute scaling** (`cpu_scale`)
   - After boot, the guest runs a **fixed, deterministic CPU-bound workload** on N worker threads
     (e.g. an integer/FP mix with a known op count) and reports elapsed time.
   - We report **throughput (ops/s)** and **scaling efficiency** = `T(1) / (N · T(N))` at
     1/2/4/8 vCPU. This exposes vCPU scheduling/serialization differences (e.g. a VMM that
     serializes vCPUs under a global lock will show efficiency ≪ 1 at 8 vCPU).
   - **CPU cycles** where available: guest reports `rdtsc` deltas (cycle-accurate, VMM-invariant)
     alongside wall time.

3. **Memory footprint** — reported as TWO numbers, because "Firecracker is ~5 MB" refers to the
   first, not the second:
   - **`vmm_overhead`** — the VMM process RSS with the VM *built but not booted* (guest RAM never
     touched; ehyp `--no-boot`). This is the figure comparable to FC's "~5 MB" claim.
   - **`booted_rss`** — whole process-group RSS after the guest boots and idles, i.e. VMM + the
     guest RAM the boot actually touched. Guest RAM is **lazy mmap**, so this does NOT scale with
     the configured memory size (measured: ehyp RSS 121→144 MiB for guest 128→1024 MiB).
   - Also `PSS` from `/proc/<pid>/smaps_rollup` where available.
   - **Measured on this host (`booted_vmm_base` = process RSS minus the guest-RAM mapping; the same
     method for every VMM): ehyp 4.4 MiB, Firecracker 4.7 MiB, cloud-hypervisor 7.8 MiB, qemu 49.6
     MiB.** So ehyp is *already* at Firecracker's memory level. Earlier "20 vs 5 MiB" numbers were a
     measurement artifact: ehyp *eagerly* copies the kernel+initrd into guest RAM when the VM is built,
     while Firecracker *defers* that copy to `InstanceStart`. Counting that boxed guest payload as "VMM
     overhead" inflated ehyp. Excluding the guest-RAM mapping makes the comparison apples-to-apples.

4. **Memory snapshot / restore** (`snapshot_restore`)
   - Snapshot a running guest, then measure:
     - **snapshot time** (freeze + write),
     - **restore-to-running time** (load + first guest instruction / readiness).
   - Where a VMM has no snapshot support (qemu-microvm/FC have partial, ehyp has in-process),
     reported as N/A or the closest supported mode.

5. **Serial / console throughput** (`serial_throughput`)
   - Guest floods the console with a fixed byte count; measure **bytes/s** and **KVM exits per
     byte** (via VMM counters where exposed). This isolates the device-model hot path.

6. **Disk IO** (`disk_io`) — *implemented; needs a rootfs guest with devtmpfs to enumerate `/dev/vda`.*
   The minimal initramfs mounts no devtmpfs, so `/dev/vda` is absent and the disk mode reports `-`
   (no device) rather than a fake number. Running it against a real disk rootfs is the next step.
   - Guest reads a fixed payload from a virtio-blk device; report **MiB/s** for sequential read
     at queue depth 1 and (where supported) depth 8.

### Fairness rules

- **Same guest image** per OS across all VMMs (identical kernel/initramfs/disk).
- **Same vCPU count, same RAM** per row.
- **Non-host CPU model** pinned where the VMM exposes it (e.g. qemu `-cpu Skylake-Client`),
  so all comparisons run the same virtual CPU.
- **N repetitions, report median + min**; outliers retained (min is the "best-case capacity",
  median is the "typical").
- Host load (`/proc/loadavg`) recorded with every run so noisy runs are identifiable.
- Every guest is disk-pristine: raw images are copy-on-write overlays; the benchmark **asserts the
  base image md5 is unchanged** after each run.

---

## Layout

```
runner/            Rust harness (spawns each VMM, times, collects)
  src/main.rs      CLI: matrix selection, per-VMM launchers, measurement
guests/            guest build scripts (Linux/FreeBSD/NetBSD initramfs/kernel)
  linux/ freebsd/ netbsd/ unikraft/
scripts/           host setup (tap, hugepages off, cpu pinning)
results/           generated CSV + parsed tables (git-ignored)
docs/              methodology, per-VMM config notes
```

## Running

```bash
# build guests once (needs kernels + busybox); see guests/*/build.sh
./runner/target/release/hb --vmm qemu,firecracker,ehyp --os linux --vcpus 1,2,4,8 --reps 5
# -> results/<date>/<vmm>-<os>-<vcpu>.json + results/summary.md
```

## CI — all 5 VMMs, one runner, sequential

`.github/workflows/benchmark.yml` runs every VMM **sequentially inside a single job** on one
self-hosted runner with `/dev/kvm` (GitHub-hosted runners have no nested KVM). The matrix dimension is
**OS only** — each OS keeps all 5 VMMs in the same job/host, so a comparison row is never split across
machines (no cross-runner CPU/RAM/kernel variance). `scripts/install-vmms.sh` fetches qemu/CH/FC,
takes ehyp from `EHYP_BIN`/`EHYP_URL`, and builds OpenVMM from its vendored tarball. Results upload as
artifacts per OS.

## Optimization findings

See [`docs/optimization-findings.md`](docs/optimization-findings.md) for the benchmark-driven perf work:
the serial-sink fix (59× fewer write syscalls), the memory-metric correction that showed ehyp is at
Firecracker's footprint, and the honest remaining gaps (disk ROOTFS, BSD microvm kernels).

## Status / honesty

This repo is measurement-first. Every table cell is backed by a JSON artifact produced by the
runner, not hand-typed. Combos a VMM can't run are marked `N/A` with the reason.

## Device-level benchmark (`runner/dev_bench.py`)

`dev_bench.py` measures individual devices (serial, virtio-blk, virtio-rng, virtio-net, virtio-pmem,
virtio-9p, virtio-vsock, virtio-input) across qemu / easy-hypervisor / Cloud Hypervisor / Firecracker
using the same static-musl bench guest (`guests/dev/bench_dev.c`) and the same full-driver Linux
kernel. Every VMM launches sequentially on the same host; numbers are guest-internal
(CLOCK_MONOTONIC, us around the transfer loop). Unsupported cells are recorded as `N/A` with a reason.

    python3 runner/dev_bench.py --workload all --reps 5 --out results/dev
