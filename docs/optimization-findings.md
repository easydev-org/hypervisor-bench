# Optimization findings — what the cross-VMM benchmark revealed (and what we fixed)

This document records the concrete performance work driven by the benchmark, with before/after
measurements. Every number here is reproduced by `runner/hb.py` on the same self-hosted KVM runner.

## Method note: two cold-start metrics, and why

Early on, ehyp appeared to "regress" at 8 vCPU on host-wall cold start (0.50→0.57s) while Firecracker
stayed flat (0.44s). Splitting the number exposed the truth:

- **`cold_guest`** = the guest's OWN clock at the readiness marker. This is the fair, VMM-independent
  boot time.
- **`cold_host`** = host wall from spawn to the marker reaching the host log. It includes host-side
  VMM setup AND any lag in draining the guest's serial console output.

ehyp's `cold_guest` is **flat across 1→8 vCPU (0.34→0.28s)** — the guest boots as fast at 8 vCPU as at
1. The host-wall "regression" was a **serial-drain artifact**: the kernel prints strictly more boot
lines at 8 vCPU, and a slow UART write path let the log fall ~0.13s behind the guest clock. The guest
was already ready; only the log lagged. That pointed straight at the UART hot path.

## Optimization 1 — line-buffered serial sink (59× fewer syscalls)

**Defect (measured).** `vm-superio`'s `Serial::write` does `write_all(&[byte]) + flush()` for EVERY
console byte. Our `MutexFile` sink turned each into a `write(2)` syscall under a mutex. Measured on a
microvm boot via `/proc/<pid>/io` (`syscw`):

```
before:  syscw=18335  serial_bytes=18305  syscalls/byte=1.00
```

~18k syscalls per boot, ~50 ms of CPU in the console hot path — and it scales with boot verbosity,
which is why 8 vCPU (more lines) hurt more.

**Fix.** `MutexFile` now accumulates bytes and emits ONE `write()` per completed line (or per 4 KiB),
with a 50 ms background flusher that drains newline-less trailing output (e.g. a `login:` prompt) so
freshness is preserved. The flusher holds a `Weak` lifetime token and exits when the UART is dropped
(no thread accumulation across `serve --multi` restarts). `EASY_HYPERVISOR_SERIAL_FLUSH=1` still forces
per-write drain for diagnostics.

**After (measured):**

```
after:   syscw=309     serial_bytes=18305  syscalls/byte=0.02
```

**59× fewer write syscalls.** Unit tests 7→8 (added `newline_less_output_drains_via_background_flusher`;
updated the THR test for the line-buffered contract). Full lib suite 192 passed. 7-OS sweep: 6/7
CONNECTED + solaris login, all disks UNCHANGED_OK.

## Memory: ehyp is already at Firecracker's level (measurement fix, not a code change)

The headline "126 MiB vs Firecracker's 5 MB" was a **measurement artifact**, not a real gap:

- Firecracker's "~5 MB" is the VMM's OWN footprint, with guest RAM excluded.
- ehyp *eagerly* copies kernel+initrd into guest RAM at VM build; FC *defers* that copy to
  `InstanceStart`. Counting that boxed guest payload as "VMM overhead" inflated ehyp.

Measuring process RSS **minus the guest-RAM mapping** (same method for every VMM) gives the honest
number (`vmm_base`):

| vmm | vmm_base (booted) | preboot overhead |
|---|---|---|
| ehyp | 4.4–4.6 MiB | 2.1 MiB |
| firecracker | 2.9–4.7 MiB | 2.0 MiB |
| cloud-hypervisor | 7.8–7.9 MiB | N/A (no pre-boot mode) |
| openvmm | ~21 MiB | N/A (debug build) |
| qemu | ~50 MiB | N/A |

ehyp is at Firecracker's level. The pre-boot 4.2 MiB breaks down as ~2.5 MiB Rust binary + a ~2 MiB
fully-resident thread stack (Rust runtime). Shrinking that toward FC's 2 MiB would need binary-size /
stack work, not a functional change — noted, not yet worth the risk.

## Remaining honest gaps (documented, not hidden)

- **Disk IO dimension**: implemented in the guest (argv `disk <bytes>`), but the minimal initramfs has
  no devtmpfs, so `/dev/vda` is not enumerated and the mode reports `-` (no device) rather than a fake
  number. Needs a real disk rootfs guest — documented next step.
- **FreeBSD/NetBSD microVM direct boot**: kernels are not present on the host and cannot be extracted
  (loop-mount blocked in the pod). Marked N/A; the runner already reports N/A with a reason.
- **openvmm** ships only as source (no prebuilt); the debug build's 21 MiB RSS reflects that, not a
  VMM inefficiency.

## Cross-check: everything runs in one CI job

`.github/workflows/benchmark.yml` runs all five VMMs **sequentially in one self-hosted KVM job**, so no
comparison row is split across machines. Latest green run: all 20 cells OK (see
`results/ci/2026-12-12-final/` and `results/ci/2026-12-12-5vmm/`).
