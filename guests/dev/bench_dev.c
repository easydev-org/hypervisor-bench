// Device benchmark guest (/init). Prints BENCHREADY, then runs one workload and prints a
// "RESULT <mode> ..." line, then idles. Static musl build; used inside a busybox initramfs.
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <time.h>
#include <dirent.h>
#include <sys/stat.h>
#include <sys/mount.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/sysmacros.h>
#include <sys/uio.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <net/if.h>
#include <sys/ioctl.h>
struct input_event_k {
    struct { long tv_sec; long tv_usec; } time;
    unsigned short type, code;
    int value;
};
#include <pthread.h>
#include <sched.h>
#include <sys/syscall.h>
#include <stdatomic.h>

#ifndef AF_VSOCK
#define AF_VSOCK 40
#endif
#define VMADDR_CID_HOST 2
struct sockaddr_vm { unsigned short svm_family; unsigned short svm_reserved1; unsigned int svm_port; unsigned int svm_cid; unsigned char svm_zero[sizeof(struct sockaddr) - sizeof(unsigned short) - sizeof(unsigned short) - sizeof(unsigned int) - sizeof(unsigned int)]; };
static uint64_t now_us(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000ull + ts.tv_nsec / 1000;
}
static int console_fd = -1;
static void klog(const char *s) {
    // Console only: writing to /dev/kmsg too made the kernel re-echo the same line with a
    // timestamp, which byte-interleaved with the console copy on the serial port and corrupted the
    // RESULT lines for the host parser (MEASURED: missing elapsed_us in 1/3 cpu runs).
    if (console_fd < 0) {
        console_fd = open("/dev/console", O_WRONLY);
        if (console_fd < 0) console_fd = open("/dev/ttyS0", O_WRONLY);
        if (console_fd < 0) console_fd = 1;
    }
    if (console_fd >= 0) {
        write(console_fd, s, strlen(s));
        write(console_fd, "\n", 1);
    }
}
static void mkdirs(void) {
    mkdir("/dev", 0755); mkdir("/proc", 0755); mkdir("/sys", 0755); mkdir("/tmp", 0777);
    mkdir("/mnt", 0755);
}
static void mount_pseudo(void) {
    mount("proc", "/proc", "proc", 0, NULL);
    mount("sysfs", "/sys", "sysfs", 0, NULL);
    mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
    mkdir("/dev/pts", 0755);
    mount("devpts", "/dev/pts", "devpts", 0, NULL);
}
static void ensure_console(void) {
    mknod("/dev/console", S_IFCHR | 0600, makedev(5, 1));
    mknod("/dev/null", S_IFCHR | 0666, makedev(1, 3));
    mknod("/dev/kmsg", S_IFCHR | 0600, makedev(1, 11));
}

