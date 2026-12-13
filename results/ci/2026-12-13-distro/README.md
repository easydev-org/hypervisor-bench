# Real distro microVM guests — qemu vs ehyp (post virtuio-IRQ-fix), 2026-12-13

Canonical easyvm-microvm guests (docs/easyvm-microvm-artifacts.md), 1 vCPU, 1 GiB, --fresh-disk.
`cold_host` = spawn -> system-ready marker (login: / 'Mounting late filesystems'). ehyp over 4 runs.

| guest | qemu | ehyp runs | verdict |
|---|---|---|---|
| NetBSD 11.1 (FFS) | 2.01 s | 1.03, 0.91, 0.91, 0.91 | ✅ stable, **faster than qemu** |
| FreeBSD 15.1 (UFS2) | 1.27 s | 1.25, 1.05, 1.13, 1.06 | ✅ stable, **faster than qemu** |
| Linux Debian 13 (ext4) | 4.09 s | 6.8, 9.0, 41.8, 39.7 | ⚠️ boots, but 1.7–10x slow AND jittery |

## Virtio IRQ fix (easy-hypervisor a22d52d + 09cd3f9) — done
Before: ehyp hung at mount on ALL three (completion IRQ never woke the HLT-parked vCPU).
Now: all three boot. NetBSD/FreeBSD are faster than qemu.

## Open: Linux systemd-phase jitter
NetBSD/FreeBSD are stable; only Linux+systemd is slow/jittery. Diagnosis (docs/ehyp-linux-systemd-jitter.md):
- kernel phase to `Run /sbin/init` is fine (~1.2 s vs qemu 0.53 s; occasional 32 s I/O outlier)
- the gap is systemd (~7.5 s vs 3.5 s), and ehyp sits at **1.7% CPU** — the vCPU idles in KVM_RUN
  waiting for timer wakeups that arrive late/lost. TSC freq identical to qemu; virtio path already fixed;
  irqchip model and vCPU count do not explain it. Next: `perf kvm stat` and the LAPIC timer wakeup path.

Validation of the shipped fixes: 192/192 unit tests; 7-OS sweep 6/7 CONNECTED + solaris login, all disks
UNCHANGED_OK.
