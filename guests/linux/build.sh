#!/bin/bash
# Build the Linux benchmark initramfs (init = bench binary; reports BENCHREADY + CPUALL on /dev/kmsg).
# Requires: rustc (musl target), busybox-static, cpio, gzip. KERNEL is supplied externally (bzImage).
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
BIN=${1:-/tmp/bench}
R=$(mktemp -d)
mkdir -p "$R/dev" "$R/proc" "$R/sys" "$R/tmp"
cp "$(command -v busybox)" "$R/busybox"
cp "$BIN" "$R/init"; chmod +x "$R/init"
mknod -m 600 "$R/dev/console" c 5 1 2>/dev/null || true
mknod -m 666 "$R/dev/null" c 1 3 2>/dev/null || true
mknod -m 620 "$R/dev/kmsg" c 1 11 2>/dev/null || true
( cd "$R" && find . | cpio -o -H newc 2>/dev/null | gzip -9 ) > /opt/vmm-linux.cpio.gz
rm -rf "$R"
echo "built /opt/vmm-linux.cpio.gz"
