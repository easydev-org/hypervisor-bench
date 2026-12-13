#!/bin/bash
set -u
WD=/tmp/ddstr; rm -rf "$WD"; mkdir -p "$WD"
IN=$WD/in; OUT=$WD/out
mkfifo "$IN"; sleep 600 > "$IN" & HOLD=$!
cat > "$WD/m.toml" <<EOF
machine = "microvm"
memory_mib = 1024
vcpus = 1
work_dir = "$WD"
serial_log = "$OUT"
serial_in = "$IN"
kernel = "/opt/bsdkern/microvm-bzImage"
cmdline = "console=ttyS0 root=/dev/vda rw rootfstype=ext4 init=/bin/sh"
acpi = true
mptable = true
pit = true
irqchip = "kernel"
smp = true

[[disks]]
path = "/tmp/dd.raw"
overlay = false
EOF
strace -f -c -e trace=pread64,read -o "$WD/sc.txt" /usr/local/bin/ehyp run --config "$WD/m.toml" >/dev/null 2>&1 &
PID=$!
for _ in $(seq 1 2500); do grep -qa "Run /bin/sh" "$OUT" 2>/dev/null && break; sleep 0.02; done
sleep 1
# snapshot strace counters by marking: run dd then read the file AFTER killing
printf 'dd if=/dev/vda of=/dev/null bs=1M count=50 2>&1\necho END_DD_MARK\n' > "$IN" & FEED=$!
for _ in $(seq 1 3000); do grep -qa "END_DD_MARK" "$OUT" 2>/dev/null && break; sleep 0.02; done
sleep 0.5
echo "=== dd ==="; strings "$OUT" | grep -aE "copied|MB/s" | tail -1
kill -9 $PID $HOLD $FEED 2>/dev/null
sleep 0.5
echo "=== syscall summary (whole run incl boot) ==="; tail -8 "$WD/sc.txt" 2>/dev/null
