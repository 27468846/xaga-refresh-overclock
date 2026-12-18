#!/system/bin/sh
# 用 bind mount 覆盖 MIUI 的 fpsList 白名单, 让设置里能选到新档位。
# 只影响 UI 列表, 真正的硬件上限由 vendor_boot 里的面板时序决定。
MODDIR=${0%/*}
SRC=/product/etc/device_features/xagapro.xml
[ -f "$SRC" ] || SRC=/system/product/etc/device_features/xagapro.xml
[ -f "$SRC" ] || exit 0

TGT="$MODDIR/fpslist.xml"

# 重写 fpsList 数组, 其余内容保持不变
awk '
/<integer-array name="fpsList">/ && !done {
  print
  print "            <item>176</item>"
  print "            <item>165</item>"
  print "            <item>90</item>"
  print "            <item>60</item>"
  print "            <item>50</item>"
  print "            <item>48</item>"
  print "            <item>30</item>"
  done=1; skip=1; next
}
skip && /<\/integer-array>/ { print; skip=0; next }
skip { next }
{ print }
' "$SRC" > "$TGT"

# 开机先进 165, 避免重启就撞上最高档
sed -i 's|<integer name="defaultFps">60</integer>|<integer name="defaultFps">165</integer>|' "$TGT"

# SELinux 上下文要从原文件抄, 否则 bind mount 后读不到
CTX=$(ls -Zd "$SRC" 2>/dev/null | awk '{print $1}')
chown 0:0 "$TGT"; chmod 0644 "$TGT"
[ -n "$CTX" ] && chcon "$CTX" "$TGT" 2>/dev/null

mount --bind "$TGT" "$SRC" 2>/dev/null || mount -o bind "$TGT" "$SRC" 2>/dev/null

if mount | grep -q "device_features/xagapro.xml"; then
  echo "fpslist overlay OK" > /data/local/tmp/fpslist.log
  grep -A9 'name="fpsList"' "$TGT" >> /data/local/tmp/fpslist.log
else
  echo "fpslist overlay FAILED" > /data/local/tmp/fpslist.log
fi
