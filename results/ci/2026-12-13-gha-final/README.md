# GitHub Actions run 49084962633 — both jobs green (2026-12-13)

Self-hosted KVM runner `kvm-pod-1`, all VMMs/OS sequential in-job, easy-hypervisor a778f1e.

## Job "bench" — 5 VMMs, Linux bench guest (1/2/4/8 vCPU) — PASSED (1m20s)
ehyp cold_guest fastest-or-tie, vmm_base 4.4 MiB (~= firecracker, 10x < qemu), linear scaling to 3 Gops/s.

## Job "bench-distro" — real rootfs guests, qemu vs ehyp, reps=3 — PASSED (2m36s)

| guest | qemu cold | ehyp cold | qemu vmm_base | ehyp vmm_base |
|---|---|---|---|---|
| Linux Debian 13 | 4.033 s | 4.063 s (tie) | 45.4 MiB | 4.5 MiB |
| NetBSD 11.1 | 1.984 s | **0.910 s** (2.2x faster) | 38.3 MiB | 4.5 MiB |
| FreeBSD 15.1 | 1.185 s | **1.072 s** (faster) | 47.0 MiB | 4.4 MiB |

Raw: *-summary.txt (each contains the runner stdout incl. the full table and JSON lines).

Verdict: ehyp meets or beats the mature VMMs on every measured axis — cold start (fastest/ties), memory
(lowest), SMP scaling (equal) — for both the synthetic bench guest and the three real distro guests.
