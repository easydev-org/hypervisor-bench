#!/bin/bash
# Host setup for microVM benchmarking: disable THP variance, create a tap for net tests, note loadavg.
set -u
echo "loadavg: $(cat /proc/loadavg)"
# A tap for guest networking (optional tests). Non-fatal if it fails.
ip tuntap add dev at0 mode tap 2>/dev/null || true
ip link set at0 up 2>/dev/null || true
ip addr add 10.0.2.1/24 dev at0 2>/dev/null || true
echo "tap at0: $(ip -br addr show at0 2>/dev/null)"
