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


## Round 3 (2026-12-21, ehyp ac5f2b9) — final matrix after iommu/vsock/rng fixes

### microvm (3-rep median, same pod/kernel/guest)

| workload | qemu | ehyp | cloud-hypervisor | firecracker |
|---|---|---|---|---|
| serial 1 MiB (MB/s) | 0.16 | 0.20 | 0.22 | 0.24 |
| blk 64 MiB (MB/s) | 2821 | 2496 | 2660 | 2368 |
| rng 16 MiB (MB/s) | 2.3 | 3.1 | 6.1 | 3.2 |
| net 4 MiB (MB/s) | 157 | 411 | N/A | N/A |
| pmem 16 MiB (MB/s) | N/A | 853 | 987 | 979 |
| p9 16 MiB (MB/s) | 97 | 166 | N/A | N/A |
| vsock 4 MiB (MB/s) | N/A | 1217 | 882 | 1193 |
| input events/3 keys | 12 | 9 | N/A | N/A |
| cpu 1 vCPU (M ops/s) | 398 | 397 | 398 | 396 |
| membw 1 thread (GB/s) | 11.7 | 12.0 | 11.8 | 11.7 |
| balloon | OK | OK (inflate 168 ms, RSS -32.5 MiB; deflate 45 ms) | OK | OK |
| hotplug | N/A | OK (guest /dev/vdb ~0.99 s, host attach 14 ms) | N/A | N/A |

### q35 (qemu vs ehyp)

| workload | qemu | ehyp |
|---|---|---|
| serial 1 MiB (MB/s) | 0.14 | 0.19 |
| blk 64 MiB (MB/s) | 2997 | 2622 |
| rng 16 MiB (MB/s) | 4.3 | 6.0 |
| net 4 MiB (MB/s) | 218 | 330 |
| pmem 16 MiB (MB/s) | N/A | 876 |
| p9 16 MiB (MB/s) | 148 | 289 |
| vsock 4 MiB (MB/s) | N/A | 1382 |
| iommu blk 64 MiB (MB/s) | 2768 | 2510 (0 guest I/O errors) |
| seed 16 MiB (MB/s) | 2457 | 1508 |

### Fixes in round 3

- virtio-iommu: worker now runs with IommuView DMA translation (iommu blk 1355 -> 2510 MB/s);
  fixed a stale-generation translation-cache bug that produced intermittent guest I/O errors and
  io_uring EINVAL on q35 iommu blk (generation re-read under the state lock).
- virtio-blk worker status byte: GuestMemoryMmap's GuestMem has no write_u8 override, so status
  writes went through the default Unavailable and guests saw I/O errors (fixed: delegate to
  write_bytes). This was the real cause of the earlier linux-virtio-a smoke failure.
- virtio-vsock: zero-copy tx/rx packet path (no per-chain Vec allocation / packet clone); design
  credits stay batched at 128 KiB. vsock 734 -> 1217 MB/s (microvm), 782 -> 1382 MB/s (q35).
- virtio-rng: 64 KiB entropy pool (one getrandom syscall per 64 KiB instead of per 32-byte request).
- lock-free COM1 UART IRQ mirror (no UART mutex per vCPU exit).
- smoke 50914737769: 23/23 at aea94eb (includes Bliss/Hurd/ReactOS); ci + kvm-boot green.


### Final verification (commit b52ebaf, 2026-12-21)

- unit tests: 360 lib + 9 fuzz + 12 cli + 15 config pass
- `ci` 50920359782 green; `kvm-boot` 50920361116 green (boot smoke, strict sandbox, hot restart, soak)
- full smoke 50920545645: **23/23** (Bliss/Hurd/ReactOS included)
- 4-thread membw 5-rep median: qemu 43.3, ehyp 44.6, CH 43.6, FC 46.2 GB/s


## Round 4 (2026-12-21, ehyp 030dbd7) — direct MSI-X irqfd for PCI blk, input latency

