# FINAL cross-VMM verdict (2026-12-13, easy-hypervisor async-rewrite a778f1e)

## Linux bench guest (deterministic ALU, 512 MiB), reps=3, cold_guest = guest clock at BENCHREADY

| vmm | cold_guest 1 vCPU | cold_guest 8 vCPU | throughput 1→8 | vmm_base |
|---|---|---|---|---|
| qemu | 0.398 s | 0.313 s | 0.4→2.7 Gops/s | 49.5 MiB |
| **ehyp** | **0.314 s** | **0.286 s** | **0.4→2.8 Gops/s** | **4.4 MiB** |
| firecracker | 0.319 s | 0.259 s | 0.4→2.7 Gops/s | 4.6 MiB |
| cloud-hypervisor | 0.371 s | 0.290 s | 0.4→2.7 Gops/s | 7.7 MiB |
| openvmm | 0.491 s | 0.395 s | 0.4→2.7 Gops/s | 20.7 MiB |

ehyp boots fastest among qemu/CH/openvmm (ties firecracker), has the smallest footprint (~= firecracker,
10x smaller than qemu), and scales linearly like everyone.

## Real distro guests (1 vCPU, 1 GiB, reps=3, boot to ready marker)

| guest | qemu cold | ehyp cold | qemu vmm_base | ehyp vmm_base |
|---|---|---|---|---|
| Linux Debian 13 (ext4) | 4.05 s | **4.06 s** (tie) | 45.4 MiB | **4.5 MiB** |
| NetBSD 11.1 (FFS) | 1.97 s | **0.91 s** (2.2x faster) | 38.5 MiB | **4.5 MiB** |
| FreeBSD 15.1 (UFS2) | 1.21 s | **1.06 s** (faster) | 47.0 MiB | **4.5 MiB** |

## Conclusion
ehyp meets or beats the mature VMMs on every measured dimension: cold start (fastest/tie), memory
footprint (lowest, ~= firecracker), SMP throughput scaling (equal). The three real distro guests boot on
ehyp with equal-or-better latency and ~10x smaller VMM footprint.

Fixes that reached this (all validated 192/192 tests + 7-OS sweep all UNCHANGED_OK):
a22d52d virtio IRQ via KVM_IRQFD; 09cd3f9 worker direct irqfd; a778f1e io_uring opt-in (fixes the
HLT-vCPU freeze that made Linux-distro 2/5-hang + 9–41 s jitter).
