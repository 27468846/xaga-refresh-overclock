# xaga 屏幕刷新率超频（144 → 165 / 176 Hz）

红米 Note 11T Pro+（天玑 8100 / MT6895，代号 `xaga` / `xagapro`）的屏幕原厂最高 144 Hz。
这个仓库记录把它推到 **165 Hz（长期稳定）** 和 **176 Hz（已验证可跑）** 的完整方法、模块源码和镜像生成脚本。

> 不是改设置里的数字。改的是 vendor_boot 里面板驱动的时序表，屏幕真的按新的行频扫描。

## 支持情况

| 机型 | 代号 | 系统 | 内核 | 结论 |
|---|---|---|---|---|
| Redmi Note 11T Pro+ | `xagapro` | MIUI 14 `V14.0.7.0.TLOCNXM` (Android 13) | 5.10.168-android12-9 | ✅ 已在实机验证 |
| Redmi Note 11T Pro | `xaga` | 同代 MIUI 14 | 5.10.x | ⚠️ 未验证，面板 ko 可能不同 |
| 其它 MTK + DRM 面板机型 | — | — | — | ⚠️ 原理通用，需按「适配新机型」重新算参数 |

**165 Hz** 已连续使用验证：切换不重启、不黑屏、不花屏，`dmesg | grep -c "not support dst mode"` 恒为 0，`underrun` 恒为 0。
**176 Hz** 已验证可正常驱动显示，链路占用 92%。
**183 Hz** 能跑起来但偶发卡顿（链路 95.6% + DDIC 行时间 2.15 µs，已到物理边缘）。
**180 Hz 不可用**，原因见下面「为什么偏偏是 180 不行」。

## 结果对照

| 目标 | 像素时钟 | htotal × vtotal | 链路占用(8bpp) | 状态 |
|---|---|---|---|---|
| 144 原厂 | 414040 kHz | 1132 × 2540 | 75% | 出厂 |
| **165** | 474421 kHz | 1132 × 2540 | 86% | ✅ 稳定 |
| **176** | 506049 kHz | 1132 × 2540 | 92% | ✅ 可跑 |
| 183 | 526176 kHz | 1132 × 2540 | 95.6% | ⚠️ 偶发卡顿 |
| 180 | 517550 kHz | 1132 × 2540 | 94% | ❌ 用户态匹配不上 |

时钟公式：`clock(kHz) = fps × htotal × vtotal ÷ 1000`，本屏 `htotal × vtotal = 2,875,280`。
**htotal / vtotal 千万别动**——DDIC 的寄存器来自 `ext_params_144hz`，像素时序必须和它完全一致，只改 clock。

## 原理（三步）

### 1. 时序在 vendor_boot，不在 boot.img

`boot.img` 里的 kernel 不含显示驱动。全部 199 个 ko 在 **vendor_boot 的 first-stage ramdisk**（`lib/modules/`）。

面板时序在 `panel-l16-42-02-0a-dsc-vdo.ko`（和备用 `panel-l16-36-02-0b-dsc-vdo.ko`）的 `.rodata` 里，符号 `mode_30hz / mode_48hz / mode_50hz / mode_60hz / mode_90hz / mode_120hz / mode_144hz`，每个 120 字节：

```
前 22 字节 = struct.pack('<i9H')
clock, hdisplay, hsync_start, hsync_end, htotal, hskew, vdisplay, vsync_start, vsync_end, vtotal
```

144 Hz 那档原本是 `(414040, 1080, 1110, 1120, 1132, 0, 2460, 2520, 2528, 2540)`。
把 clock 换成 474421 就是 165 Hz。

### 2. 面板驱动有白名单，不过就挂触摸

只改 clock，屏幕会显示新刷新率，但**触摸立刻失效**（音量键、电源键正常，说明系统没死）。日志里：

```
[DISP]mtk_dsi_mode_change_index, error:not support dst mode:1
```

反汇编两个面板 ko，找到两处「只认 30/48/50/60/90/120/144」的判断，地址在两个模块里完全相同：

| 函数 | 地址 | 失败点 | 行为 | 补丁 |
|---|---|---|---|---|
| `mtk_panel_ext_param_set` | @0xc70 | @0xde0 | 未知刷新率 → `mov w0,#1; ret`，**完全不设 ext_params 指针** | `0x52800020` → `0x17FFFFF2`（`b 0xda8`，跳到 144 参数分支） |
| `mode_switch` | @0xde8 | @0xe78 | 未知刷新率 → 返回失败 | `0x52800020` → `0x14000079`（`b 0x105c`，跳到 144 切换分支） |

每个模块 8 字节。补完之后任何未知刷新率都会回退到 144 那套参数，触摸恢复正常、无需重启。

### 3. 为什么偏偏是 180 不行

这里是最反直觉的一段。SurfaceFlinger 上报刷新率不是拿时钟直接除：

```
vrefresh(整数) = round(clock × 1000 / (htotal × vtotal))
period_ns      = round(1e9 / vrefresh)
fps            = float32(1e9 / period_ns)
```

