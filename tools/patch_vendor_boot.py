#!/usr/bin/env python3
"""
从原厂 vendor_boot.img 生成刷新率超频镜像。

用法:
    python3 patch_vendor_boot.py -i vendor_boot.img -o vendor_boot_176.img \\
            -p profiles/xagapro.json

依赖: lz4  (pip install lz4)

原理见 docs/reverse-notes.md:
  1. 解出 first-stage ramdisk (LZ4 legacy frame) -> cpio(newc)
  2. 在面板 ko 的 .rodata 里定位 drm_display_mode 时序结构, 改写 clock
  3. 在 .text 里把"未知刷新率 -> 返回失败"的两处分支改成"跳到 144 分支"
  4. 重新打包 ramdisk, 按原厂头字段重建 vendor_boot
"""
import argparse
import hashlib
import json
import struct
import sys

try:
    import lz4.block
except ImportError:  # pragma: no cover
    sys.exit("缺少依赖: pip install lz4")

PAGE = 4096
MAGIC = b"VNDRBOOT"
LZ4_MAGIC = b"\x02\x21\x4c\x18"
MODE_FMT = "<i9H"          # clock, hdisplay, hsync_start, hsync_end, htotal,
                           # hskew, vdisplay, vsync_start, vsync_end, vtotal
MOV_W0_1 = 0x52800020      # mov w0, #1  (白名单失败点)


# ---------------------------------------------------------------- vendor_boot
def read_header(buf):
    """只相信三件事: magic / page_size / ramdisk_size, 其余原样回抄。

    MTK 的 vendor_boot 头尾部字段排布和 AOSP 不完全一致, 所以除了 ramdisk
    长度以外一个字节都不改, 这样生成的镜像与出厂镜像的差异降到最小。
    """
    if buf[:8] != MAGIC:
        sys.exit("不是 vendor_boot 镜像 (magic 不符)")
    return {
        "page_size": struct.unpack_from("<I", buf, 12)[0] or PAGE,
        "ramdisk_size": struct.unpack_from("<I", buf, 24)[0],
        "header": bytes(buf[:2128]),
    }


def split_image(buf, h):
    page = h["page_size"]
    rs = h["ramdisk_size"]
    dtb_size = struct.unpack_from("<I", buf, 2100)[0]
    ramdisk = buf[page:page + rs]
    dtb_off = (page + rs + page - 1) // page * page
    tail = buf[page + rs:dtb_off]          # ramdisk 表 + 对齐填充, 原样保留
    dtb = buf[dtb_off:dtb_off + dtb_size]
    return ramdisk, tail, dtb, dtb_off


def build_image(h, ramdisk, tail, dtb, total_size):
    page = h["page_size"]
    hdr = bytearray(h["header"])
    struct.pack_into("<I", hdr, 24, len(ramdisk))   # 唯一改动的头字段

    img = bytearray(hdr) + b"\0" * (page - len(hdr)) + ramdisk + tail
    img += b"\0" * ((-len(img)) % page)
    img += dtb
    img += b"\0" * ((-len(img)) % page)
    if len(img) < total_size:
        img += b"\0" * (total_size - len(img))
    return bytes(img)


# --------------------------------------------------------------------- lz4
def lz4_unpack(data):
    if data[:4] != LZ4_MAGIC:
        sys.exit("ramdisk 不是 LZ4 legacy frame")
    i, out = 4, bytearray()
    while i + 4 <= len(data):
        size = struct.unpack_from("<I", data, i)[0]
        i += 4
        if size == 0:
            break
        out += lz4.block.decompress(data[i:i + size], uncompressed_size=8 << 20)
        i += size
    return bytes(out)


def lz4_pack(data):
    frame = bytearray(LZ4_MAGIC)
    for s in range(0, len(data), 8 << 20):
        block = lz4.block.compress(bytes(data[s:s + (8 << 20)]),
                                   mode="high_compression",
                                   compression=12, store_size=False)
        frame += struct.pack("<I", len(block)) + block
    return bytes(frame)


# -------------------------------------------------------------------- cpio
def cpio_entries(buf):
    """遍历 newc cpio, 产出 (name, data_off, size, hdr_off)"""
    i = 0
    while i + 110 <= len(buf):
        if buf[i:i + 6] != b"070701":
            break
        f = [int(buf[i + 6 + 8 * k:i + 14 + 8 * k], 16) for k in range(13)]
        size, namesize = f[6], f[11]
        name = buf[i + 110:i + 110 + namesize - 1].decode("utf-8", "replace")
        data = (i + 110 + namesize + 3) & ~3
        yield name, data, size, i
        if name == "TRAILER!!!":
            break
        i = (data + size + 3) & ~3


