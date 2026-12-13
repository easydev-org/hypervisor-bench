# Real distro microVM guests — qemu vs ehyp AFTER the virtio-blk IRQ fix, 2026-12-13

Canonical easyvm-microvm guests (docs/easyvm-microvm-artifacts.md), 1 vCPU, 1 GiB, reps=3,
`--fresh-disk`. `cold_host` = spawn -> system-ready marker (login: / 'Mounting late filesystems').

| guest | qemu cold_host | ehyp cold_host | ehyp result |
|---|---|---|---|
| NetBSD 11.1 (FFS) | 2.01 s | **0.91 s** | ✅ to `login:` |
| FreeBSD 15.1 (UFS2) | 1.27 s | **1.06 s** | ✅ to `Mounting late filesystems` (root rw) |
| Linux Debian 13 (ext4) | 4.10 s | 40.6 s | ✅ to `login:` but SLOW (systemd) |

## The fix that made this possible

Before the fix, ehyp hung at mount on every one of these (the guest enumerated the virtio-blk device
but its completion interrupt never reached a HLT-parked vCPU; the guest re-issued the same read
forever). Root cause: the KVM_IRQFD eventfds for virtio were registered but never written, so
completions went through KVM_IRQ_LINE, which does not wake a vCPU parked in KVM_RUN.

Fixed in easy-hypervisor `a22d52d` (fix(virtio): deliver level IRQ via KVM_IRQFD ...). Now ehyp boots
all three real distro guests, and is FASTER than qemu on NetBSD (0.91 vs 2.01) and FreeBSD (1.06 vs
1.27).

## Remaining optimization (Linux only)

Linux Debian on ehyp is 40.6 s vs qemu 4.1 s — it boots but systemd is ~10x slower. Likely a timer /
interrupt-frequency issue under ehyp (systemd does many short waits). This is now a PERFORMANCE gap,
not a correctness one, and the next thing to profile.

Note: FFS (NetBSD) refuses to mount a disk left dirty by a previous run — the benchmark uses
`--fresh-disk` (sparse copy, ~0.2 s) so every rep starts from a pristine image.
