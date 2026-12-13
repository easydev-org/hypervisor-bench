# Real distro microVM guests — qemu + ehyp, 2026-12-13

Canonical easyvm-microvm guests (see docs/easyvm-microvm-artifacts.md), 1 vCPU, 1 GiB, boot to `login:`.
MEASURED on the KVM pod (qemu 10.2). `cold_host` = spawn -> `login:` in the serial log.

| guest | kernel / rootfs | qemu cold_host | ehyp |
|---|---|---|---|
| Linux (Debian 13) | microvm-bzImage + ext4 `rootfs-debian-minimal-disk` | **4.12 s** | ❌ hangs at mount (virtio-blk completion) |
| NetBSD 11.1 | netbsd-MICROVM + FFS `rootfs-netbsd-minimal-disk` | **2.27 s** | ❌ hangs at mount (same class) |
| FreeBSD 15.1 | freebsd-kern.bin + UFS2 `rootfs-freebsd-minimal-disk` | **2.41 s** | ⚠️ mounts root, stalls at `Generating RSA host key` |

Key params (see the artifacts doc): Linux needs `acpi=on` **and** `rootfstype=ext4`; FreeBSD needs
`acpi=on` + a writable UFS2 disk; NetBSD needs `acpi=off`.

ehyp result: it boots a kernel whose root is an **initramfs** (Linux/NetBSD with our bench initramfs,
and the 7-OS pc guests with IDE disks) but **not** a microvm kernel that mounts root over virtio-blk.
Diagnosis + fix sketch in docs/ehyp-distro-virtio-blk-defect.md. This is the concrete regression the
cross-OS benchmark surfaced for easy-hypervisor.