# --------------------------------------------------------------------- ELF
class Elf:
    """最小 ELF64 解析: 只取节区表与符号表"""

    def __init__(self, data):
        if data[:4] != b"\x7fELF" or data[4] != 2:
            sys.exit("不是 ELF64")
        self.e_shoff = struct.unpack_from("<Q", data, 0x28)[0]
        self.e_shentsize = struct.unpack_from("<H", data, 0x3A)[0]
        self.e_shnum = struct.unpack_from("<H", data, 0x3C)[0]
        self.e_shstrndx = struct.unpack_from("<H", data, 0x3E)[0]
        self.sections = []
        for i in range(self.e_shnum):
            off = self.e_shoff + i * self.e_shentsize
            (name, typ, flags, addr, offset, size, link, info, align,
             entsize) = struct.unpack_from("<IIQQQQIIQQ", data, off)
            self.sections.append(dict(name_off=name, type=typ, addr=addr,
                                      offset=offset, size=size, link=link,
                                      entsize=entsize))
        shstr = self.sections[self.e_shstrndx]
        self.shstr = data[shstr["offset"]:shstr["offset"] + shstr["size"]]
        for s in self.sections:
            s["name"] = self._str(self.shstr, s["name_off"])
        self.symtab = {}
        for s in self.sections:
            if s["type"] != 2:          # SHT_SYMTAB
                continue
            strtab = self.sections[s["link"]]
            strs = data[strtab["offset"]:strtab["offset"] + strtab["size"]]
            for i in range(s["size"] // 24):
                o = s["offset"] + i * 24
                st_name, st_info, st_other, st_shndx, st_value, st_size = \
                    struct.unpack_from("<IBBHQQ", data, o)
                if st_name and st_shndx:
                    self.symtab[self._str(strs, st_name)] = (st_value, st_shndx)

    @staticmethod
    def _str(tab, off):
        end = tab.find(b"\0", off)
        return tab[off:end].decode("utf-8", "replace")

    def file_offset(self, sym):
        if sym not in self.symtab:
            return None
        value, shndx = self.symtab[sym]
        sec = self.sections[shndx]
        return sec["offset"] + (value - sec["addr"])


# ------------------------------------------------------------------ patcher
def patch_ko(ko, profile, log):
    elf = Elf(ko)
    buf = bytearray(ko)

    # 1. 时序结构
    for m in profile.get("modes", []):
        off = elf.file_offset(m["symbol"])
        if off is None:
            log.append("  ! 找不到符号 %s" % m["symbol"])
            continue
        cur = struct.unpack_from(MODE_FMT, buf, off)
        src = cur
        if m.get("timing_from"):
            src = struct.unpack_from(MODE_FMT, buf,
                                     elf.file_offset(m["timing_from"]))
        struct.pack_into(MODE_FMT, buf, off, m["clock"], *src[1:])
        log.append("  %-16s clock %d -> %d  (%.5f Hz -> %.5f Hz)"
                   % (m["symbol"], cur[0], m["clock"],
                      cur[0] * 1000.0 / (cur[4] * cur[9]),
                      m["clock"] * 1000.0 / (src[4] * src[9])))

    # 2. 白名单分支
    for t in profile.get("text_patches", []):
        base = elf.file_offset(t["symbol"])
        if base is None:
            log.append("  ! 找不到符号 %s" % t["symbol"])
            continue
        off = base + t["offset"]
        old = struct.unpack_from("<I", buf, off)[0]
        new = int(t["bytes"], 16)
        if old == new:
            log.append("  %s+0x%x 已是补丁值, 跳过" % (t["symbol"], t["offset"]))
        elif old != MOV_W0_1:
            log.append("  ! %s+0x%x 预期 0x%08x, 实际 0x%08x, 已跳过"
                       % (t["symbol"], t["offset"], MOV_W0_1, old))
        else:
            struct.pack_into("<I", buf, off, new)
            log.append("  %s+0x%x  0x%08x -> 0x%08x"
                       % (t["symbol"], t["offset"], old, new))
    return bytes(buf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-i", "--input", required=True, help="原厂 vendor_boot.img")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("-p", "--profile", required=True, help="设备档案 JSON")
    args = ap.parse_args()

    profile = json.load(open(args.profile, encoding="utf-8"))
    print("设备档案: %s (%s)" % (profile.get("model"), profile.get("device")))

    src = open(args.input, "rb").read()
    h = read_header(src)
    ramdisk_lz4, tail, dtb, _ = split_image(src, h)
    ramdisk = lz4_unpack(ramdisk_lz4)
    print("ramdisk: %d 字节 (解压后)" % len(ramdisk))

    targets = set(profile["panel_modules"])
    blobs = {}
    for name, off, size, _ in cpio_entries(ramdisk):
        if name in targets:
            blobs[name] = ramdisk[off:off + size]
    for t in targets:
        if t not in blobs:
            sys.exit("ramdisk 里找不到 %s" % t)

    log = []
    for name, blob in blobs.items():
        log.append(name)
        blobs[name] = patch_ko(blob, profile, log)
    print("\n".join(log))

    # 重建 cpio: 等长替换
    out = bytearray(ramdisk)
    for name, off, size, _ in cpio_entries(ramdisk):
        if name in blobs:
            new = blobs[name]
            if len(new) != size:
                sys.exit("%s 长度变化, 不支持" % name)
            out[off:off + size] = new
    out = bytes(out)

    packed = lz4_pack(out)
    total = len(src)
    img = build_image(h, packed, tail, dtb, total)
    if len(img) != total:
        sys.exit("镜像长度异常: %d != %d" % (len(img), total))
    open(args.output, "wb").write(img)

    # 自校验: 反解一次确认补丁在位
    chk_lz4, _, dtb2, _ = split_image(img, read_header(img))
    assert lz4_unpack(chk_lz4) == out, "ramdisk 回读不一致"
    assert dtb2 == dtb, "dtb 不一致"

    print("\n输出: %s (%d 字节)" % (args.output, len(img)))
    print("sha256: %s" % hashlib.sha256(img).hexdigest())


if __name__ == "__main__":
    main()
