# 逆向笔记

记录定位、验证每一步的具体证据，方便换机型时复用。

## 0. 结论速查（xaga / xagapro）

| 项 | 值 |
|---|---|
| 时序所在 | vendor_boot first-stage ramdisk `lib/modules/panel-l16-42-02-0a-dsc-vdo.ko`（备用 `36-02-0b`） |
| 时序符号 | `.rodata` 段，`mode_30/48/50/60/90/120/144hz`，各 120 字节，前 22 字节有效 |
| `.text` 文件偏移 | 0x1000（节区 vaddr 从 0 开始） |
| `.rodata` 文件偏移 | 0x6c600 |
| `.data` 文件偏移 | 0x3210（`ext_params_*` 在这里，vaddr 即节区内偏移） |
| 白名单 1 | `mtk_panel_ext_param_set` @0xc70，失败点 @0xde0 |
| 白名单 2 | `mode_switch` @0xde8，失败点 @0xe78 |
| 触摸无关 | `nvt36672c.ko` 的 `nvt_drm_notifier_callback` 只处理 blank/unblank；`nvt_switch_FreqHopEnDis` 是 IC 内部跳频开关，与刷新率无关（之前的推断已撤回） |

## 1. 为什么驱动在 vendor_boot

`ls /vendor/lib/modules | grep -iE "drm|lcm|panel"` 全空；`boot.img` 的 kernel 里也没有显示时序。
解 vendor_boot 的 first-stage ramdisk 后，`lib/modules/` 下有 199 个 ko，包含：

```
panel-l16-42-02-0a-dsc-vdo.ko   381K  ← 面板时序 + DDIC 初始化表
panel-l16-36-02-0b-dsc-vdo.ko   381K  ← 另一家面板供应商, 代码与数据布局完全一致
mediatek-drm.ko / mediatek-drm-panel-drv.ko / mtk_panel_ext.ko
```

## 2. 时序结构

`readelf -sW` 取符号，`.rodata` 的 sh_offset 加符号值即文件偏移：

```python
import struct
ko  = open('panel-l16-42-02-0a-dsc-vdo.ko','rb').read()
off = 0x6c600 + 0xb88          # .rodata + mode_144hz
print(struct.unpack_from('<i9H', ko, off))
# (414040, 1080, 1110, 1120, 1132, 0, 2460, 2520, 2528, 2540)
```

字段顺序（`drm_display_mode` 变体，没有 name 字段）：

```
clock, hdisplay, hsync_start, hsync_end, htotal, hskew,
vdisplay, vsync_start, vsync_end, vtotal
```

各档实测值：

| 档位 | clock | hsync_start/end | htotal | vsync_start/end | vtotal |
|---|---|---|---|---|---|
| 30 | 326941 | 1408/1418 | 1430 | 7601/7609 | 7621 |
| 48 | 326933 | 1408/1418 | 1430 | 4743/4751 | 4763 |
| 50 | 326898 | 1408/1418 | 1430 | 4552/4560 | 4572 |
| 60 | 326898 | 1408/1418 | 1430 | 3810/3818 | 3830 |
| 90 | 326898 | 1408/1418 | 1430 | 2520/2528 | 2540 |
| 120 | 375514 | 1210/1220 | 1232 | 2520/2528 | 2540 |
| 144 | 414040 | 1110/1120 | 1132 | 2520/2528 | 2540 |

注意 30/48/50/60/90 用 htotal 1430，120 用 1232，144 用 1132。
**新增档位一律沿用 144 的 1132 × 2540**，因为 `ext_params_144hz` 里的 DDIC 寄存器是按这套消隐写的。

## 3. 白名单判定

第一次只改 clock 的结果：屏幕成为 165 Hz，但触摸死，音量/电源键正常 → 系统活着，是面板驱动的 mode_change 被拒。

日志（`dmesg`）：

```
[DISP]mtk_dsi_mode_change_index, error:not support dst mode:1
```

三个时间点各一条（217.970 / 222.202 / 230.279），对应三次切换。

### 反汇编

```python
import capstone
md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
for i in md.disasm(ko[0x1000+0xc70: 0x1000+0xc70+376], 0xc70):
    print(hex(i.address), i.mnemonic, i.op_str)
```

注意 ko 是用重定位表的（文件中 adrp/add 后头都是 0），所以看 `readelf -rW` 才能知道到底引用了哪个符号。
`lcm_get_modes` 里 7 个 `drm_mode_duplicate` 的重定位依次指向
`.rodata+8b8 / +930 / +9a8 / +a20 / +a98 / +b10 / +b88`，恰好就是 30/48/50/60/90/120/144。

`mtk_panel_ext_param_set` 是一条 `cmp w0, #0x1e / #0x30 / #0x32 / #0x3c / #0x5a / #0x78 / #0x90` 的比较链，
全不匹配就落到 `0xde0: mov w0,#1; ret` —— 注意它**直接返回 1，连 ext_params 指针都没设**，于是后续用到空指针/旧值，DDIC 时序错乱，触摸中断也没恢复。

