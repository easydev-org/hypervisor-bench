# Disk I/O and serial throughput — cross-VMM (2026-12-13, ehyp async-rewrite 562cc13)

Method: boot the Debian distro root with `init=/bin/sh`, drive the serial console over a FIFO, run
`dd if=/dev/vda of=/dev/null bs=1M count=100 iflag=direct` in the guest, read the MB/s. Same disk image
for every VMM. (scripts/disk-guest-dd.sh)

## Disk I/O (guest dd, 100 MiB direct read, 3 runs)

| vmm | runs (GB/s) | median |
|---|---|---|
| qemu | 2.2, 2.3, 2.4 | **2.3** |
| firecracker | 1.4, 1.4, 1.5 | **1.4** |
| **ehyp** (io_uring + O_DIRECT) | 1.3, 1.4, 1.8 | **1.4** |
| cloud-hypervisor | N/A (its `--serial stdio` does not accept guest stdin; needs a different console) | |

ehyp is at firecracker's level (1.4 GB/s) and within 1.6x of qemu; all are GB/s-class. (An earlier
single 41 MB/s reading was a cold sparse-image first-touch artifact, not reproducible.)

## Serial console throughput (guest floods /dev/console, MB/s)

| vmm | throughput |
|---|---|
| **ehyp** | **0.34 MB/s** (fastest) |
| firecracker | 0.2 |
| cloud-hypervisor | 0.2 |
| qemu | 0.1 |
| openvmm | 0.1 |

ehyp's line-buffered UART sink (the 59x-syscall-reduction fix) makes it the fastest serial console here.
