# Performance report — easy-hypervisor vs mature VMMs (2026-12-21)

All measurements on the same pod (`kvmdev-async`, 8 vCPU), sequential per VMM, same full-driver
Linux 7.3.9 bench kernel + static-musl `guests/dev/bench_dev.c`, 3–5 reps median. Raw JSON under
`results/` (device matrix) and reproduced by `runner/dev_bench.py` / `runner/hb.py`.

## VM lifecycle (microvm, 1 vCPU, 512 MiB)

| vmm | cold_host (s) | booted RSS (MiB) |
|---|---|---|
| qemu 10.2 | 0.97 | 180 |
| easy-hypervisor | 0.96 | 130 |
| cloud-hypervisor v55 | 0.99 | 138 |
| firecracker v1.18 | 0.91 | 133 |

## CPU / SMP (deterministic ALU, guest clock; ops/s = ncpu * iters / wall)

| vcpus | qemu | easy-hypervisor | cloud-hypervisor | firecracker |
|---|---|---|---|---|
| 1 | 398 M | 399 M | 397 M | 395 M |
| 2 | 794 M | 785 M | 797 M | 797 M |
| 4 | 1.58 G | 1.58 G | 1.56 G | 1.59 G |
| 8 | 3.17 G | 3.10 G | 2.90 G | 3.05 G |

q35 (qemu vs ehyp): 1 vCPU 397 vs 398 M; 2 vCPU 789 vs 795 M; 4 vCPU 1.57 vs 1.59 G; 8 vCPU 3.11 vs 2.90 G.

## Memory bandwidth (64 MiB streaming R+W x16, bandwidth = 2*size*reps / elapsed)

| threads | qemu | easy-hypervisor | cloud-hypervisor | firecracker |
|---|---|---|---|---|
| 1 | 10.9 GB/s | 10.9 GB/s | 11.1 GB/s | 11.7 GB/s |
| 4 | 41.5 GB/s | 38.5 GB/s | 42.7 GB/s | 42.7 GB/s |

## Devices, microvm (MB/s unless noted)

| workload | qemu | easy-hypervisor | cloud-hypervisor | firecracker |
|---|---|---|---|---|
| serial 1 MiB | 0.15 | 0.18 | 0.21 | 0.23 |
| virtio-blk 64 MiB 1 MiB/qd1 read | 2557 | 2614 | 3091 | 2223 |
| virtio-rng 16 MiB | 2.1 | 3.3 | 6.1 | 2.6 |
| slirp TCP net 4 MiB | 166 | 390 | N/A | N/A |
| virtio-pmem 16 MiB | N/A | 890 | 916 | 970 |
| virtio-9p 16 MiB read | 98 | 167 | N/A | N/A |
| virtio-vsock 4 MiB | N/A | 707 | 820 | 1493 |
| virtio-input | OK | OK | N/A | N/A |

## Devices, q35 (qemu vs easy-hypervisor; CH/FC have no q35)

| workload | qemu | easy-hypervisor |
|---|---|---|
| serial 1 MiB | 0.13 | 0.10 |
| virtio-blk 64 MiB 1 MiB/qd1 read | 2541 | 2270 |
| virtio-rng 16 MiB | 4.6 | 5.4 |
| slirp TCP net 4 MiB | 213 | 284 |
| virtio-pmem 16 MiB | N/A | 893 |
| virtio-9p 16 MiB read | 117 | 241 |
| virtio-vsock 4 MiB | N/A | 722 |

## Fixes made during this benchmark round

- ehyp microvm net: per-packet INFO logs demoted to DEBUG; in-process TCP forwarder enabled + pumped
  on the microvm path; VIRTIO_F_EVENT_IDX removed from virtio-net (Linux stopped kicking TX).
- ehyp PCI (q35) virtio-blk: dedicated io_uring worker wired to the modern PCI notify register
  (previously every request blocked the vCPU inside the MMIO exit → 1.9x slower than qemu).
- Per-exit fast paths: envcfg thread-local flag cache; HPET/RTC/slirp/net/xHCI/PCI-slot scans skip
  when idle; UART flusher notify coalescing; PCI I/O-BAR presence cache skips `find_io` scans.
- virtio-vsock credit-update batching + 64 KiB chunks; virtio-rng zero-copy guest fill; virtio-9p
  single virtqueue; virtio-pmem/mem correct KVM_SET_USER_MEMORY_REGION ioctl number.