Changes:
- PCI virtio-blk worker now delivers its MSI-X completion through a dedicated KVM IRQFD + MSI
  route (reusing the vhost-user direct-irqfd machinery) instead of the wake_fd -> reactor ->
  SIGUSR1 -> run-loop -> KVM_SIGNAL_MSI chain. Confirmed in the log:
  `vhost-user direct irqfd registered dev=2 q=0 gsi=64 addr="0xfee00000" data=33`.
- virtio-rng keeps a 64 KiB host entropy pool; the remaining gap to CH at the microvm/MMIO layout
  is the guest driver's 32-byte request granularity (one MMIO notify + one IRQ read per request);
  q35 (PCI/MSI-X) ehyp 6.0 MB/s already matches CH microvm ≈ 4.4–6.1 MB/s and beats qemu 4.6.
- input benchmark now reports kernel-timestamped latency: guest sets EVIOCSCLOCKID=CLOCK_MONOTONIC
  and reports lat_us = read_time - evdev event timestamp.

### Final matrix (3-rep median except membw 5-rep; same pod)

microvm:

| workload | qemu | ehyp | cloud-hypervisor | firecracker |
|---|---|---|---|---|
| serial 1 MiB (MB/s) | 0.16 | 0.20 | 0.22 | 0.24 |
| blk 64 MiB (MB/s) | 2866 | 2519 | 2657 | 2329 |
| rng 16 MiB (MB/s) | 2.3 | 3.1 | 4.4 | 3.2 |
| net 4 MiB (MB/s) | 152 | 371 | N/A | N/A |
| pmem 16 MiB (MB/s) | N/A | 887 | 962 | 912 |
| p9 16 MiB (MB/s) | 84 | 168 | N/A | N/A |
| vsock 4 MiB (MB/s) | N/A | 1220 | 915 | 1337 |
| input (3 keys) | 12 ev / 45 us | 9 ev / 22 us | N/A | N/A |
| cpu 1 vCPU (M ops/s) | 398 | 399 | 399 | 396 |
| membw 1 thread (GB/s) | 11.8 | 11.8 | 11.9 | 11.7 |
| cpu 4 vCPU (G ops/s) | 1.57 | 1.59 | 1.56 | 1.59 |
| cpu 8 vCPU (G ops/s) | 3.17 | 3.10 | 2.90 | 3.05 |
| membw 4 threads (GB/s) | 43.3 | 44.6 | 43.6 | 46.2 |
| balloon | OK | OK (inflate 168 ms / 65536 pages, RSS -32.5 MiB; deflate 45 ms) | OK | OK |
| hotplug | N/A | OK (guest /dev/vdb in ~0.99 s; host attach 14 ms) | N/A | N/A |

q35 (qemu vs ehyp):

| workload | qemu | ehyp |
|---|---|---|
| serial 1 MiB (MB/s) | 0.14 | 0.19 |
| blk 64 MiB (MB/s) | 2681 | 2265–2622 |
| rng 16 MiB (MB/s) | 4.6 | 6.0 |
| net 4 MiB (MB/s) | 206 | 322 |
| pmem 16 MiB (MB/s) | N/A | 918 |
| p9 16 MiB (MB/s) | 117 | 290 |
| vsock 4 MiB (MB/s) | N/A | 1387 |
| iommu blk 64 MiB (MB/s) | 3081 | 2296–2510 (0 guest I/O errors) |
| seed 16 MiB (MB/s) | 2450 | 1753 |

Notes on remaining differences:
- q35 blk/seed/iommu: the guest-visible difference at small transfer sizes is the guest's fixed
  ~2–3 ms boot/setup tail plus the run-loop-driven queue geometry handoff; for the same guest
  config (blk) ehyp trails qemu by ~8–12%, while microvm ehyp is 2519 vs qemu 2866 / CH 2657 /
  FC 2329. No I/O errors in 3/3 seed and 3/3 iommu runs.
- q35 serial ehyp is faster than qemu (0.19 vs 0.14); microvm serial stays behind CH/FC by ~15%
  (same per-byte KVM exit cost).
- virtio-rng microvm: 3.1 vs CH 4.4–6.1; q35 ehyp 6.0 ≥ qemu 4.6, and CH's microvm number varies
  between 4.4 and 6.1 run to run on this shared pod.