// ---- block IO: read or write <bytes> from <dev> with <bs> blocks and <qd> outstanding ----
struct blk_arg { int fd; uint64_t off, bytes; uint32_t bs; int is_write; uint64_t done; uint64_t t_start; int first_us; };
static void *blk_worker(void *p) {
    struct blk_arg *a = p;
    void *buf;
    if (posix_memalign(&buf, 4096, a->bs)) return NULL;
    memset(buf, 0x5a, a->bs);
    uint64_t off = a->off, end = a->off + a->bytes;
    a->first_us = -1;
    while (off < end) {
        ssize_t n = a->is_write ? pwrite(a->fd, buf, a->bs, off) : pread(a->fd, buf, a->bs, off);
        if (a->first_us < 0) a->first_us = (int)(now_us() - a->t_start);
        if (n <= 0) break;
        a->done += (uint64_t)n;
        off += (uint64_t)n;
    }
    free(buf);
    return NULL;
}
static void run_blk(const char *dev, uint64_t bytes, uint32_t bs, int qd, int is_write, int direct) {
    int flags = (is_write ? O_RDWR : O_RDONLY) | (direct ? O_DIRECT : 0);
    int fd = open(dev, flags);
    if (fd < 0) { char m[256]; snprintf(m, sizeof m, "RESULT blk status=ERR open=%s errno=%d", dev, errno); klog(m); return; }
    if (qd < 1) qd = 1;
    pthread_t th[64]; struct blk_arg a[64];
    uint64_t per = bytes / (uint64_t)qd;
    if (per < bs) per = bs;
    uint64_t t0 = now_us();
    for (int i = 0; i < qd; i++) {
        a[i].fd = fd; a[i].off = (uint64_t)i * per; a[i].bytes = (i == qd - 1) ? (bytes - per * (uint64_t)i) : per;
        a[i].bs = bs; a[i].is_write = is_write; a[i].done = 0; a[i].t_start = t0;
        pthread_create(&th[i], NULL, blk_worker, &a[i]);
    }
    uint64_t total = 0; int first = -1;
    for (int i = 0; i < qd; i++) { pthread_join(th[i], NULL); total += a[i].done; if (a[i].first_us >= 0 && (first < 0 || a[i].first_us < first)) first = a[i].first_us; }
    uint64_t el = now_us() - t0;
    close(fd);
    char m[256]; snprintf(m, sizeof m, "RESULT blk status=OK bytes=%llu elapsed_us=%llu bs=%u qd=%d rw=%s first_us=%d",
        (unsigned long long)total, (unsigned long long)el, bs, qd, is_write ? "w" : "r", first);
    klog(m);
}

static void run_rng(uint64_t bytes) {
    int fd = open("/dev/hwrng", O_RDONLY);
    if (fd < 0) { klog("RESULT rng status=ERR nodev"); return; }
    // The Linux virtio-rng hwrng core reads 32 bytes per request (rng_buffer_size), regardless of the
    // read() size; a single 64 KiB read() loops internally. Measure BOTH the single-read path and a
    // per-32-byte-read loop (which exposes the per-request MMIO notify + IRQ cost).
    // mode: arg2 = "single" (default) | "32" (one read per 32 bytes) | "batch8" (8 concurrent readers)
    const char *mode = "single";
    if (bytes == 0) bytes = 16ull << 20;
    char *buf = malloc(65536); uint64_t total = 0, t0;
    int per32 = 0;
    (void)mode;
    t0 = now_us();
    while (total < bytes) {
        size_t want = (bytes - total) < 32 ? (size_t)(bytes - total) : 32;
        ssize_t n = read(fd, buf, want);
        if (n <= 0) break;
        total += (uint64_t)n;
    }
    uint64_t el = now_us() - t0;
    free(buf); close(fd);
    (void)per32;
    char m[256]; snprintf(m, sizeof m, "RESULT rng status=OK bytes=%llu elapsed_us=%llu per_request=32", (unsigned long long)total, (unsigned long long)el);
    klog(m);
}

static void run_pmem(const char *dev, uint64_t bytes) {
    int fd = open(dev, O_RDONLY);
    if (fd < 0) { char m[128]; snprintf(m, sizeof m, "RESULT pmem status=ERR open=%s errno=%d", dev, errno); klog(m); return; }
    size_t bs = 1 << 20; char *buf = malloc(bs); uint64_t total = 0, t0 = now_us();
    while (total < bytes) {
        ssize_t n = pread(fd, buf, bs, (off_t)total);
        if (n <= 0) break;
        total += (uint64_t)n;
    }
    uint64_t el = now_us() - t0;
    free(buf); close(fd);
    char m[256]; snprintf(m, sizeof m, "RESULT pmem status=OK bytes=%llu elapsed_us=%llu", (unsigned long long)total, (unsigned long long)el);
    klog(m);
}

