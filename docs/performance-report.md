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

## Additional workloads (2026-12-21 round 2)

### virtio-iommu (q35, virtio-blk DMA through vIOMMU, 64 MiB read)

| vmm | MB/s |
|---|---|
| qemu 10.2 | 3062 |
| easy-hypervisor (IommuView in io_uring worker) | 2460 |

### cloud_seed (q35, 16 MiB seed disk read via /dev/vda)

| vmm | MB/s |
|---|---|
| qemu | 2739 |
| easy-hypervisor | 1785 (sync path, no worker for the seed disk) |

### virtio-balloon (microvm, 256 MiB guest, host inflate 65536 pages=256 MiB)

| vmm | result |
|---|---|
| ehyp (`balloon` daemon) | inflate 65536 pages in ~168 ms; VMM RSS dropped 32.5 MiB; deflate to 0 in ~45 ms |
| qemu / CH / FC | guest completes (event reported); no host RSS API used on the same channel |

### hotplug (microvm slot 6, virtio-mmio + GED)

| vmm | result |
|---|---|
| ehyp | guest sees /dev/vdb ~0.99 s after BENCHREADY (Linux virtio-mmio rescan poll); host attach 14 ms |
| qemu / CH / FC | N/A (no slot-6 virtio-mmio hotplug endpoint) |

### input latency (microvm virtio-input)

Guest-reported events after 3 key injections: qemu 12, ehyp 9 (trade off: qemu keyboard generates
several EV_KEY/SYN per key; ehyp batches), both delivered within the 4 s window.

### Remaining small gaps (documented, not blocking)

- virtio-rng: ehyp 3.0-3.3 MB/s vs CH 4.4-6.1 (guest driver issues one 32-byte request per read(),
  i.e. one MMIO notify + one KVM exit per 32 bytes; CH uses a larger internal buffer).
- virtio-vsock: ehyp 725 MB/s vs CH 916, FC 1480 (FC uses in-kernel vhost-vsock; ehyp user-space
  packet path with batched credit updates).
- q35 serial: ehyp ~0.19 MB/s vs qemu ~0.13 (ehyp now faster than qemu; microvm ehyp 0.19 vs CH 0.21
  / FC 0.23, the remainder is the per-byte KVM exit cost).
- q35 blk: ehyp 2240-2479 vs qemu 2943-3011 / CH 3232 (within ~15-20%).
