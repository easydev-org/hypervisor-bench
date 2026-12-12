# CI run — final (5 VMMs, all OK) — self-hosted KVM runner

Latest push run (49018258270), all five VMMs OK, 4 vCPU counts, reps=3.
This is the reproducible reference artifact; see ../2026-12-12-5vmm for the reps=5 run.

| vmm | cold_guest 1→8 vCPU | vmm_base(MiB) | throughput 1→8 |
|---|---|---|---|
| ehyp | 0.338 → 0.279 | 4.5-4.6 | 0.4 → 3.0 Gops/s |
| firecracker | 0.320 → 0.248 | 3.0-4.7 | 0.4 → 3.0 |
| cloud-hypervisor | 0.374 → 0.301 | 7.8-7.9 | 0.4 → 2.7 |
| openvmm | 0.482 → 0.405 | 21.2-21.5 | 0.4 → 3.0 |
| qemu | 1.553 → 1.480 | 49.3-50.3 | 0.4 → 2.7 |

Raw: run-linux.json, summary-linux.txt.