而 MIUI 设置和 `cmd display set-user-preferred-display-mode` 都用 **`==` 精确比较**浮点：

- 165 → `1e9/6060606 = 165.0000016` → float32 正好是 **165.0** ✅
- 180 → `1e9/5555556 = 179.999986` → float32 是 **179.99998** ❌ 永远匹配不上，静默退回 165

150~200 之间能精确往返的整数只有：

```
150 153 155 157 158 159 160 161 164 165 167 168 169 170 171 173 176 179 181 183 186 188 190
```

180 / 182 / 184 全落在空隙里。**要加档位，只能挑这个表里的数。**

## 配套模块（下拉菜单里的档位）

`/product/etc/device_features/xagapro.xml` 第 455 行 `fpsList` 原本只有 144/90/60，所以设置里只显示这三档。
用 KernelSU 模块 bind mount 覆盖这个 XML 就行（`module/`）——这部分**只影响 UI 列表，不影响硬件上限**。

当前版本：`176/165/90/60/50/48/30`，`defaultFps=165`（开机先保证安全档）。

## 用法

### 准备

```bash
pip install lz4
# 从你的手机提取同版本的出厂 vendor_boot
adb shell dd if=/dev/block/by-name/vendor_boot_a of=/sdcard/vendor_boot.img
adb pull /sdcard/vendor_boot.img
```

### 生成镜像

```bash
python3 tools/patch_vendor_boot.py \
        -i vendor_boot.img \
        -o vendor_boot_176.img \
        -p tools/profiles/xagapro.json
```

脚本会：解 LZ4 → 拆 cpio → 定位符号改 clock → 打两处白名单补丁 → 重打包 → 回读自校验 → 打印 sha256。
只改头里的 ramdisk 长度，其它头字段原样回抄，与出厂镜像的差异降到最小。

### 刷入

```bash
# 1. 先装模块（KernelSU / SukiSU 里安装 module 目录打包的 zip），重启
# 2. 再刷 vendor_boot
adb push vendor_boot_176.img /sdcard/Download/
adb shell 'S=$(getprop ro.boot.slot_suffix); \
  dd if=/sdcard/Download/vendor_boot_176.img of=/dev/block/by-name/vendor_boot$S bs=1M && sync'
# 3. 重启
```

手机上用 MT 管理器终端也行（注意别用 `su -c`，MT 不支持，直接在 root shell 里跑）。

### 验证

```bash
dumpsys SurfaceFlinger | grep -m1 "VSYNC period"   # 176 → 5681818 ns
dumpsys display | grep -m1 mActiveSfDisplayMode
dmesg | grep -c "not support dst mode"            # 必须 0
dmesg | grep -ci underrun                         # 必须 0
```

周期对照：`6060606`=165、`5681818`=176、`5464481`=183、`5555556`=180（不可达）

### 回滚

```bash
adb shell 'S=$(getprop ro.boot.slot_suffix); \
  dd if=/sdcard/img/vendor_boot.img of=/dev/block/by-name/vendor_boot$S bs=1M && sync'
```

模块回滚：`touch /data/adb/modules/xaga_fpslist/disable` 后重启。

## 适配新机型

1. 解出 vendor_boot，把 ramdisk 里的 `lib/modules/` 全部提出，找 `panel-*.ko`（一般两个，对应两个面板供应商）
2. `readelf -sW panel-xxx.ko | grep mode_` 找 `mode_144hz` 之类符号，按 ELF 节区偏移算出文件偏移，读出那 22 字节
3. 用 `capstone` 反汇编 `lcm_get_modes` 和 `mtk_panel_ext_param_set` / `mode_switch`，找「比较链 + `mov w0,#1; ret`」的失败分支，算好跳转目标，编码成新指令
4. 写一份 `tools/profiles/<你机型>.json`（格式照抄 `xagapro.json`：符号名 + 相对函数起点的偏移 + 4 字节补丁值 + 各档 clock）
5. 挑一个**能精确往返**的刷新率（见上面那张整数表），用 `fps × htotal × vtotal ÷ 1000` 算 clock，跑脚本

细节和反汇编过程见 [docs/reverse-notes.md](docs/reverse-notes.md)。

## 风险

- 改 vendor_boot 出错会**无法开机**，但不动 boot/vbmeta 的话一般能进 fastboot 重新刷回
- 166~190 Hz 区间都超出原厂设计，长期可靠性未知；屏幕是 LCD，烧屏风险不存在，但 TCSS/DDIC 寿命无法保证
- 刷新率越高越费电、越热，A78 双大核基本全程在线
- 自担风险，出问题先回滚出厂镜像

## 目录

```
module/                      KernelSU 模块（fpsList 白名单）
tools/patch_vendor_boot.py   镜像生成脚本
tools/profiles/xagapro.json  本机参数
docs/reverse-notes.md        逆向笔记（符号、偏移、字节）
CHANGELOG.md                 版本记录
```

## 免责

仅供个人设备研究。原厂 `vendor_boot.img` 涉及厂商版权，本仓库不提供，请自行从自己的设备提取。
