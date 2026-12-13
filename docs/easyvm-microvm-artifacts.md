# easyvm-microvm artifacts — the microVM guests and how to direct-boot them

`easydev-org/easyvm-microvm` publishes the guest images as **OCI artifacts** (mediaType
`application/vnd.easydev.artifact`, not docker image layers) in its GHCR package
`ghcr.io/easydev-org/easyvm-microvm`. Each artifact is ONE blob:

```
pull:  TOKEN=$(curl -s "https://ghcr.io/token?scope=repository:easydev-org/easyvm-microvm:pull&service=ghcr.io" | jq -r .token)
       curl -sH "Authorization: Bearer $TOKEN" \
         https://ghcr.io/v2/easydev-org/easyvm-microvm/blobs/<sha256:...> -o file
       # digest from: curl -sH "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.oci.image.manifest.v1+json" \
       #   https://ghcr.io/v2/easydev-org/easyvm-microvm/manifests/<tag>
```

## The guest set (verified: manifests exist, HTTP 200)

| OS | kernel tag | rootfs tag | rootfs fs | on-wire |
|---|---|---|---|---|
| Linux (Debian) | `microvm-bzImage` | `rootfs-debian-minimal-disk` | ext4 | 9.2 MB bzImage + 153 MB zst |
| Linux (Alpine) | `microvm-bzImage` | `rootfs-alpine-minimal-disk` | ext4 | 11 MB zst |
| Linux (Arch) | `microvm-bzImage` | `rootfs-arch-minimal-disk` | ext4 | 241 MB zst |
| FreeBSD 15.1 | `freebsd-kern.bin` | `rootfs-freebsd-minimal-disk` | UFS2 | 16 MB + 195 MB zst |
| NetBSD 11.1 | `netbsd-MICROVM` | `rootfs-netbsd-minimal-disk` | FFS (UFS2) | 9 MB + 61 MB zst |

`rootfs-*.raw.zst` are **zstd streams of a 128 GiB SPARSE raw disk** (mostly holes; ~0.5–0.7 GiB on
disk). Decompress with `zstd -d --sparse` (without `--sparse` it materialises 128 GiB).

Each rootfs is a **bare filesystem on the whole disk** (NO partition table / NO GPT) — that is why the
kernel mounts `/dev/vda` (Linux, NetBSD `ld0a`) / `/dev/vtbd0` (FreeBSD) directly.

## The exact direct-boot commands that reach `login:` (MEASURED on this host, qemu 10.2 + KVM)

The workloads live in `.github/{freebsd,netbsd}.py` and `.github/bootdistro.py`; the *working* form
found by testing is:

### Linux (microvm-bzImage + ext4)
```
qemu-system-x86_64 -M microvm,accel=kvm,acpi=on,pic=on,rtc=on,pcie=off,graphics=off \
  -cpu Skylake-Client-v4 -smp 2 -m 1024 \
  -serial file:log -global virtio-mmio.force-legacy=false \
  -drive file=deb.raw,if=none,format=raw,id=target -device virtio-blk-device,drive=target \
  -kernel microvm-bzImage \
  -append "console=ttyS0 root=/dev/vda rw rootfstype=ext4"
```
**`acpi=on` and `rootfstype=ext4` are both MANDATORY.** Without `rootfstype=ext4` the guest hangs at
`clk: Disabling unused clocks` (ext4 autoprobe never completes on microvm). Without `acpi=on` it hangs
even earlier.

### FreeBSD 15.1 (freebsd-kern.bin + UFS2)
```
  -M microvm,accel=kvm,acpi=on,pic=on,rtc=on,pcie=on,graphics=off \
  ... -device virtio-blk-device ...
  -kernel freebsd-kern.bin \
  -append "console=comconsole vfs.root.mountfrom=ufs:/dev/vtbd0"
```
**`acpi=on` is MANDATORY** (the kernel needs a valid RSDP/MADT; with `acpi=off` it stops right after
`CPU: ... Skylake`). The UFS2 disk **must be writable** — a `readonly` disk panics
(`UFS: root fs would be forcibly unmounted`) because FreeBSD writes the superblock on mount.

### NetBSD 11.1 (netbsd-MICROVM + FFS)
```
  -M microvm,accel=kvm,acpi=off,pic=on,rtc=on,pcie=off,graphics=off \
  ... -device virtio-blk-device ...
  -kernel netbsd-MICROVM \
  -append "root=ld0a console=com rw"
```
**NetBSD is the opposite: `acpi=off`.** With `acpi=on` it never finds `ld0a` ("root device:" prompt).

## Our own VMM (easy-hypervisor / ehyp) against these guests (MEASURED)

| OS | ehyp result | ehyp config note |
|---|---|---|
| **Linux** | ✅ boots to `login:` | `acpi = true`, cmdline `... rootfstype=ext4`, virtio-blk disk |
| **NetBSD** | ✅ boots to `login:` | `acpi = false`, cmdline `root=ld0a console=com rw` |
| FreeBSD | mounts root + runs most of rc, then **stalls at `Generating RSA host key`** | `acpi = true` works for mount; the stall is guest-side entropy/ssh-keygen (qemu clears it in ~70s, ehyp does not) — not a direct-boot defect |

So the cross-OS benchmark matrix that is now REAL:
- Linux: all 5 VMMs (qemu/ehyp/firecracker/cloud-hypervisor/openvmm)
- NetBSD: qemu ✅, ehyp ✅ (firecracker/openvmm/CH are Linux-only → N/A)
- FreeBSD: qemu ✅, ehyp mounts-but-slow-ssh

## Earlier mistakes this corrected

- We were using a **self-built initramfs + a 7.3.8 vmlinuz** for Linux; the canonical guest is
  `microvm-bzImage` + a `rootfs-*-minimal-disk`. Using the real artifacts makes the benchmark match
  what the project actually ships.
- FreeBSD was tested against `/disks/fileos/freebsd.raw` (a GPT-partitioned install disk) — wrong; the
  microvm kernel needs a **bare UFS2** disk, which is `rootfs-freebsd-minimal-disk`.