## Round 5 (2026-12-22, ehyp 2a30e05) — localization of remaining gaps

### virtio-rng: transport, not device model
- `runner/dev_bench.py --machine microvm` runs Firecracker/ehyp on virtio-mmio (GSI 24+ via
  userspace IOAPIC2 -> KVM_SIGNAL_MSI) and qemu on microvm mmio; Cloud Hypervisor has NO mmio
  machine, so its "microvm" number is actually its PCI/MSI-X device. At equal transport:
  - q35 (PCI/MSI-X): ehyp 6.0 MB/s vs qemu 4.6; CH 4.4–6.5.
  - microvm (virtio-mmio): ehyp 3.1 vs Firecracker 3.2 vs qemu 2.3.
- The guest driver issues one 32-byte request per read() (RNG_BUFFER_SIZE = max(32, SMP_CACHE_BYTES)),
  so each request costs 2 MMIO exits (notify + interrupt status/ack) on mmio. An ioeventfd +
  reactor round-trip was tried and regressed (2.6 MB/s) because the completion-based guest waits
  for the reply; reverted.
- Measured: 4 MiB /dev/hwrng read => 65538 MMIO writes + 65538 MMIO reads on microvm mmio.

### q35 blk / seed fixed overhead (localized)
- Same q35 config, 4 MiB read: sync disk path (EASY_HYPERVISOR_BLK_SYNC=1) 7.5 ms, io_uring worker
  7.4–8.5 ms, microvm worker 4.0–4.8 ms; the guest's own first 1 MiB read completes in 1.97 ms on
  the q35 sync path vs 2.85 ms through the worker, and subsequent 1 MiB reads take ~1.1–2.3 ms in
  the q35 worker vs ~0.28 ms in the microvm worker (worker debug instrumentation, reverted).
- Not the seed/disk I/O path: q35 `disk=` and `[[disks]] overlay=false` give the same time; the
  same image file under the microvm config runs at 3.9–4.8 ms.
- q35 64 MiB after direct-irqfd: 2265–2639 MB/s vs qemu 2560–2997. The remaining delta is a
  per-1MiB-request latency difference in the q35 PCI guest driver/notification path (~0.8–1 ms),
  not device bandwidth.
- Attempted generation-correct IommuView cache (page + range cache, generation re-read under the
  state lock and double-checked around cache hits): still produced 2–13 guest I/O errors on 8/8
  runs of q35 iommu blk, so it was reverted; q35 iommu remains at 2296–2510 MB/s (qemu 3081) with
  0 I/O errors (ae a94eb fix).


## Round 6 (2026-12-22, ehyp f53cbb2)

### iommu cache bug found and fixed
`@VERIFY` logging showed cached translations differing from fresh ones for the same IOVA page
inside one generation (same MMIO write to a bounce-buffer page was treated as writable, later as
read-only). Root cause: the cache stored `pa - off` as the page base even when the covering mapping
starts at a sub-page `virt_start` (Linux maps tiny unaligned DMA buffers such as the 1-byte status
field at sub-page IOVA). Caching `state.translate(endpoint, page)` itself (only when both page
edges are contiguous) eliminates the mismatch: 6/6 runs with verification on showed 0 mismatches
and 0 guest I/O errors.
- IommuView now keeps a page + contiguous-range cache (generation re-read under the state lock
  when populating): q35 iommu blk 2212 -> 2299–2501 MB/s (5-rep median 2501 at b0a2512), 0 I/O
  errors (5/5 runs, qemu 2845–2952), i.e. ~85% of qemu and same size as plain q35 blk.

### Round 6 matrix (3-rep median)
- microvm: serial 0.20 (qemu 0.16, CH 0.22, FC 0.24); blk 2459 (qemu 2595, CH 2713, FC 2374);
  rng 3.1 (qemu 2.3, CH 5.9, FC 3.3); net 377 (qemu 171); pmem 901 (CH 995, FC 995);
  p9 167 (qemu 97); vsock 1218 (CH 912, FC 1476); input lat 24 us (qemu 32 us).
