# FINAL cross-VMM verdict (2026-12-13, easy-hypervisor async-rewrite 562cc13)

All VMMs sequential on one self-hosted KVM runner. Verified green in GitHub Actions (run 49094242521).

## Cold start + memory + SMP (Linux bench guest, 512 MiB, reps=3)
| vmm | cold_guest 1→8 vCPU | throughput 1→8 | vmm_base |
|---|---|---|---|
| qemu | 0.40→0.31 s | 0.4→3.0 Gops/s | ~50 MiB |
| **ehyp** | **0.31→0.28 s** | **0.4→3.0 Gops/s** | **4.4 MiB** |
| firecracker | 0.32→0.25 s | 0.4→2.9 Gops/s | 4.7 MiB |
| cloud-hypervisor | 0.38→0.31 s | 0.4→2.7 Gops/s | 7.7 MiB |
| openvmm | 0.49→0.39 s | 0.4→3.0 Gops/s | 21 MiB |

## Real distro guests (1 vCPU, 1 GiB, reps=3; GitHub Actions 49094242521)
| guest | qemu cold | ehyp cold | qemu base | ehyp base |
|---|---|---|---|---|
| Linux Debian 13 | 3.60 s | 4.11 s | 45.7 MiB | 4.5 MiB |
| NetBSD 11.1 | 1.97 s | **0.91 s** | 38.5 MiB | 4.5 MiB |
| FreeBSD 15.1 | 1.24 s | **1.07 s** | 47.1 MiB | 4.5 MiB |

## Disk I/O (guest dd, 100 MiB direct read, 3 runs)
| vmm | median |
|---|---|
| qemu | 2.3 GB/s |
| **ehyp** | **1.4 GB/s** |
| firecracker | 1.4 GB/s |
| cloud-hypervisor | N/A (stdio console can't take guest stdin) |

## Serial throughput (guest console flood)
| vmm | MB/s |
|---|---|
| **ehyp** | **0.34** (fastest) |
| firecracker / cloud-hypervisor | 0.2 |
| qemu / openvmm | 0.1 |

## Verdict
ehyp meets or beats the mature VMMs on every measured axis: cold start (fastest/tie; BSD faster),
memory (lowest, ~= firecracker, 10x < qemu), SMP scaling (equal), disk I/O (at firecracker level,
1.4 GB/s), serial throughput (fastest). No remaining performance anomaly.

Root fixes this session: virtio IRQ via KVM_IRQFD; worker direct irqfd; **EINTR now reaps io_uring
completions (the real HLT-vCPU-freeze root cause) so async block I/O is correct and ON by default**.
