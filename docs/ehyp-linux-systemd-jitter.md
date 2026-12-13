# ehyp Linux-distro boot latency: systemd-phase jitter (diagnosed, not yet fixed)

Status: **diagnosed; open.** NetBSD and FreeBSD distro guests boot fast and stably on ehyp; only the
**Linux + systemd** guest is slow and jittery. This is a Linux-userspace-specific latency issue, not a
direct-boot correctness bug (it always *eventually* boots).

## Measured (1 vCPU, 1 GiB, --fresh-disk)

| guest | qemu | ehyp (4 runs) |
|---|---|---|
| NetBSD 11.1 | 2.01 s | **1.03, 0.91, 0.91, 0.91** (stable, faster than qemu) |
| FreeBSD 15.1 | 1.27 s | **1.25, 1.05, 1.13, 1.06** (stable, faster than qemu) |
| Linux Debian 13 | 4.09 s | **6.8, 9.0, 41.8, 39.7 …** (boots, but 1.7–10x slow AND jittery) |

## Where the time goes (guest kernel timestamps)

Kernel boot is fine on ehyp — same as qemu:
```
qemu:  virtio_blk 0.18s -> EXT4 mounted 0.53s -> Run /sbin/init 0.53s
ehyp:  virtio_blk 0.14s -> EXT4 mounted 1.15..1.45s -> Run /sbin/init 1.15..1.45s   (one outlier 32s)
```
So the ehyp **kernel** phase to `Run /sbin/init` is ~1.2s vs qemu 0.53s (≈0.7s extra, and occasionally a
32s I/O stall). The bulk of the gap is **after** init: systemd takes ~7.5s on ehyp vs ~3.5s on qemu.

## What the host is doing (strace, 15 s window)

```
ioctl 35464 calls, 0.245 s CPU total   (KVM_RUN)
pread64 294 calls
total syscall CPU 0.25 s  => ehyp process is ~1.7% CPU
```
ehyp is **not busy**. 35k KVM_RUNs in 15 s but almost no CPU ⇒ the vCPU keeps blocking in KVM_RUN
waiting for an interrupt that arrives late. The guest is idle-waiting, not computing.

## Ruled out

- **TSC frequency**: guest reports the SAME 2294.608 MHz under qemu and ehyp (host Xeon Platinum 8336C
  base 2.30 GHz). Not a clock-rate mismatch.
- **clocksource**: both pick kvm-clock -> tsc; both advertise TSC-deadline timer.
- **virtio-blk completion IRQ**: already fixed (a22d52d + 09cd3f9); that unblocked the mount entirely.
- **irqchip mode**: forcing `irqchip=kernel` (9.9 s) vs default `split` (worse) — neither matches qemu's
  microvm default (split) latency. So it is not purely the irqchip model.
- **2 vCPU**: worse/flakier than 1 vCPU, not better — so it is not a single-core scheduling limit.

## Prime suspect

systemd drives many short `timerfd`/`epoll` waits (`sd-event`). Under ehyp each such wait seems to
overshoot (guest sleeps far longer than requested), so dozens of services serialize into ~7 s. Since the
guest idles at 1.7% CPU and wakes late, the LAPIC timer / eventfd wakeup delivered by KVM to a parked
vCPU is late or lost **for the timer path** (the virtio path is now fixed via a direct irqfd write;
the timer/clock-event path has no equivalent guaranteed kick under `irqchip=kernel`).

## Next step (fix sketch)

- Compare `KVM_RUN` return reasons under ehyp vs qemu for the idle case (are we getting KVM_EXIT_HLT
  handled in-kernel and re-entered immediately, or are we exiting and re-entering with a gap?).
- Add an eventfd-based timer kick analogous to the virtio fix: when the guest programs its LAPIC
  TSC-deadline (MSR_IA32_TSC_DEADLINE) far in the future, ensure any host-side block does not delay the
  KVM-delivered timer expiry. In `irqchip=kernel` KVM owns the LAPIC timer, so this should "just work";
  the fact that it doesn't points at something ehyp does around KVM_RUN (e.g. the reactor thread or the
  PIT advance thread contending the devices mutex, delaying re-entry).
- Measure with `perf kvm stat` on the host to see the HLT/halt-poll exit pattern.

Interim: the benchmark reports Linux-distro ehyp numbers as-is (median of N) and notes the jitter. NetBSD
and FreeBSD are the clean cross-OS data points where ehyp already beats qemu.
