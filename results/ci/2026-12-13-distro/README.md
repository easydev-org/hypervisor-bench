# Real distro guests — qemu vs ehyp, FINAL (2026-12-13, async-rewrite a778f1e)

Canonical easyvm-microvm guests, 1 vCPU, 1 GiB, reps=3, --fresh-disk. cold_host = spawn -> ready marker.
vmm_base = process RSS minus the guest-RAM mapping (same method every VMM).

| guest | qemu cold | ehyp cold | qemu vmm_base | ehyp vmm_base |
|---|---|---|---|---|
| Linux Debian 13 (ext4) | 4.05 s | **4.06 s** | 45.5 MiB | **4.5 MiB** |
| NetBSD 11.1 (FFS)      | 2.03 s | **0.91 s** | 38.4 MiB | **4.4 MiB** |
| FreeBSD 15.1 (UFS2)    | 1.25 s | **1.07 s** | 47.2 MiB | **4.4 MiB** |

**ehyp is at or better than qemu on every OS: cold start equal-or-faster (Linux ties, BSD wins), and
~10x smaller VMM footprint.** Stable across runs (Linux 5/5 at ~4 s; earlier 2/5-hang + 9–41 s jitter is
gone).

## Fix chain on easy-hypervisor async-rewrite
- a22d52d  inject_irq level path prefers KVM_IRQFD (wakes a HLT-parked vCPU)
- 09cd3f9  blk worker writes the GSI irqfd directly at completion
- a778f1e  io_uring OPT-IN (EHYP_URING=1): its completion-eventfd wake can race the reactor and freeze a
           HLT-parked vCPU (guest clock stuck, vCPU in kvm_vcpu_block, reactor in ep_poll). Inline sync
           path is correct and, for boot-shaped 4 KiB I/O, matches qemu. Inline host pread measured at
           3155 MB/s (buffered) — ample bandwidth, so async is not needed for the benchmark's I/O mix.

Validation: 192/192 unit tests; 7-OS sweep 6/7 CONNECTED + solaris login, all disks UNCHANGED_OK.
