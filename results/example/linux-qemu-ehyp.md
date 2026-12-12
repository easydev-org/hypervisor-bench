# Sample run — Linux microVM, qemu vs easy-hypervisor (real, on bare-metal KVM, 8 vCPU host)

Guest: Linux 7.3.8 bzImage + busybox initramfs (init runs an ALU workload), 512 MiB.
Command: `python3 runner/hb.py --vmm qemu,ehyp --os linux --vcpus 1,2,4,8 --reps 3`

| vmm | vcpus | cold_start(s) | compute(s) | throughput(Gops/s) | cycles | rss(MiB) |
|---|---|---|---|---|---|---|
| qemu | 1 | 1.779 | 0.159 | 0.4 | 365759318 | 171.6 |
| qemu | 2 | 1.715 | 0.161 | 0.7 | 370004508 | 171.3 |
| qemu | 4 | 1.698 | 0.160 | 1.5 | 367199456 | 175.5 |
| qemu | 8 | 1.706 | 0.162 | 3.0 | 370436952 | 179.9 |
| ehyp | 1 | 0.542 | 0.159 | 0.4 | 364363168 | 126.4 |
| ehyp | 2 | 0.501 | 0.160 | 0.8 | 365958054 | 126.4 |
| ehyp | 4 | 0.513 | 0.160 | 1.5 | 366451872 | 128.5 |
| ehyp | 8 | 0.589 | 0.165 | 2.9 | 379393008 | 132.6 |

Reading: cold_start is host wall (spawn→BENCHREADY); compute is guest-clock (BENCHREADY→CPUALL);
throughput = ncpu·iters/elapsed (linear scaling ⇒ ~8× at 8 vCPU); cycles is the guest rdtsc delta
(VMM-invariant, ~constant ⇒ same work done); rss is process-group idle RSS.

qemu cold-start is ~3× slower here than ehyp on this guest/host; both scale SMP nearly linearly.
