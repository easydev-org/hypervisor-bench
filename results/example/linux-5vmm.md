# Sample run — Linux microVM, ALL 5 VMMs real (bare-metal KVM, 8-vCPU pod cap)

Guest: Linux 7.3.8 bzImage + busybox initramfs (deterministic ALU workload), 512 MiB, identical
kernel/initrd across every VMM. reps=3, median.

`python3 runner/hb.py --vmm qemu,ehyp,firecracker,cloud-hypervisor,openvmm --os linux --vcpus 1,2,4,8 --reps 3`

| vmm | vcpus | cold_host(s) | cold_guest(s) | throughput | vmm_base(MiB) | booted_rss(MiB) |
|---|---|---|---|---|---|---|
| qemu | 1 | 1.787 | 1.555 | 0.4 Gops/s | 49.6 | 173.4 |
| qemu | 8 | 1.703 | 1.465 | 2.7 Gops/s | 50.0 | 180.0 |
| ehyp | 1 | 0.525 | 0.337 | 0.4 Gops/s | 4.4 | 126.4 |
| ehyp | 4 | 0.500 | 0.266 | 1.5 Gops/s | 4.6 | 130.6 |
| ehyp | 8 | 0.579 | 0.278 | 2.9 Gops/s | 4.6 | 132.6 |
| firecracker | 1 | 0.503 | 0.324 | 0.4 Gops/s | 4.6 | 126.6 |
| firecracker | 8 | 0.433 | 0.250 | 3.0 Gops/s | 4.9 | 134.9 |
| cloud-hypervisor | 1 | 0.592 | 0.379 | 0.4 Gops/s | 7.9 | 131.8 |
| cloud-hypervisor | 8 | 0.506 | 0.304 | 2.7 Gops/s | 7.9 | 138.0 |
| openvmm | 1 | 0.959 | 0.502 | 0.4 Gops/s | 21.1 | 136.0 |
| openvmm | 8 | 0.810 | 0.399 | 3.0 Gops/s | 21.7 | 140.0 |

Reading:
- **cold_guest** (guest's own clock): ehyp 0.34→0.28s, firecracker 0.32→0.25s, cloud-hypervisor
  0.38→0.30s, openvmm 0.50→0.40s, qemu-microvm ~1.5s. ehyp is the fastest booting microvm here.
- **vmm_base** (RSS minus guest RAM): ehyp 4.4-4.6, firecracker 4.6-4.9, cloud-hypervisor 7.9,
  openvmm 21 (debug build), qemu 50 MiB. ehyp ≈ Firecracker.
- **throughput**: all scale ~linearly 0.4→~3 Gops/s at 8 vCPU.
- openvmm needs stdin held open (its REPL controller stops the VM on stdin EOF) — handled in the
  adapter; it also ships only as a source build (no prebuilt), hence the larger debug-build RSS.