static int set_ifaddr(const char *ifname, unsigned long req, const char *ip) {
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) return -1;
    struct ifreq ifr; memset(&ifr, 0, sizeof ifr);
    strncpy(ifr.ifr_name, ifname, IFNAMSIZ - 1);
    struct sockaddr_in *sin = (struct sockaddr_in *)&ifr.ifr_addr;
    sin->sin_family = AF_INET;
    inet_pton(AF_INET, ip, &sin->sin_addr);
    int rc = ioctl(fd, req, &ifr);
    close(fd);
    return rc;
}
static void bring_up_net(const char *ifname) {
    // static slirp/tap subnet: guest 10.0.2.15/24, gateway 10.0.2.2
    if (set_ifaddr(ifname, SIOCSIFADDR, "10.0.2.15") < 0) {
        char m[128]; snprintf(m, sizeof m, "NETCFG addr errno=%d", errno); klog(m);
    }
    set_ifaddr(ifname, SIOCSIFNETMASK, "255.255.255.0");
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd >= 0) {
        struct ifreq ifr; memset(&ifr, 0, sizeof ifr);
        strncpy(ifr.ifr_name, ifname, IFNAMSIZ - 1);
        if (ioctl(fd, SIOCGIFFLAGS, &ifr) == 0) {
            ifr.ifr_flags |= IFF_UP | IFF_RUNNING;
            ioctl(fd, SIOCSIFFLAGS, &ifr);
        }
        close(fd);
    }
    usleep(200000);
}
static void run_net(const char *host, int port, uint64_t bytes, int is_server) {
    bring_up_net("eth0");
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) { klog("RESULT net status=ERR socket"); return; }
    struct sockaddr_in sa; memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET; sa.sin_port = htons(port);
    if (is_server) {
        sa.sin_addr.s_addr = INADDR_ANY;
        int one = 1; setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
        if (bind(fd, (struct sockaddr *)&sa, sizeof sa) < 0) { klog("RESULT net status=ERR bind"); return; }
        listen(fd, 1);
        int c = accept(fd, NULL, NULL);
        if (c < 0) { klog("RESULT net status=ERR accept"); return; }
        close(fd); fd = c;
    } else {
        inet_pton(AF_INET, host, &sa.sin_addr);
        if (connect(fd, (struct sockaddr *)&sa, sizeof sa) < 0) {
            char m[128]; snprintf(m, sizeof m, "RESULT net status=ERR connect errno=%d", errno); klog(m); close(fd); return;
        }
    }
    size_t bs = 65536; char *buf = malloc(bs); memset(buf, 0x41, bs);
    uint64_t total = 0, t0 = now_us();
    while (total < bytes) {
        size_t want = (size_t)((bytes - total) < bs ? (bytes - total) : bs);
        ssize_t n = is_server ? read(fd, buf, want) : write(fd, buf, want);
        if (n <= 0) break;
        total += (uint64_t)n;
    }
    uint64_t el = now_us() - t0;
    free(buf); close(fd);
    char m[256]; snprintf(m, sizeof m, "RESULT net status=OK bytes=%llu elapsed_us=%llu", (unsigned long long)total, (unsigned long long)el);
    klog(m);
}

static void run_vsock(int port, uint64_t bytes) {
    int fd = socket(AF_VSOCK, SOCK_STREAM, 0);
    if (fd < 0) { klog("RESULT vsock status=ERR socket"); return; }
    struct sockaddr_vm sa; memset(&sa, 0, sizeof sa);
    sa.svm_family = AF_VSOCK; sa.svm_cid = VMADDR_CID_HOST; sa.svm_port = (unsigned)port;
    if (connect(fd, (struct sockaddr *)&sa, sizeof sa) < 0) {
        char m[128]; snprintf(m, sizeof m, "RESULT vsock status=ERR connect errno=%d", errno); klog(m); close(fd); return;
    }
    size_t bs = 65536; char *buf = malloc(bs); memset(buf, 0x42, bs);
    uint64_t total = 0, t0 = now_us();
    while (total < bytes) {
        size_t want = (size_t)((bytes - total) < bs ? (bytes - total) : bs);
        ssize_t n = write(fd, buf, want);
        if (n <= 0) break;
        total += (uint64_t)n;
    }
    uint64_t el = now_us() - t0;
    free(buf); close(fd);
    char m[256]; snprintf(m, sizeof m, "RESULT vsock status=OK bytes=%llu elapsed_us=%llu", (unsigned long long)total, (unsigned long long)el);
    klog(m);
}

