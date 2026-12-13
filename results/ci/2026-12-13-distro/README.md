# Real distro microVM guests — qemu vs ehyp AFTER the virtio-blk IRQ fixes, 2026-12-13

Canonical easyvm-microvm guests (docs/easyvm-microvm-artifacts.md), 1 vCPU, 1 GiB, reps=3,
`--fresh-disk`. `cold_host` = spawn -> system-ready marker.

| guest | qemu cold_host | ehyp cold_host | ehyp result |
|---|---|---|---|
| NetBSD 11.1 (FFS) | 2.01 s | **0.91 s** | ✅ `login:` |
| FreeBSD 15.1 (UFS2) | 1.27 s | **1.04 s** | ✅ `Mounting late filesystems` (root rw) |
| Linux Debian 13 (ext4) | 4.10 s | 7–41 s (cold-cache jitter) | ✅ `login:` but SLOW |

## Two-part fix (easy-hypervisor `a22d52d` + `09cd3f9`)

Before: ehyp hung at mount on ALL of these (guest enumerated virtio-blk, but the completion IRQ never
woke the HLT-parked vCPU; the guest re-issued the same read forever).

1. `a22d52d` — `inject_irq` level path prefers a registered KVM_IRQFD (which wakes a parked vCPU)
   instead of KVM_IRQ_LINE (which does not). The irqfds were registered but never written — dead code.
2. `09cd3f9` — the blk worker writes the GSI irqfd DIRECTLY at completion, from the worker thread, so
   the wake does not depend on the run loop iterating (it can't, while the vCPU is parked waiting).

Result: 4/4 consecutive Linux boots (was 2/4). NetBSD/FreeBSD stable and FASTER than qemu.

## Remaining optimization: Linux systemd on ehyp is ~2–10x slower

Linux boots to `login:` but takes 7–41 s vs qemu's 4 s (cold-cache first run slowest). This is now a
PERFORMANCE gap (timer/interrupt frequency under systemd's many short waits), not a correctness one —
the next thing to profile. NetBSD/FreeBSD are already faster than qemu.

Validation: 192/192 unit tests; 7-OS sweep 6/7 CONNECTED + solaris login, all disks UNCHANGED_OK.
