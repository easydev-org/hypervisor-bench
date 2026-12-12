// Guest benchmark agent (Linux initramfs init). Runs immediately after boot:
//   1. print "BENCHREADY" (+ ncpu, detected via /proc/cpuinfo)
//   2. run a deterministic CPU workload on `ncpu` threads; time it with CLOCK_MONOTONIC and rdtsc
//   3. print "CPUALL ncpu=N elapsed_us=T cycles=C per_thread_cycles=..." then idle.
// The harness measures cold-start (spawn->BENCHREADY) and compute time (BENCHREADY->CPUALL from the
// guest's own clock, plus cycle counts that are VMM-invariant).
use std::io::Write;

fn klog(m: &str) {
    if let Ok(mut f) = std::fs::OpenOptions::new().write(true).open("/dev/kmsg") {
        let _ = writeln!(f, "{}", m);
    }
}

fn rdtsc() -> u64 {
    unsafe {
        let lo: u32;
        let hi: u32;
        std::arch::asm!("rdtsc", out("eax") lo, out("edx") hi, options(nomem, nostack));
        ((hi as u64) << 32) | lo as u64
    }
}

// A deterministic integer workload: sum of (x*x ^ x>>3) over a fixed count, no memset/alloc, so it
// is pure ALU (no memory bottleneck) and identical across VMMs.
#[inline]
fn work(seed: u64, iters: u64) -> u64 {
    let mut acc = seed;
    for i in 0..iters {
        let x = acc.wrapping_add(i) ^ (acc >> 7) ^ 0x9E37_79B9_7F4A_7C15;
        acc = acc.wrapping_add(x.wrapping_mul(x));
    }
    acc
}

fn main() {
    // Wait for SMP to finish bringing up secondary CPUs: /proc/cpuinfo lists a "processor" line per
    // online CPU. Poll until the count is stable for a few iterations (APs come online asynchronously
    // right after PID1 starts), so BENCHREADY reflects a fully-SMP guest.
    let count_cpus = || {
        // std::thread::available_parallelism() uses sched_getaffinity(2) — no /proc needed, and in the
        // guest it reflects the guest's online CPUs (what we want to scale across). (Reading
        // /proc/cpuinfo returned 1 because this init runs before /proc is mounted.)
        std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1).max(1)
    };
    let mut ncpu = count_cpus();
    let mut stable = 0;
    for _ in 0..2000 {
        std::thread::sleep(std::time::Duration::from_millis(5));
        let c = count_cpus();
        if c == ncpu {
            stable += 1;
            if stable >= 10 {
                break;
            }
        } else {
            ncpu = c;
            stable = 0;
        }
    }
    klog(&format!("BENCHREADY ncpu={}", ncpu));

    let iters: u64 = std::env::args()
        .nth(1)
        .and_then(|s| s.parse().ok())
        .unwrap_or(60_000_000);

    let t0 = std::time::Instant::now();
    let c0 = rdtsc();
    let mut hs = Vec::new();
    for t in 0..ncpu {
        hs.push(std::thread::spawn(move || work(0x1234_5678 ^ t as u64, iters)));
    }
    let mut sum = 0u64;
    for h in hs {
        sum = sum.wrapping_add(h.join().unwrap());
    }
    let c1 = rdtsc();
    let el = t0.elapsed();
    klog(&format!(
        "CPUALL ncpu={} elapsed_us={} cycles={} sum={}",
        ncpu,
        el.as_micros(),
        c1.wrapping_sub(c0),
        sum
    ));
    // Idle forever (harness kills us).
    loop {
        std::thread::sleep(std::time::Duration::from_secs(1));
    }
}
