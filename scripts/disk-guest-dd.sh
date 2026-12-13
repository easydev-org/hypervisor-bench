#!/bin/bash
set -u
VMM="${1:-ehyp}"; DISK="${2:-/tmp/dd.raw}"; COUNT="${3:-100}"
WD=/tmp/ddm_g; rm -rf "$WD"; mkdir -p "$WD"
IN=$WD/in; OUT=$WD/out; mkfifo "$IN"; sleep 900 > "$IN" & HOLD=$!
case "$VMM" in
  qemu)
    ( qemu-system-x86_64 -M microvm,accel=kvm,acpi=on,pic=on,rtc=on,pcie=off,graphics=off \
        -cpu Skylake-Client-v4 -smp 1 -m 1024 -serial stdio -monitor none -display none -no-reboot \
        -global virtio-mmio.force-legacy=false -kernel /opt/bsdkern/microvm-bzImage \
        -append "console=ttyS0 root=/dev/vda rw rootfstype=ext4 init=/bin/sh" \
        -drive "file=$DISK,if=none,format=raw,id=t" -device virtio-blk-device,drive=t \
        < "$IN" > "$OUT" 2>&1 ) & PID=$! ;;
  ehyp)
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
path = "$DISK"
overlay = false
EOF
    /usr/local/bin/ehyp run --config "$WD/m.toml" >/dev/null 2>&1 & PID=$! ;;
  firecracker)
    FC=/opt/vmm3/release-v1.18.0-x86_64/firecracker-v1.18.0-x86_64
    cat > "$WD/fc.json" <<EOF
{"boot-source":{"kernel_image_path":"/opt/bsdkern/microvm-bzImage","boot_args":"console=ttyS0 root=/dev/vda rw rootfstype=ext4 init=/bin/sh"},
 "drives":[{"drive_id":"root","path_on_host":"$DISK","is_root_device":true,"is_read_only":false}],
 "machine-config":{"vcpu_count":1,"mem_size_mib":1024,"smt":false}}
EOF
    ( $FC --api-sock "$WD/fc.sock" --config-file "$WD/fc.json" --no-api < "$IN" > "$OUT" 2>&1 ) & PID=$! ;;
esac
for _ in $(seq 1 3000); do grep -qa "Run /bin/sh" "$OUT" 2>/dev/null && break; sleep 0.02; done
sleep 1
printf 'dd if=/dev/vda of=/dev/null bs=1M count=%s 2>&1\necho END_DD_MARK\n' "$COUNT" > "$IN" & FEED=$!
for _ in $(seq 1 3500); do grep -qa "END_DD_MARK" "$OUT" 2>/dev/null && break; sleep 0.02; done
sleep 0.5
res=$(strings "$OUT" | grep -aoE "[0-9.]+ (GB|MB)/s" | tail -1)
echo "RESULT|$VMM|${res:-NONE}"
kill -9 $PID $HOLD $FEED 2>/dev/null
