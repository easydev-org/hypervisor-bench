# ehyp + real-rootfs distro guests: virtio-blk I/O completion not delivered (diagnosed)

Status: **FIXED** in easy-hypervisor `a22d52d` — see "The fix" at the bottom. Kept for the diagnosis trail. This is a real easy-hypervisor bug exposed by switching the
benchmark from a custom initramfs to the real easyvm-microvm rootfs disks.

## Symptom (MEASURED)

| guest | qemu | ehyp |
|---|---|---|
| Linux `microvm-bzImage` + ext4 rootfs | boots to `login:` (4.0s) | hangs after `clk: Disabling unused clocks` |
| Linux + ehyp's OWN bench initramfs | — | boots fine |
| NetBSD `netbsd-MICROVM` + FFS rootfs | boots to `login:` | (same class of failure on a real disk) |
| FreeBSD `freebsd-kern.bin` + UFS2 | boots to `login:` | mounts root, then stalls (`Generating RSA host key`) |
| NetBSD + ehyp initramfs path | — | boots fine |

So ehyp boots a **kernel whose root is an initramfs/ramdisk**, but not a **kernel that must read a
virtio-blk to mount its root**.

## What the guest sees

`acpi=on` (the only mode in which the microvm kernel enumerates the disk):
```
ACPI: RSDP ... EASYEM ...            <- our ACPI tables load
virtio_blk virtio0: [vda] 268435456 512-byte logical blocks (137 GB/128 GiB)   <- device IS found
clk: Disabling unused clocks
                                      <- then NOTHING; never "EXT4-fs (vda): mounted"
```
The device probe succeeds (config space read works), so it is **not** a discovery problem. The guest
hangs at the first real block read (reading the ext4 superblock).

## What ehyp does (RUST_LOG=debug)

```
BLK REQ req_type=0 sector=0x8046438 ndesc=1 first_len=4096 status=0
BLK REQ req_type=0 sector=0x8046440 ...
BLK REQ req_type=0 sector=0x8046448 ...
... (thousands, strictly increasing sectors, then the SAME set repeats)
```
The block requests are served by ehyp (`handle_chain`, the synchronous path), and the sectors advance
as if a sequential read is being issued — but the **guest re-issues the whole run**, which is the
signature of "completion never reached the guest, so it times out and retries." The worker-inline path
sets `interrupt_status |= 1; irq_pending = true` (virtio_blk.rs process_sync), so the intent is right;
the delivery to the guest is what fails.

## The two failure modes found by testing

1. **`acpi=off`** (MP-table layout): the guest does **not** enumerate the disk at all —
   `VFS: Cannot open root device "/dev/vda" ... error -19`, panic. The auto-injected cmdline hint is
   `virtio_mmio.device=512@0xfeb00000:5`, but the guest never binds a virtio-mmio there. (qemu's
   `virtio-blk-device` on microvm enumerates fine because qemu emits a matching hint + in-kernel irqchip
   wiring.)

2. **`acpi=on`** (ACPI/ioapic2 layout): the guest **does** enumerate `vda`, but block I/O completions
   are not delivered → hang at mount. This is the "vda present, cannot read it" mode.

## Where to look (code map, from tracing it)

- `machine_create.rs:75` — `default_virtio_irq_base = if acpi_off && is_elf { 24 } else { 5 }`. With
  `acpi=on` + Linux (bzImage) this yields **GSI 5**, while the comment at `machine_run.rs:372` says
  "in the ACPI/ioapic2 layout [virtio] is on GSI 24+ and delivered via KVM_SIGNAL_MSI." The two
  disagree: acpi=on puts blk on the *ioapic0* GSI 5, not ioapic2.
- `machine_run.rs:380` registers `blk_irqfd` only when `blk_gsi < 24` (true here, GSI 5), so the
  completion is expected via irqfd + `drive_irq_lines`. The worker (`virtio_blk_worker.rs:244`) only
  does `irq_req.store(true)` + `notify_wake()`; the run loop must drain that via `take_worker_irq()`
  (`devices.rs:453`) and `inject_irq(gsi, true)`. If the guest is HLT-ed waiting on I/O, the run loop
  is inside KVM_RUN; the reactor thread (machine_run.rs:499) must kick the BSP, then the loop runs
  `drive_irq_lines`. One link in that chain is not firing for the acpi=on/GSI-5 case.
- `virtio_blk_worker.rs:245` vs `virtio_blk.rs:207` — the worker sets a flag and the run loop polls
  it; there is no direct irqfd write from the worker at completion time, so correctness depends on the
  reactor waking the BSP promptly. That dependency is the prime suspect.

## Why the 7-OS regression sweep did not catch it

The 7 sweep (`freebsd/linux/netbsd/openbsd/dragonfly/illumos/solaris`) boots those guests from **their
own installed disks on the `pc` machine with legacy IDE/AHCI**, not a microvm + virtio-blk + PVH kernel
mounting root from virtio. Different device path, so it passed while this microvm-root case fails.

## Next step (fix sketch)

Make the virtio-blk completion path wake the guest **directly and unconditionally**:
- Worker completion: write the blk irqfd (eventfd wired to `blk_gsi` via KVM_IOEVENTFD/KVM_IRQFD)
  directly, in addition to (or instead of) the polled `irq_req` flag — so a HLT-ed vCPU is kicked by
  KVM itself, no reactor round-trip.
- OR: after `inject_irq`, verify `interrupt_status` is readable and that the deassert path
  (`write INTERRUPT_ACK`) clears it; a level IRQ that is never deasserted can wedge the line.
- Add a unit/integration test that boots a tiny kernel which reads one sector from virtio-blk and prints
  it, under `acpi=on`, and asserts the read completes.

Until fixed, the benchmark reports ehyp as FAIL (not N/A) on the real distro disks — the failure is
real and reproducible, not silently skipped.

---

## The fix (shipped: easy-hypervisor `a22d52d`)

`blk_irqfd`/`net_irqfd`/`gpu_irqfd` were registered via `KVM_IRQFD` but **never written** — dead code.
Every virtio completion therefore went through `inject_irq` -> `KVM_IRQ_LINE`, which does not wake a
vCPU parked in `KVM_RUN` (the very limitation machine_run.rs:296 documents). A guest that halted
waiting for its root-fs read never got the completion IRQ, timed out, and re-issued the read forever.

Change (`devices.rs`): in `inject_irq(gsi, level=true)`, the in-kernel path (`gsi<24`, non-split) now
calls `raise_via_irqfd(gsi)` first — it writes the GSI's registered KVM_IRQFD, so KVM injects the
interrupt AND kicks the parked vCPU, exactly like qemu. Falls back to `KVM_IRQ_LINE` when no irqfd is
registered; the existing latch still dedups re-asserts.

Result (1 vCPU, 1 GiB, reps=3):
  NetBSD   ehyp 0.91 s (was: hang)   vs qemu 2.01 s  — ehyp faster
  FreeBSD  ehyp 1.06 s (was: stall)  vs qemu 1.27 s  — ehyp faster
  Linux    ehyp 40.6 s (was: hang)   vs qemu 4.10 s  — boots, but systemd slow (next perf target)
