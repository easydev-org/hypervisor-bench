# Real distro guests — qemu vs ehyp (after io_uring opt-in fix), 2026-12-13

Canonical easyvm-microvm guests, 1 vCPU, 1 GiB, --fresh-disk. cold_host = spawn -> ready marker.

| guest | qemu | ehyp (5 runs) | verdict |
|---|---|---|---|
| NetBSD 11.1 | 2.01 s | 0.91 s | ✅ stable, faster than qemu |
| FreeBSD 15.1 | 1.27 s | 1.05–1.13 s | ✅ stable, faster than qemu |
| Linux Debian 13 | 4.09 s | **4.06, 4.01, 4.06, 3.56, 4.06 s (5/5)** | ✅ stable, == qemu |

## Fixes that got here (easy-hypervisor async-rewrite)
- a22d52d  inject_irq level path prefers KVM_IRQFD (wakes HLT vCPU)
- 09cd3f9  blk worker writes GSI irqfd directly at completion
- a778f1e  io_uring made OPT-IN (EHYP_URING=1). Its completion-eventfd wake can race the reactor and
           freeze a HLT-parked vCPU (guest clock stuck, vCPU in kvm_vcpu_block, reactor in ep_poll).
           The inline synchronous path is correct and, for boot-shaped 4 KiB I/O, matches qemu
           (4.06 vs 4.09 s). io_uring only helps large bulk transfers and must have its wake race fixed
           before becoming default.

Before a778f1e: Linux-distro was 2/5 boots hanging, survivors 9–41 s. After: 5/5, ~4 s.

Validation: 192/192 unit tests; 7-OS sweep 6/7 CONNECTED + solaris login, all disks UNCHANGED_OK.
