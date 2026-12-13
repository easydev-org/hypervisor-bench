# 新版 OVMF 为什么跑不起来 — 根因与修复（已解决）

## 结论

新版 OVMF（apt `OVMF_CODE_4M.fd` 2026.x）在 ehyp 的 pc 机器上不启动的**真正根因**是：
**e820 把低内存拆成了两段**，导致 OVMF 误判低内存大小，把 PEI 永久内存 / IDT / 栈放进
PCI 空洞（`0xfc07xxxx`），随后 #PF 投递读 IDT 项命中未映射地址 → EPT misconfig。

**修复 = 低内存 e820 用单条从 0 起的连续项**（与 qemu q35 完全一致）。已推送
`easy-hypervisor@async-rewrite c2f2036`。修复后**新旧 OVMF 都能启动**（serial 17943，
BdsDxe→boot），且不回归任何 guest。

## 证据链（全部实测）

### 现象
- `KVM_EXIT_INTERNAL_ERROR suberror=3`，data=`[info2, reason, info1, gpa, last_cpu]`
  - `reason=0x31` = **EPT_MISCONFIG**（不是 RIP！之前误读）
  - `gpa=0xfc073c38`
- ~315k exits/s，串口 0 字节。

### 定位（vCPU 完整状态 + RIP 轨迹）
- 首次进入异常时：`RSP=0xfc073020`、`IDTR.base=0xfc073b58`，全在 PCI 洞 `0xf0000000..0xffc00000` 内。
- 早前 SEC 阶段：`rip=0xfffd45d9`、`cr0=0x80000033`（分页关），用 `0x5aa55aa5`（`PcdInitValueInTempStack`）
  `rep stosq` 填充目标 `0xfc074c00` —— OVMF 的 **TemporaryRamMigration** 把临时 RAM 拷到
  「永久 PEI 内存」，而它算出的基址在 flash 正下方（`0xfc07xxxx`）。
- 永久 PEI 基址 = `LowerMemorySize - PeiMemoryCap`，`0xfc07xxxx` 只在 **OVMF 认为低内存≈4GiB**
  时出现。

### 根因（OVMF 源码）
`OvmfPkg/Library/PlatformInitLib/MemDetect.c` 的 `PlatformGetLowMemoryCB`：
只累加 **BaseAddr 等于当前 LowMemory 计数**、从 0 起的 RAM 项。
我们原来的 e820：
```
(0,      0x9FC00, RAM)
(0x9FC00, 0x400,  RESERVED)   <-- EBDA 空洞，断了连续性
(0x100000, ... ,  RAM)
```
→ OVMF 的 LowMemory 停在 **640 KiB**，于是把 PEI 内存放进了 PCI 洞。

qemu q35 的 e820 是：
```
e820_add_entry(0, below_4g_mem_size, E820_RAM)   // 单条，从 0 起连续
```

### 修复
```rust
fwc.set_e820(&[
    (0, mem_size, 1),                                      // 单条连续低内存，从 0 起
    (firmware::FIRMWARE_BASE, firmware::FIRMWARE_SIZE, 2), // 顶部 4MiB flash 保留
]);
```

## 为什么不是之前的各种猜想

| 猜想 | 实验结论 |
|---|---|
| 需要 SMM | qemu `q35,smm=off` 上新 OVMF 照样启动 → **不需要**；两个 OVMF 都无 SMM 驱动 |
| 需要 q35 高内存窗口(4G+) | 512M（无高内存）在新 OVMF 下仍失败 → 与高内存无关 |
| 需要 2GiB 低 + 高@4GiB 分裂 | 分裂能让 OVMF 出串口，但**回归 OpenBSD**（卡在 login 前）；扁平 + 单条 e820 才两全 |
| 需要 TSEG/SMRAM | 单独加 TSEG 会破坏旧 OVMF；真实修复不需要它 |

## 验证
- **193 单测**全过（原 192 + 新增 above-4G CMOS 用例）。
- **7-OS pc sweep**：freebsd/linux/netbsd/openbsd/dragonfly/illumos 6/7 CONNECTED，solaris 到达
  GRUB→kernel（`no suitable video mode` 是它自身图形告警，既有行为），全部 **disk=UNCHANGED_OK**。
- **microvm 三 OS**（linux-distro/netbsd/freebsd）仍 OK。
- 新旧 OVMF 分别实测：各 17943 字节，进 BdsDxe→boot。

## 顺带的正确性改进
`Cmos::new(below_4g, above_4g)` 现在按 qemu `pc_cmos_init` 写 regs `0x5b/0x5c/0x5d`
（4GiB 以上内存大小）。当前扁平布局传 0，但为未来任何分裂布局保留正确语义。