static void run_9p(const char *tag, const char *op, int iters) {
    mkdir("/mnt/hb", 0755);
    char opt[128]; snprintf(opt, sizeof opt, "trans=virtio,version=9p2000.L,msize=65536");
    int mrc = mount(tag, "/mnt/hb", "9p", 0, opt);
    if (mrc < 0) {
        char m[128]; snprintf(m, sizeof m, "RESULT p9 status=ERR mount errno=%d", errno); klog(m); return;
    }
    klog("P9_MOUNTED");
    uint64_t t0 = now_us(); uint64_t bytes = 0; int ops = 0;
    if (strcmp(op, "read") == 0) {
        int fd = open("/mnt/hb/data.bin", O_RDONLY);
        if (fd < 0) { klog("RESULT p9 status=ERR open"); return; }
        char *buf = malloc(1 << 20);
        for (int i = 0; i < iters; i++) {
            ssize_t n = read(fd, buf, 1 << 20);
            if (n <= 0) { lseek(fd, 0, SEEK_SET); continue; }
            bytes += (uint64_t)n; ops++;
        }
        free(buf); close(fd);
    } else {
        for (int i = 0; i < iters; i++) {
            struct stat st;
            if (stat("/mnt/hb/data.bin", &st) == 0) ops++;
        }
    }
    uint64_t el = now_us() - t0;
    char m[256]; snprintf(m, sizeof m, "RESULT p9 status=OK bytes=%llu ops=%d elapsed_us=%llu", (unsigned long long)bytes, ops, (unsigned long long)el);
    klog(m);
}

static void run_input(const char *dev, int secs) {
    int fd = open(dev, O_RDONLY | O_NONBLOCK);
    if (fd < 0) { char m[128]; snprintf(m, sizeof m, "RESULT input status=ERR open=%s errno=%d", dev, errno); klog(m); return; }
    // Ask evdev to stamp events with CLOCK_MONOTONIC (EVIOCSCLOCKID) so the event timestamp can be
    // compared directly with clock_gettime(CLOCK_MONOTONIC): lat_us = read_time - kernel_event_time.
    { int clk = CLOCK_MONOTONIC; ioctl(fd, _IOW('E', 0xa0, int), &clk); }
    uint64_t t0 = now_us(), end = t0 + (uint64_t)secs * 1000000ull;
    char buf[4096]; uint64_t ev = 0; int first = -1; uint64_t last_us = 0;
    int64_t lat_us = -1;
    while (now_us() < end) {
        ssize_t n = read(fd, buf, sizeof buf);
        if (n > 0) {
            uint64_t t = now_us();
            size_t cnt = (size_t)n / sizeof(struct input_event_k);
            ev += cnt;
            if (first < 0) {
                first = (int)(t - t0);
                struct input_event_k *ie = (struct input_event_k *)buf;
                uint64_t kb_us = (uint64_t)ie->time.tv_sec * 1000000ull + (uint64_t)ie->time.tv_usec;
                if (kb_us != 0 && t >= kb_us) lat_us = (int64_t)(t - kb_us);
            }
            last_us = t - t0;
        }
        else usleep(100);
    }
    close(fd);
    char m[256];
    snprintf(m, sizeof m, "RESULT input status=OK events=%llu first_us=%d last_us=%llu lat_us=%lld",
        (unsigned long long)ev, first, (unsigned long long)last_us, (long long)lat_us);
    klog(m);
}

