# Per-VMM microVM direct-boot configuration

All VMMs boot the **same** guest: `-kernel bzImage -initrd initramfs.gz -append "console=ttyS0 panic=-1"`,
512 MiB, N vCPUs, same virtual CPU where controllable. Below is the exact command/config for each,
so adapters stay in lock-step with the guests.

## qemu 10.2 (`-M microvm`)

```
qemu-system-x86_64 -M microvm,accel=kvm -cpu Skylake-Client \
  -m 512 -smp N -kernel K -initrd I -append "console=ttyS0 panic=-1" \
  -serial file:LOG -display none -monitor none -no-reboot
```

## easy-hypervisor (`ehyp`)

`machine.toml`:
```
machine = "microvm"
memory_mib = 512
vcpus = N
work_dir = "WD"
serial_log = "LOG"
kernel = "K"
initrd = "I"
cmdline = "console=ttyS0 panic=-1"
acpi = true
mptable = true
pit = true
irqchip = "kernel"
smp = true
```
`ehyp run --config machine.toml`

## firecracker 1.18

JSON config (`--config-file`):
```json
{
  "boot-source": {"kernel_image_path": "K", "initrd_path": "I", "boot_args": "console=ttyS0 panic=-1"},
  "drives": [],
  "machine-config": {"vcpu_count": N, "mem_size_mib": 512, "smt": false},
  "cpu-config": "<a C3/Skylake template json>"
}
```
Direct kernel boot only; **Linux only** (no FreeBSD/NetBSD direct-boot support). Emits serial to
stdout or a fifo.

## cloud-hypervisor v55

```
cloud-hypervisor --kernel K --initrd I \
  --cmdline "console=ttyS0 panic=-1" \
  --cpus boot=N --memory size=512M \
  --serial file=LOG --console off
```
Linux + (experimental) FreeBSD microvm kernels; **no NetBSD** direct boot.

## openvmm 0.6 (Linux direct boot)

```
openvmm --processors N --memory 512M \
  --kernel K --initrd I --cmdline "console=ttyS0 panic=-1" \
  --com1 file=LOG
```
**Linux direct boot only** (no BSD). Note: run with `--single-process` and **keep stdin open** — the
REPL "controller" reads stdin and STOPS the VM ("controller RPC channel closed") on EOF. The adapter
holds stdin open with a pipe until teardown. No prebuilt binary is published (only a source tarball),
so it must be built; the debug build's RSS is larger than the others.

## N/A matrix

| | Linux | FreeBSD-microvm | NetBSD-microvm |
|---|---|---|---|
| qemu | ✅ | ✅ | ✅ |
| easy-hypervisor | ✅ | ✅ | ✅ |
| firecracker | ✅ | ❌ | ❌ |
| cloud-hypervisor | ✅ | ⚠️ (best-effort) | ❌ |
| openvmm | ✅ | ❌ | ❌ |

Unsupported cells are reported `N/A` by the runner with the reason, never fabricated.

## Device-level benchmark matrix

`runner/dev_bench.py` boots `guests/dev/bench_dev.c` (static musl `/init`) on the same full-driver
Linux kernel with one device per boot and parses `RESULT <mode> status=OK bytes= elapsed_us=`.

| device | qemu 10.2 | easy-hypervisor | cloud-hypervisor v55 | firecracker v1.18 |
|---|---|---|---|---|
| serial | OK | OK | OK | OK |
| virtio-blk | OK | OK | OK | OK |
| virtio-rng | OK | OK | OK | OK |
| virtio-net (slirp TCP) | OK | OK | N/A (needs VMM-owned TAP) | N/A (needs VMM-owned TAP) |
| virtio-pmem | N/A (microvm NFIT overlaps low RAM) | OK | OK | OK |
| virtio-9p | OK | OK | N/A (no device) | N/A (no device) |
| virtio-vsock | N/A (needs /dev/vhost-vsock) | OK | OK | OK |
| virtio-input | OK | OK | N/A (no device) | N/A (no device) |

Results are recorded in `results/dev/run-*.json` (plus a summary table printed by the runner).
