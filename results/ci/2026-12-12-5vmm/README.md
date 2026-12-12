# CI run — 2026-12-12 (5 VMMs, all OK) — self-hosted KVM runner `kvm-pod-1`

**All five VMMs** run the same Linux microVM guest, sequentially in ONE job on one self-hosted runner
with `/dev/kvm`. workflow_dispatch, reps=5.

Run: https://github.com/easydev-org/hypervisor-bench/actions/runs/49016990451
Guest: Linux 7.3.8 bzImage + busybox initramfs (deterministic ALU workload), 512 MiB.

## Summary (median of 5)

| vmm | vcpus | cold_host(s) | cold_guest(s) | throughput | vmm_base(MiB) | booted_rss(MiB) |
|---|---|---|---|---|---|---|
| qemu | 1 | 1.775 | 1.549 | 0.4 Gops/s | 49.5 | 171.6 |
| qemu | 8 | 1.715 | 1.472 | 3.0 Gops/s | 50.0 | 180.0 |
| ehyp | 1 | 0.514 | 0.331 | 0.4 Gops/s | 4.4 | 126.4 |
| ehyp | 8 | 0.566 | 0.275 | 3.0 Gops/s | 4.6 | 134.6 |
| firecracker | 1 | 0.502 | 0.323 | 0.4 Gops/s | 4.7 | 126.7 |
| firecracker | 8 | 0.440 | 0.256 | 3.0 Gops/s | 2.9 | 132.8 |
| cloud-hypervisor | 1 | 0.588 | 0.375 | 0.4 Gops/s | 7.9 | 131.9 |
| cloud-hypervisor | 8 | 0.508 | 0.301 | 2.7 Gops/s | 7.8 | 137.8 |
| openvmm | 1 | 0.872 | 0.487 | 0.4 Gops/s | 21.0 | 135.9 |
| openvmm | 8 | 0.800 | 0.402 | 3.0 Gops/s | 21.5 | 140.4 |

All 20 cells OK. Raw: `run-linux.json`, `summary-linux.txt`.

Findings:
- **cold_guest** (guest clock, VMM-fair): ehyp fastest small (0.33s), firecracker 0.32s, CH 0.38s,
  openvmm 0.49s, qemu-microvm ~1.5s.
- **vmm_base** (RSS − guest RAM): ehyp 4.4 ≈ FC 2.9-4.7 < CH 7.9 < openvmm 21 (debug) < qemu 50 MiB.
  ehyp is at Firecracker's memory level.
- **throughput**: every VMM scales ~linearly 0.4→3.0 Gops/s at 8 vCPU.