`mode_switch`（@0xde8，1420 字节）只认 90/120/144，否则 `0xe78: mov w0,#1`。

### 补丁

跳进 144 的分支即可：

| 位置 | 原指令 | 补丁 | 说明 |
|---|---|---|---|
| 0xde0 | `20 00 80 52` (`mov w0,#1`) | `f2 ff ff 17` (`b 0xda8`) | (0xda8-0xde0)/4 = -14 = 0xFFFFFFF2 |
| 0xe78 | `20 00 80 52` | `79 00 00 14` (`b 0x105c`) | (0x105c-0xe78)/4 = +0x79 |

两个面板模块的这两处**代码地址完全相同**，所以同一份补丁值通用。

> 踩过的坑：第一次按 `.rodata` 的偏移去改 `.text`，忘了加 0x1000，补丁打到别处，开机断言 0x0。

## 4. 用户态的两道坎

### 4.1 下拉菜单白名单

`/product/etc/device_features/xagapro.xml`：

```xml
<integer-array name="fpsList">
    <item>144</item>
    <item>90</item>
    <item>60</item>
</integer-array>
<integer name="defaultFps">60</integer>
```

只改硬件不改这里，设置里看不到新档位。用 KernelSU 模块 bind mount 覆盖（`module/`），`chcon` 要拄原文件的 SELinux 上下文。

### 4.2 浮点精确比较

这是 180 Hz 失败的唯一原因。SF 的换算链：

```
vrefresh = round(clock*1000/(htotal*vtotal))      整数
period   = round(1e9/vrefresh)                    整数 ns
fps      = float32(1e9/period)
```

`SurfaceFlinger` 的 `VSYNC period` 就是那个 `period`，`dumpsys display` 的 `mActiveSfDisplayMode.refreshRate` 是 `fps`。

MIUI 设置和 `DisplayManagerService` 的匹配都是 `mode.getRefreshRate() == 目标值`（浮点 `==`）：

- 165：`1e9/6060606 = 165.0000016`，float32 舍入到 **165.0** → 命中
- 180：`1e9/5555556 = 179.999986`，float32 是 **179.99998** → 不命中，静默退回上一个模式
- `cmd display set-user-preferred-display-mode 1080 2460 180` 强制设置也无效
- 连 `179.99998` 这种真值传进去也不生效（服务端还会再取整一次）

能精确往返的整数（150~200）：

```
150 153 155 157 158 159 160 161 164 165 167 168 169 170 171 173 176 179 181 183 186 188 190
```

验证脚本：

```python
import numpy as np
for R in range(150, 201):
    p = round(1e9/R)
    if np.float32(1e9/p) == np.float32(R):
        print(R)
```

## 5. 链路余量怎么算

日志里 `mtk_dsi_set_mmclk_by_datarate_V2, data_rate=1100, mmclk=248` → 4 lane × 1.1 Gbps。

DSC 按 8bpp 算：

```
单 lane = clock(MHz) × 8 ÷ 4
165 → 474.4 × 2 = 0.949 Gbps/lane   (86%)
176 → 506.0 × 2 = 1.012 Gbps/lane   (92%)
183 → 526.2 × 2 = 1.052 Gbps/lane   (95.6%)  ← 开始偶发卡顿
190 → 546.3 × 2 = 1.093 Gbps/lane   (99%)     ← 基本必炸
```

`ext_params_*hz` 每个 60408 字节（在 `.data`），头部两个常量 `(550, 1100)` 对应 `data_rate`，其余绝大部分是 0。
**里面找不到 DSC PPS**，所以 bpp 无法直接读出，上面按 8bpp 估。

DDIC 行时间：`1 / (fps × 2540)`，165 → 2.39 µs，183 → 2.15 µs。低于 2.2 µs 后这块屏开始不稳。

## 6. 打包格式

- ramdisk：LZ4 **legacy frame**，magic `02 21 4c 18`，每块 4 字节小端长度 + block，8 MB 分块，无终止零块
- 重压：`lz4.block.compress(data, mode='high_compression', compression=12, store_size=False)`
- cpio：newc（`070701`），等长替换要保 4 字节对齐
- vendor_boot 头：只改 offset 24 的 `vendor_ramdisk_size`，其余原样回抄；表区与 dtb 之间的对齐填充按原厂布局保留

> 踩过的坑：早期版本按 AOSP 的字段偏移写了 `vendor_ramdisk_table_size / entry_num / entry_size`，
> 实际这块 MTK 头排布不同（在 2112/2116/2120），四个 dword 整体前移了 4 字节。bootloader 不读这些字段，
> 所以照样能开机，但仓库里的脚本已经改成原样回抄，与出厂镜像的差异只剩 ramdisk 长度。

## 7. 工具

```bash
pip install lz4 capstone
python3 tools/patch_vendor_boot.py -i vendor_boot.img -o out.img -p tools/profiles/xagapro.json
```
