# Why the 7-OS (pc/UEFI) sweep broke after the pod rebuild — root cause

## TL;DR
Not caused by any code change of this session. The rebuilt pod installed a **newer OVMF (2026.05,
SMM-enabled)** than the one that worked before. ehyp's `pc` machine + this OVMF fault. The old OVMF on
the PVC (`/disks/OVMF_CODE.fd`, no SMM) still boots ehyp fine. Fixing for the new OVMF means implementing
q35's high-memory + SMRAM topology and correcting the memory map ehyp feeds OVMF.

## Evidence
- Same ehyp binary `3dfb2a0` vs pre-change `6c62cb4`: BOTH produce 0 serial on the new OVMF, identical
  ~315k exits/s EMULATION storm. So it is not a regression from this session's work.
- OVMF variants on this host:
  - `/usr/share/OVMF/OVMF_CODE_4M.fd`  md5 `52da966c`  (2026.05 apt)  -> **fails**
  - `/disks/OVMF_CODE.fd`              md5 `2b6de8bf`  (older, no SMM) -> **boots (17591 B serial)**
  - `/disks/work/dbgfw/OVMF_CODE_4M.fd` md5 `e94c2963` (older)        -> **boots (6039 B serial)**
- qemu + the SAME new OVMF + the same disk boots fine (GRUB loads) — so the OVMF and disk are valid;
  ehyp's pc machine model is what the new OVMF rejects.

## What the new OVMF does that ehyp doesn't satisfy
1. `KVM_EXIT_INTERNAL_ERROR suberror=3` (EMULATION) at RIP `0xFC073C38`, instruction bytes garbage.
   That address is inside the SMRAM/TSEG window (below firmware). The new OVMF enables **SMM** and its
   SMI/SMRAM code executes near `0xFC000000`. ehyp models no TSEG -> instruction fetch from unbacked
   GPFN -> EMULATION fail. (Adding an 8 MiB TSEG RAM slot at `0xFC000000` got OVMF going — serial
   appeared, EMULATION storm stopped.)
2. With TSEG backed, OVMF next page-faults (`#PF`, write, P=0) at **CR2 = 0x1_0001_4000 (4 GiB+0x14000)**,
   RSP/RBX in `0xFC07xxxx` (its stack placed in the TSEG window). OVMF computed a high-memory address
   (>= 4 GiB) from the memory map ehyp provides and dereferenced it while its own page tables (CR3=0x8_0000,
   low identity map) don't cover 4 GiB. That means **ehyp's RAM/e820 description does not match what the
   new OVMF expects for the high-memory window** — OVMF believes there is usable memory at 4 GiB+0x14000
   that is not actually backed in the way OVMF's page tables assume.

## What a correct ehyp fix requires (q35 memory model)
- TSEG/SMRAM backing at the address OVMF uses (started: 0xFC000000 works, 8 MiB).
- A proper **4 GiB+ high-RAM window** AND a correct e820 + `etc/e820` RAM-top advertisement so OVMF
  places runtime/stack at backed addresses (not a phantom 4 GiB+0x14000).
- Possibly advertise `etc/acpi` / q35 chipset config the new OVMF reads for the 64-bit window.

This is a sized feature (pc/q35 memory topology parity), not a one-line fix.

## Immediate un-block (no code): use an OVMF that matches ehyp's model
Point the 7-OS tomls' `firmware.code` at `/disks/OVMF_CODE.fd` (the older, non-SMM OVMF that boots).
That restores the 7-OS regression immediately. The benchmark (microvm guests) is unaffected either way.