static void run_balloon(int secs) {
    // Allocate and touch 256 MiB so the guest has memory to give back; host sets the target.
    size_t n = 256u << 20; char *p = malloc(n);
    if (p) memset(p, 0x33, n);
    char m[128]; snprintf(m, sizeof m, "BALLOON_ALLOC bytes=%zu", n); klog(m);
    uint64_t end = now_us() + (uint64_t)secs * 1000000ull;
    while (now_us() < end) { sleep(1); }
    if (p) free(p);
    klog("RESULT balloon status=OK");
}

static void bind_unbound_virtio_mmio(void) {
    // Linux virtio-mmio is not a hotplug bus: an ACPI LNRO0005 node that appears at boot without a
    // device stays driverless; binding it after the VMM attaches slot 6 creates the disk. Also poke
    // the PCI rescan file for q35-style PCIe hotplug. This mirrors what a guest agent does.
    DIR *d = opendir("/sys/bus/platform/devices");
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) != NULL) {
            if (strncmp(e->d_name, "LNRO", 4) != 0) continue;
            char p[256]; snprintf(p, sizeof p, "/sys/bus/platform/devices/%s/driver", e->d_name);
            struct stat st;
            if (stat(p, &st) != 0) {
                int fd = open("/sys/bus/platform/drivers/virtio-mmio/bind", O_WRONLY);
                if (fd >= 0) { write(fd, e->d_name, strlen(e->d_name)); close(fd); }
            }
        }
        closedir(d);
    }
    int fd = open("/sys/bus/pci/rescan", O_WRONLY);
    if (fd >= 0) { write(fd, "1", 1); close(fd); }
}
static void run_seed(const char *dev, uint64_t bytes) {
    int fd = open(dev, O_RDONLY);
    if (fd < 0) { char m[128]; snprintf(m, sizeof m, "RESULT seed status=ERR open=%s errno=%d", dev, errno); klog(m); return; }
    struct stat st; stat(dev, &st);
    char *buf = malloc(65536); uint64_t total = 0, t0 = now_us();
    while (total < bytes) {
        ssize_t n = pread(fd, buf, 65536, (off_t)total);
        if (n <= 0) break;
        total += (uint64_t)n;
    }
    uint64_t el = now_us() - t0;
    free(buf); close(fd);
    char m[256]; snprintf(m, sizeof m, "RESULT seed status=OK bytes=%llu elapsed_us=%llu dev_bytes=%llu",
        (unsigned long long)total, (unsigned long long)el, (unsigned long long)st.st_size);
    klog(m);
}

static void run_hotplug(int secs) {
    // Wait for a hot-added block device (/dev/vdb on virtio or /dev/sdb on SCSI) to appear; report
    // the guest-clock elapsed time since the workload started (i.e. since BENCHREADY, which the host
    // uses as the reference time for the daemon `hotplug` command).
    uint64_t t0 = now_us(), end = t0 + (uint64_t)secs * 1000000ull;
    int seen = 0;
    while (now_us() < end) {
        struct stat st;
        if (stat("/dev/vdb", &st) == 0 && S_ISBLK(st.st_mode)) { seen = 1; break; }
        if (stat("/dev/sdb", &st) == 0 && S_ISBLK(st.st_mode)) { seen = 1; break; }
        bind_unbound_virtio_mmio();
        usleep(1000);
    }
    char m[256]; snprintf(m, sizeof m, "RESULT hotplug status=%s elapsed_us=%llu", seen ? "OK" : "TIMEOUT", (unsigned long long)(now_us() - t0));
    klog(m);
}