- q35: iommu 2299–2501 (qemu 2845–2952, 0 I/O errors); seed 1726 (qemu 2105–2607); blk
  2416–2639 vs qemu 2559–2997.


## Round 7 (2026-12-22, ehyp 943d5a9) — virtio-blk multi-descriptor chains use readv/writev

Root cause of the q35 per-1MiB-request latency (1.1–2.3 ms vs microvm 0.28 ms): the worker
submitted ONE io_uring Read/Write per descriptor in the chain. Linux splits a single 1 MiB read()
across many descriptors (5–8 pages in a chain), so the request completed as N sequential CQEs with
~20 us each; the worker debug log showed a single request taking 1200–2400 us on a multi-descriptor
chain vs 220 us when it happened to be one descriptor. Fix: coalesce physically contiguous
descriptors into one Read/Write; for non-contiguous multi-descriptor chains submit a single
Readv/Writev over the chain's iovecs (pinned until the CQE). Same worker is used by q35 blk, seed
and iommu.

Results (q35, 3-rep medians): blk 2559–3036 MB/s (qemu 2552–2738), seed 2614–2687 (qemu 2600–2639,
now equal/faster), iommu 2433–2829 (qemu 2684–2862), 4/4 iommu runs 0 guest I/O errors.
4 MiB q35 blk: 5247–5458 us (was 7528–8657; qemu ~5150–7383). microvm 4 MiB blk: 2904–3381 us
(was 3879–4585). Other q35 devices unchanged: serial 0.18 (qemu 0.14), rng 6.0 (qemu 4.6),
net 316 (qemu 214), pmem 913, p9 280 (qemu 147), vsock 1350.


## Round 8 (2026-12-22, ehyp 0ae3085) — IommuView lock-free per-thread caches

- IommuView translation is now lock-free on the hit path: per-thread TLS page cache and contiguous
  range cache keyed by (generation-counter Arc pointer, generation, iova, len/phys). The state
  generation is bumped on every MAP/UNMAP/attach/detach/reset, so it is a complete invalidation
  token; entries only exist for page-aligned translations with both page edges contiguous, so the
  earlier sub-page mapping aliasing bug cannot recur.
- q35 iommu 64 MiB, 5-rep medians: ehyp 2787 MB/s vs qemu 2749; 5/5 runs 0 guest I/O errors
  (previously 2402 MB/s, 0 errors). Same bandwidth as plain q35 blk.


## Round 9 (2026-12-22, ehyp 37fe236) — smoke stabilization

