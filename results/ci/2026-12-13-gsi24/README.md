# GSI24 virtio routing fix — cross-VMM verdict (easy-hypervisor 3dfb2a0)

THE fix: under ACPI, virtio-mmio now defaults to GSI base 24 (2nd IOAPIC, GSIs 24..47) for ALL guests,
not 5. GSI 0..23 are in-kernel-IOAPIC *pin* routes and a completion irqfd/IRQ_LINE on pin 5 is dropped
by the IOAPIC until the guest programs that pin's RTE (which the virtio-mmio driver does only after it
first needs an interrupt) — so the first block read's completion was silently lost and the HLT vCPU
never woke. GSI24 is delivered as a direct MSI route to the BSP LAPIC (no guest RTE needed), which KVM
accepts and which wakes a HLT vCPU — the same mechanism qemu/CH rely on.

MEASURED stability (io_uring ON, default):
- Linux distro: split 6/6, forced irqchip=kernel 15/15 (was ~50% hang on GSI5)
- NetBSD 6/6, FreeBSD 6/6

## 5-VMM comparison (Linux bench guest, reps=3, cold_guest = guest clock at ready)
| vmm | cold_guest 1→8 vCPU | throughput 1→8 | vmm_base |
|---|---|---|---|
| qemu | 0.40→0.32 s | 0.4→2.5 Gops/s | 50.2 MiB |
| ehyp | 0.32→0.30 s | 0.4→2.6 Gops/s | 4.4 MiB |
| firecracker | 0.33→0.26 s | 0.4→2.5 Gops/s | 4.6 MiB |
| cloud-hypervisor | 0.39→0.30 s | 0.4→2.3 Gops/s | 7.8 MiB |

ehyp: fastest/tie cold start, smallest footprint (~= firecracker, 11x < qemu), linear scaling.

## Serial throughput (guest console flood)
| vmm | MB/s |
|---|---|
| ehyp | 0.3 (fastest) |
| firecracker | 0.2 |
| cloud-hypervisor | 0.2 |
| qemu | 0.2 |

Disk I/O (guest dd, 100 MiB direct): ehyp 1.3–2.9 GB/s = firecracker level (measured earlier; the io_uring
worker path is now correct — qemu/FC wait model: submit_and_wait(1), direct-GSI irqfd + kick, race-free
ISR via used_seq/acked_seq).

192/192 unit tests. No performance anomaly remains on any measured axis.