// ---- CPU: deterministic pure-ALU workload on N threads + rdtsc + per-CPU affinity ----
struct cpu_arg { uint64_t seed; uint64_t iters; uint64_t sum; int cpu; int pin_rc; };
static inline uint64_t rdtsc_now(void) {
    uint32_t lo, hi;
    __asm__ __volatile__("rdtsc" : "=a"(lo), "=d"(hi));
    return ((uint64_t)hi << 32) | lo;
}
static void *cpu_worker(void *vp) {
    struct cpu_arg *a = vp;
    if (a->cpu >= 0) {
        cpu_set_t set; CPU_ZERO(&set); CPU_SET(a->cpu, &set);
        a->pin_rc = sched_setaffinity(0, sizeof set, &set);
    }
    uint64_t acc = a->seed;
    for (uint64_t i = 0; i < a->iters; i++) {
        uint64_t x = (acc + i) ^ (acc >> 7) ^ 0x9E3779B97F4A7C15ull;
        acc += x * x;
    }
    a->sum = acc;
    return NULL;
}
static void run_cpu(int ncpu, uint64_t iters) {
    int n = ncpu > 0 ? ncpu : (int)sysconf(_SC_NPROCESSORS_ONLN);
    if (n < 1) n = 1;
    if (n > 64) n = 64;
    pthread_t th[64]; struct cpu_arg a[64];
    // guest-internal duration via CLOCK_THREAD_CPUTIME of the calling thread is per-thread; use
    // CLOCK_PROCESS_CPUTIME_ID around the join for a CPU-time measure, plus wall clock, plus rdtsc.
    struct timespec p0, p1; clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &p0);
    uint64_t c0 = rdtsc_now(); uint64_t w0 = now_us();
    for (int i = 0; i < n; i++) {
        a[i].seed = 0x12345678u ^ (uint64_t)i; a[i].iters = iters; a[i].sum = 0;
        a[i].cpu = i; a[i].pin_rc = 0;
        pthread_create(&th[i], NULL, cpu_worker, &a[i]);
    }
    uint64_t sum = 0;
    for (int i = 0; i < n; i++) { pthread_join(th[i], NULL); sum += a[i].sum; }
    uint64_t w1 = now_us(); uint64_t c1 = rdtsc_now();
    clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &p1);
    uint64_t cpu_us = (uint64_t)(p1.tv_sec - p0.tv_sec) * 1000000ull + (p1.tv_nsec - p0.tv_nsec) / 1000;
    char m[256];
    snprintf(m, sizeof m, "RESULT cpu status=OK ncpu=%d iters=%llu elapsed_us=%llu cpu_us=%llu cycles=%llu sum=%llu",
        n, (unsigned long long)iters, (unsigned long long)(w1 - w0), (unsigned long long)cpu_us,
        (unsigned long long)(c1 - c0), (unsigned long long)sum);
    klog(m);
}

// ---- MEMBW: single/multi-thread streaming read+write bandwidth over an anonymous buffer ----
struct mem_arg { char *p; size_t bytes; size_t reps; uint64_t sum; int cpu; };
static void *mem_worker(void *vp) {
    struct mem_arg *a = vp;
    if (a->cpu >= 0) { cpu_set_t set; CPU_ZERO(&set); CPU_SET(a->cpu, &set); sched_setaffinity(0, sizeof set, &set); }
    uint64_t s = 0;
    for (size_t r = 0; r < a->reps; r++) {
        volatile uint64_t *q = (volatile uint64_t *)a->p;
        size_t n = a->bytes / 8;
        for (size_t i = 0; i < n; i++) s += q[i];
        for (size_t i = 0; i < n; i++) q[i] = (uint64_t)i;
    }
    a->sum = s;
    return NULL;
}
static void run_membw(size_t mb, int reps, int nthreads) {
    size_t bytes = mb << 20;
    char *p = NULL;
    if (posix_memalign((void **)&p, 4096, bytes) != 0) { klog("RESULT membw status=ERR alloc"); return; }
    memset(p, 0x11, bytes);
    int n = nthreads > 0 ? nthreads : (int)sysconf(_SC_NPROCESSORS_ONLN);
    if (n < 1) n = 1;
    if (n > 32) n = 32;
    size_t per = bytes / (size_t)n;
    pthread_t th[32]; struct mem_arg a[32];
    uint64_t t0 = now_us();
    for (int i = 0; i < n; i++) {
        a[i].p = p + (size_t)i * per; a[i].bytes = (i == n - 1) ? (bytes - per * (size_t)i) : per;
        a[i].reps = (size_t)reps; a[i].sum = 0; a[i].cpu = i;
        pthread_create(&th[i], NULL, mem_worker, &a[i]);
    }
    uint64_t s = 0;
    for (int i = 0; i < n; i++) { pthread_join(th[i], NULL); s += a[i].sum; }
    uint64_t el = now_us() - t0;
    free(p);
    // Each rep reads and writes `bytes` once: 2 * bytes * reps of traffic.
    uint64_t moved = 2ull * (uint64_t)bytes * (uint64_t)reps;
    char m[256];
    snprintf(m, sizeof m, "RESULT membw status=OK threads=%d bytes=%llu elapsed_us=%llu mb_s=%llu sum=%llu",
        n, (unsigned long long)moved, (unsigned long long)el,
        (unsigned long long)(el ? moved / el : 0), (unsigned long long)s);
    klog(m);
}

