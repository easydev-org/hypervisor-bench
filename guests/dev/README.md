# Device benchmark guest

`bench_dev.c` is a static-musl `/init` for an initramfs that exercises one virtio/ACPI device per boot:

    BENCHREADY
    RESULT <mode> status=OK bytes=<n> elapsed_us=<us> [...]
    (then idles forever)

Modes: `serial`, `blk <dev> <bytes> <bs> <qd> r|w`, `rng <bytes>`, `net <ip> <port> <bytes>`,
`pmem <dev> <bytes>`, `p9 <tag> read <iters>`, `vsock <port> <bytes>`, `input <dev> <secs>`,
`balloon <secs>`, `hotplug <secs>`, `virtio` (enumerate /sys/bus/virtio), `lsinput`.

Build (host with musl-gcc):

    musl-gcc -O2 -static -pthread bench_dev.c -o bench_dev

Pack `bench_dev` as `/init` (with `dev`, `proc`, `sys`, `tmp` dirs) into a newc cpio + gzip, then run
`runner/dev_bench.py --kernel <full-driver bzImage> --initrd <initramfs.gz>`.
