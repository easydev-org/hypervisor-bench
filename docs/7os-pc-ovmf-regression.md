# 新 OVMF 为什么行/旧的不行 — 是缺 feature 吗？

## 直接回答：是缺 feature，缺的是 **q35 完整内存拓扑**，但有两点已用实验澄清

### 已证实的事实（都是有实验证据）
1. **不是本会话代码改动导致的**。同一 binary（`3dfb2a0` vs 改前 `6c62cb4`）在新 OVMF 上行为完全一致
   （0 串口 + ~315k exits/s 的 `KVM_EXIT_INTERNAL_ERROR suberror=3 EMULATION`）。是 pod 被 OOM 重建后
   apt 装了**新版 OVMF（2026.05，含 SMM）**；PVC 上的旧 OVMF 无 SMM。
2. **两个 OVMF 布局需求不同**（实验证明）：
   - 旧 OVMF：要 **3 GiB 连续低内存**（0..0xC0000000）→ ehyp 原布局，**能启动**（serial 17943，进 BdsDxe→boot）。
   - 新 OVMF：把 DXE/运行时放到 **4 GiB 以上**；且会**在 0xFC073C38 处取指**（该地址在 0xF0000000..0xFFC00000
     的 PCI 空洞里），期望那里是可执行内存。
   - qemu q35 `-m 3072` 的实际布局（`info mtree` 实证）：**低 RAM 0..2G + PCI 洞 2G..4G + 高 RAM 4G..5G**，
     并且 qemu 提供 **KVM-SMRAM / cpu-smm 地址空间**（q35 芯片组自带 SMM 框架）。

### 我做的 q35 改造实验（都试过了）
- 加 TSEG RAM（0xFC000000，8MiB）→ EMULATION 风暴停，OVMF 开始出串口（一度 1283 字节）。
- 改成 q35 分裂（低 2G + 高 RAM 4G 以上 1G）→ 4G+ 的 #PF 消失，但**仍然在 0xFC073C38 取指** → 仍失败。
- 把整个 32-bit PCI 洞在 e820 标 reserved → 无效，OVMF 仍去 0xFC073C38。
- **副作用**：这个 q35 分裂让**旧 OVMF 反而启动不了了**（旧 OVMF 要 3G 连续低内存）。已回退。

### 结论：这确实是缺 feature，而且是**两块**
1. **q35 高内存窗口**（4GiB 以上 RAM）——新版 OVMF 的栈/运行时需要；qemu 提供，ehyp 没有。
2. **q35 的 SMM/SMRAM 框架**——新 OVMF 在 qemu 上能用 `cpu-smm` 地址空间；ehyp 完全没有，导致它在
   0xFC07xxxx 取指时落到 PCI 空洞 → EMULATION fault。

单加其中一个都不够（实验已证）。**要支持新 OVMF，需要同时实现 q35 高内存 + SMRAM 拓扑，并让 OVMF 走
真正的 SMM 路径**——这是一个 feature 级的工作量（相当于把 pc 机器从"简单 flat 布局"升级成完整 q35）。

## 现状态
- 已**回退**所有实验性 pc 改动，tree 干净（= `3dfb2a0`）。
- 旧 OVMF（`/disks/OVMF_CODE.fd`，PVC 上现成）+ 3G 布局：**能启动**（已验证 17943 字节）。
- microvm benchmark（目标核心）：三 OS 全 OK。
- 7-OS sweep 可用旧 OVMF 立即恢复；新 OVMF 需上面的 feature 才能跑。