int main(int argc, char **argv) {
    ensure_console(); mkdirs(); mount_pseudo(); ensure_console();
    const char *mode = argc > 1 ? argv[1] : "cpu";
    // wait for devices to settle
    usleep(300000);
    klog("BENCHREADY");
    if (strcmp(mode, "blk") == 0) {
        const char *dev = argc > 2 ? argv[2] : "/dev/vda";
        uint64_t bytes = argc > 3 ? strtoull(argv[3], NULL, 10) : (64ull << 20);
        uint32_t bs = argc > 4 ? (uint32_t)strtoul(argv[4], NULL, 10) : (1u << 20);
        int qd = argc > 5 ? atoi(argv[5]) : 1;
        int wr = argc > 6 && strcmp(argv[6], "w") == 0;
        int direct = argc > 7 && strcmp(argv[7], "direct") == 0;
        run_blk(dev, bytes, bs, qd, wr, direct);
    } else if (strcmp(mode, "rng") == 0) {
        run_rng(argc > 2 ? strtoull(argv[2], NULL, 10) : (16ull << 20));
    } else if (strcmp(mode, "pmem") == 0) {
        run_pmem(argc > 2 ? argv[2] : "/dev/pmem0", argc > 3 ? strtoull(argv[3], NULL, 10) : (64ull << 20));
    } else if (strcmp(mode, "net") == 0) {
        const char *host = argc > 2 ? argv[2] : "10.0.2.2";
        int port = argc > 3 ? atoi(argv[3]) : 12345;
        uint64_t bytes = argc > 4 ? strtoull(argv[4], NULL, 10) : (64ull << 20);
        int srv = argc > 5 && strcmp(argv[5], "server") == 0;
        run_net(host, port, bytes, srv);
    } else if (strcmp(mode, "vsock") == 0) {
        run_vsock(argc > 2 ? atoi(argv[2]) : 12345, argc > 3 ? strtoull(argv[3], NULL, 10) : (64ull << 20));
    } else if (strcmp(mode, "p9") == 0) {
        run_9p(argc > 2 ? argv[2] : "hostshare", argc > 3 ? argv[3] : "read", argc > 4 ? atoi(argv[4]) : 64);
    } else if (strcmp(mode, "input") == 0) {
        run_input(argc > 2 ? argv[2] : "/dev/input/event0", argc > 3 ? atoi(argv[3]) : 5);
    } else if (strcmp(mode, "balloon") == 0) {
        run_balloon(argc > 2 ? atoi(argv[2]) : 5);
    } else if (strcmp(mode, "seed") == 0) {
        run_seed(argc > 2 ? argv[2] : "/dev/vdb", argc > 3 ? strtoull(argv[3], NULL, 10) : (16ull << 20));
    } else if (strcmp(mode, "hotplug") == 0) {
        run_hotplug(argc > 2 ? atoi(argv[2]) : 10);
    } else if (strcmp(mode, "lsinput") == 0) {
        DIR *d = opendir("/dev/input");
        if (d) { struct dirent *e; while ((e = readdir(d))) { if (e->d_name[0]=='.') continue; char m[128]; snprintf(m,sizeof m,"EVDEV %s",e->d_name); klog(m);} closedir(d); } else klog("NO /dev/input");
        klog("RESULT lsinput status=OK");
    } else if (strcmp(mode, "virtio") == 0) {
        DIR *d = opendir("/sys/bus/virtio/devices");
        if (d) {
            struct dirent *e;
            while ((e = readdir(d)) != NULL) {
                if (e->d_name[0] == '.') continue;
                char p1[320], p2[320], p3[320], buf[64] = {0}, m[512]; char drv[128] = "none";
                snprintf(p1, sizeof p1, "/sys/bus/virtio/devices/%s/device", e->d_name);
                snprintf(p2, sizeof p2, "/sys/bus/virtio/devices/%s/modalias", e->d_name);
                snprintf(p3, sizeof p3, "/sys/bus/virtio/devices/%s/driver", e->d_name);
                FILE *f = fopen(p1, "r"); if (f) { if (fgets(buf, sizeof buf, f)) { char *n = strchr(buf, '\n'); if (n) *n = 0; } fclose(f); }
                char mod[128] = {0}; f = fopen(p2, "r"); if (f) { if (fgets(mod, sizeof mod, f)) { char *n = strchr(mod, '\n'); if (n) *n = 0; } fclose(f); }
                char lnk[256] = {0}; ssize_t ln = readlink(p3, lnk, sizeof lnk - 1); if (ln > 0) { lnk[ln] = 0; char *b = strrchr(lnk, '/'); strncpy(drv, b ? b + 1 : lnk, sizeof drv - 1); }
                snprintf(m, sizeof m, "VIRTIO %s id=%s modalias=%s drv=%s", e->d_name, buf, mod, drv);
                klog(m);
            }
            closedir(d);
        }
        DIR *b = opendir("/sys/bus/virtio/drivers");
        if (b) { struct dirent *e; while ((e = readdir(b)) != NULL) { if (e->d_name[0]=='.') continue; char m[256]; snprintf(m,sizeof m,"DRV %s",e->d_name); klog(m);} closedir(b); }
        klog("RESULT virtio status=OK");
    } else if (strcmp(mode, "cpu") == 0) {
        int ncpu = argc > 2 ? atoi(argv[2]) : 0;
        uint64_t iters = argc > 3 ? strtoull(argv[3], NULL, 10) : 50000000ull;
        run_cpu(ncpu, iters);
    } else if (strcmp(mode, "membw") == 0) {
        size_t mb = argc > 2 ? (size_t)strtoull(argv[2], NULL, 10) : 64;
        int reps = argc > 3 ? atoi(argv[3]) : 16;
        int nt = argc > 4 ? atoi(argv[4]) : 0;
        run_membw(mb, reps, nt);
    } else if (strcmp(mode, "serial") == 0) {
        uint64_t bytes = argc > 2 ? strtoull(argv[2], NULL, 10) : (8ull << 20);
        int fd = open("/dev/console", O_WRONLY); char buf[4096]; memset(buf, '.', sizeof buf);
        uint64_t total = 0, t0 = now_us();
        while (total < bytes) { ssize_t n = write(fd, buf, (size_t)((bytes - total) < sizeof buf ? (bytes - total) : sizeof buf)); if (n <= 0) break; total += (uint64_t)n; }
        uint64_t el = now_us() - t0; close(fd);
        char m[256]; snprintf(m, sizeof m, "RESULT serial status=OK bytes=%llu elapsed_us=%llu", (unsigned long long)total, (unsigned long long)el); klog(m);
    } else {
        klog("RESULT unknown");
    }
    for (;;) pause();
}
