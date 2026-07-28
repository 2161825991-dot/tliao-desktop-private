#!/usr/bin/env bash
# t聊 防篡改自检脚本
# 在每次运行前校验关键文件的 SHA256，发现篡改拒绝启动。
# 仅用于防盗版检测，不触碰任何用户数据。

set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
MANIFEST="$ROOT/build/product/manifest.sha256"

if [[ ! -f "$MANIFEST" ]]; then
  echo "[t聊 防篡改] 找不到校验清单，跳过自检" >&2
  exit 0
fi

FAILED=0
while IFS='  ' read -r expected_hash filename; do
  filename="${filename#\*}"
  [[ -z "$filename" ]] && continue
  target="$ROOT/$filename"
  if [[ ! -f "$target" ]]; then
    echo "[t聊 防篡改] 文件缺失: $filename" >&2
    FAILED=1
    continue
  fi
  actual=$(shasum -a 256 "$target" | awk '{print $1}')
  if [[ "$actual" != "$expected_hash" ]]; then
    echo "[t聊 防篡改] 校验失败: $filename" >&2
    echo "  期望: $expected_hash" >&2
    echo "  实际: $actual" >&2
    FAILED=1
  fi
done < "$MANIFEST"

if [[ $FAILED -eq 1 ]]; then
  echo "" >&2
  echo "════════════════════════════════════════════" >&2
  echo "  t聊 完整性校验失败" >&2
  echo "  软件可能已被篡改，拒绝启动" >&2
  echo "  请从官方渠道重新下载安装" >&2
  echo "════════════════════════════════════════════" >&2
  exit 1
fi

echo "[t聊 防篡改] 自检通过" >&2
exit 0
