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
#include <pthread.h>

#ifndef AF_VSOCK
#define AF_VSOCK 40
#endif
#define VMADDR_CID_HOST 2
struct sockaddr_vm { unsigned short svm_family; unsigned short svm_reserved1; unsigned int svm_port; unsigned int svm_cid; unsigned char svm_zero[sizeof(struct sockaddr) - sizeof(unsigned short) - sizeof(unsigned short) - sizeof(unsigned int) - sizeof(unsigned int)]; };
static uint64_t now_us(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000ull + ts.tv_nsec / 1000;
}
static void klog(const char *s) {
    int fd = open("/dev/kmsg", O_WRONLY);
    if (fd >= 0) { write(fd, s, strlen(s)); close(fd); }
    // also to console so host serial sees it even without kmsg
    int c = open("/dev/console", O_WRONLY);
    if (c >= 0) { write(c, s, strlen(s)); write(c, "\n", 1); close(c); }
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
struct blk_arg { int fd; uint64_t off, bytes; uint32_t bs; int is_write; uint64_t done; };
static void *blk_worker(void *p) {
    struct blk_arg *a = p;
    void *buf;
    if (posix_memalign(&buf, 4096, a->bs)) return NULL;
    memset(buf, 0x5a, a->bs);
    uint64_t off = a->off, end = a->off + a->bytes;
    while (off < end) {
        ssize_t n = a->is_write ? pwrite(a->fd, buf, a->bs, off) : pread(a->fd, buf, a->bs, off);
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
        a[i].bs = bs; a[i].is_write = is_write; a[i].done = 0;
        pthread_create(&th[i], NULL, blk_worker, &a[i]);
    }
    uint64_t total = 0;
    for (int i = 0; i < qd; i++) { pthread_join(th[i], NULL); total += a[i].done; }
    uint64_t el = now_us() - t0;
    close(fd);
    char m[256]; snprintf(m, sizeof m, "RESULT blk status=OK bytes=%llu elapsed_us=%llu bs=%u qd=%d rw=%s",
        (unsigned long long)total, (unsigned long long)el, bs, qd, is_write ? "w" : "r");
    klog(m);
}

static void run_rng(uint64_t bytes) {
    int fd = open("/dev/hwrng", O_RDONLY);
    if (fd < 0) { klog("RESULT rng status=ERR nodev"); return; }
    char *buf = malloc(65536); uint64_t total = 0, t0 = now_us();
    while (total < bytes) {
        ssize_t n = read(fd, buf, 65536);
        if (n <= 0) break;
        total += (uint64_t)n;
    }
    uint64_t el = now_us() - t0;
    free(buf); close(fd);
    char m[256]; snprintf(m, sizeof m, "RESULT rng status=OK bytes=%llu elapsed_us=%llu", (unsigned long long)total, (unsigned long long)el);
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
    uint64_t t0 = now_us(), end = t0 + (uint64_t)secs * 1000000ull;
    char buf[4096]; uint64_t ev = 0; int first = -1; uint64_t last_us = 0;
    while (now_us() < end) {
        ssize_t n = read(fd, buf, sizeof buf);
        if (n > 0) { ev += (uint64_t)n / 24; if (first < 0) first = (int)(now_us() - t0); last_us = now_us() - t0; }
        else usleep(200);
    }
    close(fd);
    char m[256]; snprintf(m, sizeof m, "RESULT input status=OK events=%llu first_us=%d last_us=%llu", (unsigned long long)ev, first, (unsigned long long)last_us);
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

static void run_hotplug(int secs) {
    uint64_t t0 = now_us(), end = t0 + (uint64_t)secs * 1000000ull;
    int seen = 0;
    while (now_us() < end) {
        struct stat st;
        if (stat("/dev/vdb", &st) == 0 && S_ISBLK(st.st_mode)) { seen = 1; break; }
        if (stat("/dev/sdb", &st) == 0 && S_ISBLK(st.st_mode)) { seen = 1; break; }
        usleep(5000);
    }
    char m[256]; snprintf(m, sizeof m, "RESULT hotplug status=%s elapsed_us=%llu", seen ? "OK" : "TIMEOUT", (unsigned long long)(now_us() - t0));
    klog(m);
}

int main(int argc, char **argv) {
    ensure_console(); mkdirs(); mount_pseudo();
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
