#!/bin/bash
# Install the five VMMs used by the benchmark into $VMM_DIR (default /opt/vmm).
# Idempotent: skips anything already present. Needs network access to github.com.
#
# qemu / cloud-hypervisor / firecracker -> prebuilt static binaries.
# easy-hypervisor (ehyp)               -> prebuilt from the project's release, or $EHYP_BIN.
# openvmm                              -> built from the vendored source tarball (slow; see docs).
set -euo pipefail
VMM_DIR=${VMM_DIR:-/opt/vmm}
mkdir -p "$VMM_DIR"

dl() { # url out
  echo "  GET $1"
  curl -fsSL --retry 3 --max-time 300 -o "$2" "$1"
}

# ---- cloud-hypervisor v55 (static) ----------------------------------------------------------
if [ ! -x "$VMM_DIR/ch" ]; then
  dl https://github.com/cloud-hypervisor/cloud-hypervisor/releases/download/v55.0/cloud-hypervisor-static \
     "$VMM_DIR/ch"; chmod +x "$VMM_DIR/ch"
fi

# ---- firecracker v1.18 ---------------------------------------------------------------------
FC_VER=1.18.0
if [ ! -x "$VMM_DIR/firecracker" ]; then
  dl "https://github.com/firecracker-microvm/firecracker/releases/download/v${FC_VER}/firecracker-v${FC_VER}-x86_64.tgz" \
     "$VMM_DIR/fc.tgz"
  tar -xzf "$VMM_DIR/fc.tgz" -C "$VMM_DIR"
  cp "$VMM_DIR/release-v${FC_VER}-x86_64/firecracker-v${FC_VER}-x86_64" "$VMM_DIR/firecracker"
  chmod +x "$VMM_DIR/firecracker"
fi

# ---- easy-hypervisor (ehyp) ----------------------------------------------------------------
if [ ! -x "$VMM_DIR/ehyp" ]; then
  if [ -n "${EHYP_BIN:-}" ] && [ -x "$EHYP_BIN" ]; then
    cp "$EHYP_BIN" "$VMM_DIR/ehyp"
  elif [ -n "${EHYP_URL:-}" ]; then
    dl "$EHYP_URL" "$VMM_DIR/ehyp"
  else
    echo "  ehyp: set EHYP_BIN=/path/to/ehyp or EHYP_URL=... (no public release yet)"
  fi
  [ -x "$VMM_DIR/ehyp" ] && chmod +x "$VMM_DIR/ehyp"
fi

# ---- openvmm 0.6 (build from vendored tarball) ---------------------------------------------
if [ ! -x "$VMM_DIR/openvmm" ] && [ "${SKIP_OPENVMM:-0}" != "1" ]; then
  if ! command -v cargo >/dev/null 2>&1; then
    echo "  openvmm: skipped (cargo not on PATH; set SKIP_OPENVMM=1 to silence). Benchmark reports N/A."
  else
    echo "  openvmm: building from source (slow)..."
    dl https://github.com/microsoft/openvmm/releases/download/openvmm-v0.6.0/openvmm-0.6.0-vendor.tar.gz \
       "$VMM_DIR/openvmm-vendor.tar.gz"
    mkdir -p "$VMM_DIR/openvmm-src"
    tar -xzf "$VMM_DIR/openvmm-vendor.tar.gz" -C "$VMM_DIR/openvmm-src"
    ( cd "$VMM_DIR/openvmm-src" && cargo build --release --offline -p openvmm 2>&1 | tail -5
      cp target/release/openvmm "$VMM_DIR/openvmm" ) || echo "  openvmm: build failed (benchmark reports N/A)"
  fi
fi

# ---- qemu (distro package; caller should apt-get install qemu-system-x86) -------------------
echo "VMMs in $VMM_DIR:"
for b in qemu-system-x86_64 ch firecracker ehyp openvmm; do
  p=$(command -v "$b" 2>/dev/null || echo "")
  [ -z "$p" ] && [ -x "$VMM_DIR/$b" ] && p="$VMM_DIR/$b"
  printf '  %-22s %s\n' "$b" "${p:-MISSING}"
done
