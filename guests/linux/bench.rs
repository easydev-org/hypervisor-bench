// Guest benchmark agent (Linux initramfs init). After SMP is up it prints BENCHREADY, then runs the
// workload selected by argv[2] (default "cpu"), and prints a result line the harness parses:
//
//   cpu    -> "CPUALL ncpu=N elapsed_us=T cycles=C sum=..."   (deterministic ALU on N threads + rdtsc)
//   serial -> "SERIALTHRU bytes=N elapsed_us=T"               (write N bytes to the serial console)
//   disk   -> "DISKIO bytes=N elapsed_us=T dev=..."           (sequential read from the first virtio-blk)
//
// argv[1] = per-core ALU iterations (cpu mode) or byte count (serial/disk mode).
// The harness measures cold-start (spawn->BENCHREADY) and each workload's guest-clock elapsed time and
// VMM-invariant rdtsc cycles.
use std::io::{Read, Write};

// Minimal mount(2) binding for the disk workload (mount devtmpfs to enumerate /dev/vda). x86_64
// glibc/musl mount is: int mount(const char*, const char*, const char*, unsigned long, const void*).
type libc_ulong = u64;
extern "C" {
    #[link_name = "mount"]
    fn libc_mount(
        source: *const u8,
        target: *const u8,
        fstype: *const u8,
        flags: libc_ulong,
        data: *const u8,
    ) -> i32;
}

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

fn run_cpu(ncpu: usize, iters: u64) {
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
}

// Serial console throughput: write `bytes` of a fixed pattern to the UART. The VMM drains the guest's
// THR writes at its own rate; we time the guest-side writes (guest clock), so a VMM whose UART model
// backs up will show a larger elapsed time. Uses /dev/console (ttyS0).
fn run_serial(bytes: u64) {
    let mut total: u64 = 0;
    let buf = [b'.'; 4096];
    let t0 = std::time::Instant::now();
    let c0 = rdtsc();
    if let Ok(mut f) = std::fs::OpenOptions::new().write(true).open("/dev/console") {
        while total < bytes {
            let n = ((bytes - total).min(buf.len() as u64)) as usize;
            if f.write_all(&buf[..n]).is_err() {
                break;
            }
            total += n as u64;
        }
    }
    let c1 = rdtsc();
    let el = t0.elapsed();
    klog(&format!(
        "SERIALTHRU bytes={} elapsed_us={} cycles={}",
        total,
        el.as_micros(),
        c1.wrapping_sub(c0)
    ));
}

// Disk IO: find the first virtio-blk block device and read it sequentially for `bytes`.
fn run_disk(bytes: u64) {
    // Mount devtmpfs so the virtio-blk device node (/dev/vda) exists. This initramfs has static
    // device nodes only; devtmpfs is what enumerates the block device the kernel just probed.
    // SAFETY: mount(2) with valid C strings 'devtmpfs'/'/dev', flags MS_NOSUID|MS_NOEXEC.
    unsafe {
        let fstype = b"devtmpfs\0";
        let target = b"/dev\0";
        let source = b"devtmpfs\0";
        libc_mount(source.as_ptr(), target.as_ptr(), fstype.as_ptr(), 0x6 as libc_ulong, std::ptr::null());
    }
    let mut dev = None;
    for name in ["/dev/vda", "/dev/vdb", "/dev/sda"] {
        if std::path::Path::new(name).exists() {
            dev = Some(name.to_string());
            break;
        }
    }
    let Some(dev) = dev else {
        klog("DISKIO bytes=0 elapsed_us=0 dev=none");
        return;
    };
    let mut total: u64 = 0;
    let mut buf = vec![0u8; 1 << 20];
    let t0 = std::time::Instant::now();
    let c0 = rdtsc();
    if let Ok(mut f) = std::fs::OpenOptions::new().read(true).open(&dev) {
        while total < bytes {
            let want = ((bytes - total).min(buf.len() as u64)) as usize;
            match f.read(&mut buf[..want]) {
                Ok(0) | Err(_) => break,
                Ok(n) => total += n as u64,
            }
        }
    }
    let c1 = rdtsc();
    let el = t0.elapsed();
    klog(&format!(
        "DISKIO bytes={} elapsed_us={} cycles={} dev={}",
        total,
        el.as_micros(),
        c1.wrapping_sub(c0),
        dev
    ));
}

fn main() {
    // Wait for SMP to finish bringing up secondary CPUs. available_parallelism() uses
    // sched_getaffinity(2) — no /proc needed, and in the guest it reflects the online CPUs.
    let count_cpus = || {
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

    let mode = std::env::args().nth(1).unwrap_or_else(|| "cpu".into());
    let arg: u64 = std::env::args().nth(2).and_then(|s| s.parse().ok()).unwrap_or(60_000_000);
    match mode.as_str() {
        "serial" => run_serial(arg),
        "disk" => run_disk(arg),
        _ => run_cpu(ncpu, arg),
    }
    // Idle forever (harness kills us).
    loop {
        std::thread::sleep(std::time::Duration::from_secs(1));
    }
}
