# CI run — 2026-12-12 (self-hosted KVM runner `kvm-pod-1`)

Produced by `.github/workflows/benchmark.yml` (workflow_dispatch, reps=5) on a single self-hosted
runner with `/dev/kvm` — **all VMMs sequential inside one job**, same host/kernel, 8-vCPU pod cap.

Run: https://github.com/easydev-org/hypervisor-bench/actions/runs/49014890513

Guest: Linux 7.3.8 bzImage + busybox initramfs (deterministic ALU workload), 512 MiB.

## Summary (median of 5)

| vmm | vcpus | cold_host(s) | cold_guest(s) | compute(s) | throughput(Gops/s) | vmm_base(MiB) | booted_rss(MiB) |
|---|---|---|---|---|---|---|---|
| qemu | 1 | 1.775 | 1.548 | 0.160 | 0.4 | 49.5 | 173.5 |
| qemu | 8 | 1.702 | 1.466 | 0.175 | 2.7 | 50.1 | 180.1 |
| ehyp | 1 | 0.521 | 0.335 | 0.159 | 0.4 | 4.4 | 126.4 |
| ehyp | 8 | 0.568 | 0.278 | 0.162 | 3.0 | 4.6 | 132.6 |
| firecracker | 1 | 0.507 | 0.320 | 0.159 | 0.4 | 4.7 | 126.7 |
| firecracker | 8 | 0.438 | 0.255 | 0.161 | 3.0 | 4.8 | 133.0 |
| cloud-hypervisor | 1 | 0.586 | 0.377 | 0.161 | 0.4 | 7.9 | 131.7 |
| cloud-hypervisor | 8 | 0.504 | 0.301 | 0.176 | 2.7 | 7.9 | 136.0 |
| openvmm | — | N/A (binary not built on this host) | | | | | |

Raw: `run-linux.json` (all 20 cells), `summary-linux.txt` (runner stdout incl. full table).

Reading: ehyp `cold_guest` (guest's own clock) is flat 0.34→0.28s across 1→8 vCPU and near Firecracker
(0.32→0.25s). ehyp `vmm_base` 4.4-4.6 MiB ≈ Firecracker 4.7 MiB. qemu-microvm guest boot ~1.5s.
openvmm is N/A here (no prebuilt; needs a source build — see install-vmms.sh).