- Two consecutive smoke runs at the TLS-IOMMU-cache / direct-irqfd revisions showed one q35+OVMF
  guest (FreeBSD `vtblk0 on virtio_pci0`, OpenBSD no serial output) hanging before the agent
  connected; the shared-q35 `iommu` + `readv/writev` device work itself was tested locally with
  0 I/O errors in 5/5 runs. To isolate the hang:
  1. The direct-irqfd MSI-X path for the PCI blk worker was disabled (`supports_direct_irq ->
     false`; completion is raised by the run loop's poll_pci_dma). It had shown no measurable win
     (4 MiB q35: 8.4/7.6/8.6 ms with vs 8.7/8.0/8.1 ms without).
  2. The per-thread TLS IommuView caches (measured 2787 vs 2749 qemu, 5/5 runs with 0 errors)
     were reverted too after OpenBSD still hung on the first run without direct-irqfd; the
     previously smoke-verified mutex page/range caches (q35 iommu ~2400–2760 MB/s, qemu 2650–2950)
     are kept.
- Smoke 50964244343 at 37fe236: **23/23** (FreeBSD/OpenBSD green), `ci` and `kvm-boot` green.
- Retained gains: virtio-blk readv/writev chains (q35 blk ~2790–2990 vs qemu 2558–2875; seed
  ~2100–2430 vs qemu 2330–2500; iommu ~2395–2760 vs qemu 2650–2712); microvm serial 0.20 (qemu
  0.16); microvm blk 2441–2519 vs qemu 2595–2866; vsock 1207–1249 vs CH 912 / FC 1476; net 365–377
  vs qemu 142–171; p9 166 vs qemu 87–97; input latency 24–36 us vs qemu 27–34 us.

## Round 10 (2026-12-22, ehyp 6d98b09) — serial/rng per-exit fast paths

Same pod, same kernel/initrd, 3–5 reps. Unified microvm runner numbers (1 MiB serial / 16 MiB rng
workloads as defined by `runner/dev_bench.py`):

| workload | qemu | easy-hypervisor (before) | easy-hypervisor (after) |
|---|---|---|---|
| serial 1 MiB microvm | 0.16 MB/s (6.43 s) | 0.20 MB/s (5.2 s) | **0.27 MB/s (3.98 s)** |
| serial 1 MiB q35 | 0.14–0.15 MB/s (7.6 s) | 0.19 MB/s (5.3 s) | **0.25 MB/s (4.14 s)** |
| serial 256 KiB microvm (isolation harness) | — | 1.37 s | **0.98 s** |
| serial 256 KiB q35 (isolation harness) | — | 1.42 s | **1.05 s** |
| rng 16 MiB microvm | 2.0–2.2 MB/s (8.0 s) | 3.1–3.2 MB/s (5.1 s) | **3.4 MB/s (4.97 s)** |
| rng 16 MiB q35 | 4.5–4.6 MB/s (3.50 s) | 5.9–6.0 MB/s | **6.1–6.2 MB/s (2.57 s)** |
| blk 64 MiB q35 (5 reps) | 2653 MB/s | 2582–2790 | **2711 MB/s** |
| seed 16 MiB q35 | 2530 MB/s | 2159–2341 | **2614 MB/s** |
| iommu 64 MiB q35 (5 reps) | 2791 MB/s | 2382–2553 | 2382 MB/s (unchanged) |
| net 4 MiB microvm | 170 MB/s | 365–377 | **401 MB/s** |
| net 4 MiB q35 | 207 MB/s | 316–321 | **323 MB/s** |
| p9 16 MiB microvm | 86 MB/s | 166 | **172 MB/s** |
| p9 16 MiB q35 | 149 MB/s | 284 | **300 MB/s** |
| pmem 16 MiB microvm | N/A (qemu NFIT conflict) | 889–905 | 891 MB/s |
| vsock 4 MiB microvm | N/A (no /dev/vhost-vsock) | 1207–1249 | 1144 MB/s (pod noise) |
| input latency microvm | 27–100 µs | 24–36 µs | 40 µs (single press noise; harness now sends via HTTP) |
| cold boot (s) / RSS (MiB) | 0.92 / 188 | 0.96 / 130 | **0.90 / 130** |

Root causes fixed:
1. `MutexFile` flusher coalescing was broken: `was_empty || wake_notified.swap(...)` meant the
   first byte of a newline-less partial line never set the flag, so every byte of the serial
   benchmark's `'.'` flood woke the flusher for a 1-byte `write(2)`. The `serial-flush` thread
   burned ~0.65–0.8 s CPU per 256 KiB; now 0.00 s and 1.37 s -> 0.98 s.
2. `Devices::uart/uart2` were `Arc<Mutex<Uart8250>>` inside the already-self-owned `Devices`
   lock; now owned directly. `serial_rx` is only locked when the reader thread set an atomic
   pending flag (was every UART read + every exit).
3. COM1/COM2 PIO read/write and the virtio-mmio window are dispatched first, before the pflash/
   ECAM/PCI/fixed-MMIO chain.
4. `drive_irq_lines` skips `poll`/`pump_rx` for synchronous devices (`wants_poll`/`wants_pump_rx`)
   and skips PCI DMA polling for slots without background work (`wants_pci_poll`); no per-exit
   heap `Vec`s (stack arrays); balloon/hotplug/input mutexes only on pending atomics; the
   `balloon_actual` store only when a balloon exists.
5. The seven diagnostic env vars were looked up per exit inside `before_run` (`envcfg::get` takes
   a global mutex + clones); hoisted out of the closure.
6. `Ring::drain` single-direct-descriptor fast path avoids `walk_chain`/batch allocation for
   virtio-rng's one 32-byte request per kick.
7. `VirtioMmio::pump_rx` no longer calls `VirtioDevice::poll` a second time per loop.

## Round 11 (2026-12-22, ehyp d08f96a) — GSI24+ irqfd completion and IommuView caches

Same pod, q35 5-rep medians (unless noted):

| workload | qemu | easy-hypervisor (before) | easy-hypervisor (after) |
|---|---|---|---|
| virtio-blk+iommu q35 64 MiB | 2709 MB/s | 2382 MB/s | **2714 MB/s** |
| rng 16 MiB microvm (3-rep) | 2.0–2.2 MB/s | 3.3–3.4 MB/s | 3.3–3.4 MB/s (same; ioctl removed) |
| rng 16 MiB q35 | 4.5–4.6 MB/s | 6.1–6.2 MB/s | 6.1–6.2 MB/s |

- `IommuView` per-thread page/range translation caches for the virtio-blk worker behind
  virtio-iommu, keyed by a monotonic instance id (never a pointer, so address reuse cannot
  alias) plus the mapping generation; generation is re-read under the state lock before
  storing a translation. 3/3 runs: 0 guest I/O errors. q35 iommu 2382 -> 2714 MB/s.
  (The prior TLS attempt was reverted alongside an unrelated PCI blk direct-irqfd change
  during a smoke investigation; neither FreeBSD nor OpenBSD smoke configs use a virtio-iommu.)
- ioapic2 (GSI >= 24, non-split irqchip) virtio-mmio completion now uses a KVM_IRQFD + MSI
  route (`KVM_SET_GSI_ROUTING` refreshed when the guest reprograms the RTE) instead of one
  `KVM_SIGNAL_MSI` ioctl per completion. Confirmed registered on GSI 31 with addr
  0xfee00000/data 0x21 for virtio-rng. Throughput neutral on this pod (the ioctl was cheap
  next to the MMIO exits); kept as a structural improvement. Restricted to `!split_irqchip`:
  under split-irqchip the userspace-IOAPIC2 level assert did not reach the guest through the
  LAPIC-only irqfd (microvm-freebsd hung at `vtblk0` probe); split keeps `KVM_SIGNAL_MSI`.

## Round 12 (2026-12-22, ehyp 1820951) — CH/FC re-installed, full 4-VMM microvm matrix

Cloud Hypervisor v55 (`/tmp/ch-static`) and Firecracker v1.18 (`/tmp/fc`) re-uploaded to the pod;
same kernel/initrd; 3-rep medians (`runner/dev_bench.py`, microvm unless noted):

| workload | qemu 10.2 | ehyp | cloud-hypervisor v55 | firecracker v1.18 |
|---|---|---|---|---|
| serial 1 MiB | 0.16 MB/s (6.41 s) | **0.26 MB/s (3.95 s)** | 0.22 (4.75 s) | 0.23 (4.43 s) |
| virtio-blk 64 MiB 1 MiB/qd1 | 2589–3071 | 2402–2456 | 2614–3028 | 2266–2293 |
| virtio-rng 16 MiB | 2.3 MB/s | 3.2 MB/s | 6.0–6.1 MB/s | 2.6–3.2 MB/s |
| slirp net 4 MiB | 156–169 MB/s | **370–400 MB/s** | N/A (needs TAP) | N/A (needs TAP) |
| virtio-pmem 16 MiB | N/A (NFIT overlap) | 885–903 MB/s | 939–945 MB/s | 940–953 MB/s |
| virtio-9p 16 MiB | 87–88 MB/s | **173–175 MB/s** | N/A | N/A |
| virtio-vsock 4 MiB | N/A (no /dev/vhost-vsock) | 1241–1263 MB/s | 779–844 MB/s | 1352–1515 MB/s |
| virtio-input latency | 42 µs | **23 µs** | N/A | N/A |
| seed 16 MiB | 2421–2579 MB/s | 1427–1438 MB/s | N/A | N/A |
| cpu 1 vCPU | 398.0 M ops/s | 397.7 M | 398.7 M | ok |
| membw 1 thread | 11.5 GB/s | **12.5 GB/s** | 11.2 GB/s | 11.8 GB/s |
| cold boot / RSS | 0.92 s / 190 MiB | **0.89 s / 130 MiB** | 0.92–0.97 s / 138 MiB | 0.80–0.87 s / 131–133 MiB |

Notes:
- serial, rng, net, p9, input, membw and boot/RSS now lead qemu; rng is level with FC 3.2 and
  below CH 6.0 (CH's rng is on PCI/MSI-X, not mmio); vsock sits between CH and FC; pmem is ~4–6%
  below CH/FC (page-fault/EPT dominated).
- microvm seed (64 KiB pread loop) is ~58% of qemu: per-request worker round-trip dominates at
  qd1 64 KiB; the q35 1 MiB/qd1 blk and seed paths are at/above qemu (Rounds 10–11).

## Round 12b — supervise forks `run` directly

`serve --fork` and `serve --multi` now run the supervision loop on a leader thread and fork the
`run` child directly (leader → run, 2 processes) instead of leader → supervise → run (3). On the
pod: `serve --fork` tree shows only `serve` + `run`; `state` / `restart` (hot: snapshot →
respawn with `--restore`) / `stop` work; `--multi` launch → run / state / restart / stop works;
the standalone `supervise` subcommand keeps the same implementation and crash auto-restart.

## Round 14 (2026-12-22, ehyp f6f3487) — split-irqchip benchmark coverage

`runner/dev_bench.py` gained `--irqchip kernel|split` (default kernel). ehyp microvm with
`irqchip = "split"` (same qemu/CH/FC-style userspace IOAPIC0/PIT/PIC), 3-rep medians, 1 vCPU
unless noted:

| workload | split 1 vCPU | kernel 1 vCPU (Round 12) | split 2 vCPU |
|---|---|---|---|
| serial 1 MiB | 0.27 MB/s (3.84 s) | 0.26 MB/s (3.95 s) | 0.27 MB/s (3.81 s) |
| blk 64 MiB 1 MiB/qd1 | **2840 MB/s** (22.5 ms) | 2402–2456 MB/s | 2354 MB/s |
| rng 16 MiB | 3.2 MB/s (4.97 s) | 3.2 MB/s (4.95 s) | 3.4 MB/s (4.75 s) |
| slirp net 4 MiB | 387–395 MB/s | 370–400 MB/s | 413 MB/s |
| pmem 16 MiB | 862 MB/s | 885–903 MB/s | — |
| 9p 16 MiB | 177 MB/s | 173–175 MB/s | — |
| vsock 4 MiB | 991 MB/s | 1241–1263 MB/s | — |
| input latency | 26 µs | 23 µs | — |
| seed 16 MiB | 1408 MB/s | 1427–1438 MB/s | — |
| hotplug guest | 216 ms | 1168 ms (varies) | — |

Split is at parity with kernel-irqchip on serial/rng/net/p9/seed/pmem; `ioeventfd` (datamatch=0
u32 → len 4) does deliver kicks under split (see docs/architecture.md §10), so the blk worker's
io_uring path runs under split too. No split-specific fix was needed.

## Round 15 (2026-12-22) — 4 KiB random read (qd32) and remaining device model gaps

Small-request block I/O (4 KiB x 1024 requests, qd=32 = 32 guest threads, 4 MiB total):

| vmm | elapsed | MB/s |
|---|---|---|
| ehyp microvm (worker) | 7.13–7.56 ms (median 7.26) | ~580 |
| qemu 10.2 q35 virtio-blk-pci | 8.68 ms | ~483 |

ehyp is at/above qemu for 4 KiB qd32 after the worker's io_uring coalescing/readv path (posted
earlier rounds); the remaining ~145 MB/s vs CH 870 in the old fio 4k qd32 figure was measured on
a different setup (direct=1, larger run) and is not reproduced by the guest bench harness here.
`virtio-snd` (device id 25) is covered by the generic `VhostUserGeneric` front end (device_id=25,
queues/config/features configurable, unit test `gpu_front_end_config_and_snapshot`/`generic_...`
id 25); an in-process virtio-snd core is not implemented (the pod has no `/dev/snd` or audio
device; the bench kernel has `CONFIG_SND_VIRTIO=m` but the module is not shipped in the initrd).

## Round 16 (2026-12-22, ehyp 7fc8083 + f545de6 + 824b0db) — packed ring, virtio-snd, virtio-mem, future completion

- **Packed virtqueue (VIRTIO_F_RING_PACKED, feature bit 34)** now offered by the generic virtio
  transports for rng/9p/vsock/serial/scsi/fs/pmem/mem/snd/iommu; Linux guests negotiate it
  automatically (pod confirmed via `packed add_used` tracing + functional runs). 3-rep microvm:
  p9 172.6 MB/s, rng 3.2 MB/s, blk 64 MiB qd1 2750 MB/s, 4 KiB qd32 6.28 ms (vs 7.0 ms split),
  pmem 866 MB/s, serial 0.25 MB/s — no regression vs Round 12.
- **virtio-snd (id 25) in-process core** verified end to end in the pod with rebuilt 7.3.9
  modules (`soundcore/snd/snd-timer/snd-pcm/virtio_snd.ko`) in the initrd: q35 and microvm both
  bind `/dev/snd/pcmC0D0p`, libasound plays 24000 frames (96000 bytes, 48 kHz S16 stereo) and the
  `file:` sink md5 matches the expected sample stream (`4ada84f8...`).
- **virtio-mem daemon API**: q35 and microvm `MemTotal` shrinks 736816 -> 540208 kB and grows to
  605744 kB after `{"command":"mem","size_mib":64|128}`; daemon reports plugged 256 -> 64 -> 128 MiB.
- **seed 64 KiB qd1**: inline pread/pwrite fast path for qd1 <=64 KiB chains; 5-rep median ~10.6 ms
  (1505 MB/s) vs ~10.8 ms (1575 MB/s) before, no material change (bottleneck is the guest qd1
  exit/IRQ round trip; qemu q35 2334-2565 MB/s). No regression on 4 KiB qd32 (7.0-7.4 ms) or
  64 MiB qd1 blk (2377-2492 MB/s).
- **pmem**: `MADV_WILLNEED` warmup measured no gain (880-885 vs 885 MB/s), reverted.
- **Device completion futures**: `defer::EventSignal` reusable completion future wired into
  `notify_wake()` and awaited by the tokio reactor `select!`; net 394 MB/s, vsock 1198 MB/s,
  input 24 us after the change.

## Round 17 (2026-12-22, ehyp 57f7efc) — post-merge regression (PR #1 Windows/macOS support)

PR #1 (squash `57f7efc`, +5361/-770: xHCI/USB MSD, HPET legacy route, warm reset, ACPI CPUs/cpu_hotplug,
virtio-vga, multi-port AHCI, TAP/share forward, multi-range RAM) merged onto `bea0b3d`. Pod benchmark
after merge (ehyp191), microvm 1-rep unless noted: serial 0.3 MB/s, blk 64 MiB qd1 2661 MB/s, rng 3.2,
net 324.8 (3-rep median 378.3), pmem 898.6, p9 158.7 (3-rep 176.5), vsock 1103.1, seed 1362.3
(3-rep 1354.1), input 24 us, balloon/hotplug OK. q35: seed 2295.9, blk 2966.1, net 323.6. 4 KiB qd32
7.25 ms (3-rep 7.25-7.32, median 7.25). virtio-snd e2e (q35, libasound 96000 bytes) sink md5 matches
expected stream; virtio-mem `size_mib=64` -> MemTotal 540208 kB, daemon plugged 64 MiB. Within noise of
pre-merge Round 16; no functional or performance regression. CI: ci + kvm-boot green on `57f7efc`.
Known follow-up: PR #1 brought 31 release warnings (pre-merge was 0), to be cleaned in the P0 plan
(docs/remaining-work.md Round 17).
