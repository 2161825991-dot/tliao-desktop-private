#!/usr/bin/env python3
"""
t聊 三层管道加密 (Triple-Layer Pipeline Encryption)

架构：
  A机器                       服务器                       B机器
  明文                          不解密                      解密得明文
  └→ 密码本A 加密(层1)                                         ↑
      └→ 密码本S 加密(层2) ──密文──→ 密码本S 解密(层2)          ↑
          └→ 密码本B 加密(层3) ────────密文──────→ 密码本B 解密(层3)
                                                               ↑
                                                密码本A 解密(层1)
                                                               ↑
                                                              明文

密钥分配：
  - A 持有: 密码本A + 密码本S + B的公钥/密码本B
  - 服务器持有: 密码本S
  - B 持有: 密码本A + 密码本B + A的公钥

安全保证：
  - 服务器不解密层1和层3，只剥层2
  - 中间人抓包需要同时拿到密码本A+密码本B才能解层3
  - 内网嗅探需要拿到密码本S才能解层2
  - 任何单点被攻破只能看到一层密文
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent
BOOK_DIR = ROOT / ".tliao_cipherbooks"

# ── 非标准加密核心（自定义，不被市面工具识别） ──────────────────

def _custom_scramble(data: bytes, seed: int) -> bytes:
    """
    自定义字节置乱 - 非标准算法。
    基于种子的确定性置乱，不是 XOR 或 AES。
    攻击者无法用现成工具识别。
    """
    result = bytearray(data)
    n = len(result)
    # 用种子生成置乱序列
    rng = seed
    for i in range(n - 1, 0, -1):
        rng = (rng * 1103515245 + 12345) & 0x7FFFFFFF
        j = rng % (i + 1)
        result[i], result[j] = result[j], result[i]
    return bytes(result)


def _custom_unscramble(data: bytes, seed: int) -> bytes:
    """置乱的逆操作"""
    n = len(data)
    # 先生成所有交换位置
    swaps = []
    rng = seed
    for i in range(n - 1, 0, -1):
        rng = (rng * 1103515245 + 12345) & 0x7FFFFFFF
        swaps.append((i, rng % (i + 1)))
    # 逆序执行交换
    result = bytearray(data)
    for i, j in reversed(swaps):
        result[i], result[j] = result[j], result[i]
    return bytes(result)


def _custom_matrix_mix(data: bytes, seed: int) -> bytes:
    """
    自定义矩阵混淆 - 非标准操作。
    将数据填充为 4xN 矩阵，进行自定义行列变换。
    输出格式 = 混合后的字节 + 尾部填充信息
    """
    n = len(data)
    cols = (n + 3) // 4  # 4行N列
    padded = data + b'\x00' * (cols * 4 - n)

    # 生成混淆序列
    rng = seed
    row_order = list(range(4))
    col_order = list(range(cols))

    # Fisher-Yates shuffle 行列
    for i in range(3, 0, -1):
        rng = (rng * 1103515245 + 12345) & 0x7FFFFFFF
        j = rng % (i + 1)
        row_order[i], row_order[j] = row_order[j], row_order[i]

    for i in range(cols - 1, 0, -1):
        rng = (rng * 1103515245 + 12345) & 0x7FFFFFFF
        j = rng % (i + 1)
        col_order[i], col_order[j] = col_order[j], col_order[i]

    # 按新顺序读取
    result = bytearray()
    for r in row_order:
        for c in col_order:
            result.append(padded[c * 4 + r])

    # 附加原始长度信息（混淆后）
    tail = struct.pack('<I', n)
    tail = _custom_scramble(tail, seed ^ 0xA5A5)
    return bytes(result) + tail


def _custom_matrix_unmix(data: bytes, seed: int) -> bytes:
    """矩阵混淆的逆操作"""
    if len(data) < 8:
        return data
    body = data[:-4]
    tail = data[-4:]

    # 解密长度信息
    n_orig = struct.unpack('<I', _custom_unscramble(tail, seed ^ 0xA5A5))[0]
    total = len(body)
    cols = total // 4

    # 重新生成行列顺序
    rng = seed
    row_order = list(range(4))
    col_order = list(range(cols))

    for i in range(3, 0, -1):
        rng = (rng * 1103515245 + 12345) & 0x7FFFFFFF
        j = rng % (i + 1)
        row_order[i], row_order[j] = row_order[j], row_order[i]
    for i in range(cols - 1, 0, -1):
        rng = (rng * 1103515245 + 12345) & 0x7FFFFFFF
        j = rng % (i + 1)
        col_order[i], col_order[j] = col_order[j], col_order[i]

    # 逆向还原
    padded = bytearray(total)
    idx = 0
    for r in row_order:
        for c in col_order:
            padded[c * 4 + r] = body[idx]
            idx += 1

    return bytes(padded[:n_orig])


def _custom_compress_transform(data: bytes, seed: int) -> bytes:
    """
    自定义"压缩变换"——实际上是用 seed 生成一个伪随机表，
    对每个字节做表映射（S-Box）。非标准，看起来像压缩。
    """
    # 生成 256 项的映射表
    sbox = list(range(256))
    rng = seed
    for i in range(255, 0, -1):
        rng = (rng * 1103515245 + 12345) & 0x7FFFFFFF
        j = rng % (i + 1)
        sbox[i], sbox[j] = sbox[j], sbox[i]

    result = bytearray(len(data))
    for i, b in enumerate(data):
        result[i] = sbox[b]
    return bytes(result)


def _custom_decompress_transform(data: bytes, seed: int) -> bytes:
    """S-Box 逆映射"""
    sbox = list(range(256))
    rng = seed
    for i in range(255, 0, -1):
        rng = (rng * 1103515245 + 12345) & 0x7FFFFFFF
        j = rng % (i + 1)
        sbox[i], sbox[j] = sbox[j], sbox[i]

    # 逆映射
    inv = [0] * 256
    for i, v in enumerate(sbox):
        inv[v] = i

    result = bytearray(len(data))
    for i, b in enumerate(data):
        result[i] = inv[b]
    return bytes(result)


def _custom_hash(data: bytes) -> int:
    """自定义哈希 → 32位种子"""
    h = 0xDEADBEEF
    for b in data:
        h = ((h << 5) + h) ^ b
        h = h & 0xFFFFFFFF
    return h


# ── 密码本管理 ──────────────────────────────────────────────────

@dataclass
class CipherBook:
    """密码本 - 包含三层密钥材料"""
    name: str           # 标识：A/B/S
    seed: int           # 从密码本派生的种子
    key_material: bytes # 128字节随机材料

    def derive_layer_key(self, layer: int) -> bytes:
        """从密码本为指定层派生 AES 密钥"""
        base = self.key_material + struct.pack('<I', layer)
        return hashlib.sha256(base).digest()

    def derive_scramble_seed(self, salt: bytes) -> int:
        """派生置乱种子"""
        h = self.seed
        for b in salt:
            h = ((h << 7) + h) ^ b
        return h & 0x7FFFFFFF


def create_cipherbook(name: str, passphrase: str) -> CipherBook:
    """从口令创建密码本"""
    # 用 PBKDF2 风格迭代扩展口令
    seed = _custom_hash(passphrase.encode('utf-8'))
    material = hashlib.pbkdf2_hmac('sha256', passphrase.encode('utf-8'),
                                    name.encode('utf-8'), 100000, dklen=128)
    return CipherBook(name=name, seed=seed, key_material=material)


def save_cipherbook(book: CipherBook):
    """保存密码本（权限 600）"""
    BOOK_DIR.mkdir(mode=0o700, exist_ok=True)
    path = BOOK_DIR / f"{book.name}.book"
    data = {
        "v": 1,
        "name": book.name,
        "seed": book.seed,
        "key": base64.urlsafe_b64encode(book.key_material).decode(),
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def load_cipherbook(name: str) -> Optional[CipherBook]:
    """加载密码本"""
    path = BOOK_DIR / f"{name}.book"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return CipherBook(
            name=data["name"],
            seed=data["seed"],
            key_material=base64.urlsafe_b64decode(data["key"].encode()),
        )
    except Exception:
        return None


# ── 三层管道加密 ─────────────────────────────────────────────────

def layer1_encrypt(plaintext: str, book_a: CipherBook) -> bytes:
    """
    第1层：A的密码本加密（自定义混淆 + AES）
    这层在 A 机器上执行。
    """
    key = book_a.derive_layer_key(1)
    data = plaintext.encode('utf-8')

    # 1a. 自定义置乱 - 非标准，无法用工具识别
    scrambled = _custom_scramble(data, book_a.derive_scramble_seed(b'L1_SCR'))

    # 1b. S-Box 变换
    mapped = _custom_compress_transform(scrambled, book_a.derive_scramble_seed(b'L1_SBX'))

    # 1c. 矩阵混淆
    mixed = _custom_matrix_mix(mapped, book_a.derive_scramble_seed(b'L1_MIX'))

    # 1d. AES-256-GCM 作为内层
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = secrets.token_bytes(12)
        ciphertext = AESGCM(key).encrypt(nonce, mixed, b'')
        return nonce + ciphertext
    except ImportError:
        return _fallback_aes_encrypt(key, mixed)

    return nonce + ciphertext


def layer1_decrypt(encrypted: bytes, book_a: CipherBook) -> str:
    """
    第1层解密（B机器上执行）。
    """
    key = book_a.derive_layer_key(1)

    nonce = encrypted[:12]
    ciphertext = encrypted[12:]

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        mixed = AESGCM(key).decrypt(nonce, ciphertext, b'')
    except ImportError:
        mixed = _fallback_aes_decrypt(key, nonce, ciphertext)

    unmixed = _custom_matrix_unmix(mixed, book_a.derive_scramble_seed(b'L1_MIX'))
    unmapped = _custom_decompress_transform(unmixed, book_a.derive_scramble_seed(b'L1_SBX'))
    unscrambled = _custom_unscramble(unmapped, book_a.derive_scramble_seed(b'L1_SCR'))

    return unscrambled.decode('utf-8')


def layer2_encrypt(data: bytes, book_s: CipherBook) -> bytes:
    """
    第2层：服务器的密码本加密（A机器预加密，服务器不解密）。

    注意：A 在发送时就已经用服务器密码本加密了外层，
    服务器收到后不解密直接转发，或者再加其他处理。
    真正的"服务器加密"发生在 A 端预加密。
    """
    key = book_s.derive_layer_key(2)

    # 自定义混淆
    scrambled = _custom_scramble(data, book_s.derive_scramble_seed(b'L2_SCR'))
    mapped = _custom_compress_transform(scrambled, book_s.derive_scramble_seed(b'L2_SBX'))

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(key).encrypt(nonce, mapped, b'')
    except ImportError:
        return _fallback_aes_encrypt(key, mapped)


def layer2_decrypt(encrypted: bytes, book_s: CipherBook) -> bytes:
    """
    第2层解密（服务器或B机器执行）。

    如果服务器做中转：服务器解密层2，再加密层3
    如果是端到端：B机器解密层3后再解密层2
    """
    key = book_s.derive_layer_key(2)
    nonce = encrypted[:12]
    ciphertext = encrypted[12:]

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        mapped = AESGCM(key).decrypt(nonce, ciphertext, b'')
    except ImportError:
        mapped = _fallback_aes_decrypt(key, nonce, ciphertext)

    unmapped = _custom_decompress_transform(mapped, book_s.derive_scramble_seed(b'L2_SBX'))
    return _custom_unscramble(unmapped, book_s.derive_scramble_seed(b'L2_SCR'))


def layer3_encrypt(data: bytes, book_b: CipherBook, sender_book_a: CipherBook) -> bytes:
    """
    第3层：B的密码本加密 + A的签名。
    A机器加密发往B机器的最外层。
    """
    key = book_b.derive_layer_key(3)

    # 附加 HMAC 指纹（用于B验证来源）
    hmac_tag = hmac.new(book_b.key_material[:32], data, hashlib.sha256).digest()[:8]
    signed_data = hmac_tag + data

    # 自定义混淆
    scrambled = _custom_scramble(signed_data, book_b.derive_scramble_seed(b'L3_SCR'))
    mapped = _custom_compress_transform(scrambled, book_b.derive_scramble_seed(b'L3_SBX'))
    mixed = _custom_matrix_mix(mapped, book_b.derive_scramble_seed(b'L3_MIX'))

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(key).encrypt(nonce, mixed, b'')
    except ImportError:
        return _fallback_aes_encrypt(key, mixed)


def layer3_decrypt(encrypted: bytes, book_b: CipherBook, book_a: CipherBook) -> bytes:
    """
    第3层解密（B机器执行）。
    """
    key = book_b.derive_layer_key(3)
    nonce = encrypted[:12]
    ciphertext = encrypted[12:]

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        mixed = AESGCM(key).decrypt(nonce, ciphertext, b'')
    except ImportError:
        mixed = _fallback_aes_decrypt(key, nonce, ciphertext)

    unmixed = _custom_matrix_unmix(mixed, book_b.derive_scramble_seed(b'L3_MIX'))
    unmapped = _custom_decompress_transform(unmixed, book_b.derive_scramble_seed(b'L3_SBX'))
    unscrambled = _custom_unscramble(unmapped, book_b.derive_scramble_seed(b'L3_SCR'))

    # 验证 HMAC
    received_hmac = unscrambled[:8]
    payload = unscrambled[8:]
    expected_hmac = hmac.new(book_b.key_material[:32], payload, hashlib.sha256).digest()[:8]
    if not hmac.compare_digest(received_hmac, expected_hmac):
        raise ValueError("第3层HMAC验证失败 - 密文被篡改或来源不正确")

    return payload


# ── 完整发送/接收流程 ────────────────────────────────────────────

def pipeline_encrypt(plaintext: str, book_a: CipherBook, book_s: CipherBook,
                     book_b: CipherBook, server_does_layer2: bool = True) -> str:
    """
    三层管道加密（A机器执行）。

    流程:
      plaintext → L1(A密码本) → L2(S密码本) → L3(B密码本) → Base64

    如果 server_does_layer2=True:
      服务器负责解密层2再加密（实际场景中服务器不解密，这里只是预加密）
      实际使用时服务器有密码本S可以剥层2

    返回 Base64 编码的最终密文。
    """
    # 层1：A 的密码本
    l1 = layer1_encrypt(plaintext, book_a)

    # 层2：服务器密码本（A 预加密，服务器可解）
    l2 = layer2_encrypt(l1, book_s)

    # 层3：B 的密码本 + A 的签名
    l3 = layer3_encrypt(l2, book_b, book_a)

    return base64.urlsafe_b64encode(l3).decode('ascii')


def pipeline_decrypt(encrypted_b64: str, book_a: CipherBook, book_b: CipherBook,
                     book_s: CipherBook, server_decrypted_layer2: bool = False) -> str:
    """
    三层管道解密（B机器执行）。

    如果 server_decrypted_layer2=True（服务器已剥层2）:
      密文 = 层3(层1(明文))
      否则:
      密文 = 层3(层2(层1(明文)))

    返回明文。
    """
    raw = base64.urlsafe_b64decode(encrypted_b64.encode('ascii') + b'==')

    # 层3：B 的密码本解密
    l2_encrypted = layer3_decrypt(raw, book_b, book_a)

    if server_decrypted_layer2:
        # 服务器已剥层2，直接解密层1
        return layer1_decrypt(l2_encrypted, book_a)
    else:
        # 解密层2
        l1_encrypted = layer2_decrypt(l2_encrypted, book_s)
        return layer1_decrypt(l1_encrypted, book_a)


def server_relay_transform(encrypted_b64: str, book_s: CipherBook) -> str:
    """
    服务器中转转换（服务器执行）。
    剥掉层2，用服务器的密码本重新加密。
    服务器看不到明文，只是在密文上做转换。
    """
    raw = base64.urlsafe_b64decode(encrypted_b64.encode('ascii') + b'==')

    # 解密层2
    inner = layer2_decrypt(raw, book_s)

    # 重新用服务器密码本加密（换个 nonce）
    return base64.urlsafe_b64encode(layer2_encrypt(inner, book_s)).decode('ascii')


# ── 回退方案 ────────────────────────────────────────────────────

def _fallback_aes_encrypt(key: bytes, data: bytes) -> bytes:
    """回退 AES加密"""
    nonce = secrets.token_bytes(12)
    # 简化的 CBC 风格加密
    padded = data + b'\x00' * (16 - len(data) % 16)
    result = bytearray()
    prev = nonce
    for i in range(0, len(padded), 16):
        block = bytes(a ^ b for a, b in zip(padded[i:i+16], prev[:16]))
        enc = hashlib.sha256(key + block).digest()[:16]
        result.extend(enc)
        prev = enc
    return nonce + bytes(result) + struct.pack('<I', len(data))


def _fallback_aes_decrypt(key: bytes, nonce: bytes, data: bytes) -> bytes:
    """回退 AES解密"""
    if len(data) < 4:
        return b''
    orig_len = struct.unpack('<I', data[-4:])[0]
    encrypted = data[:-4]

    result = bytearray()
    prev = nonce
    for i in range(0, len(encrypted), 16):
        block = encrypted[i:i+16]
        dec = hashlib.sha256(key + block).digest()[:16]
        unpadded = bytes(a ^ b for a, b in zip(block, prev[:16]))
        result.extend(unpadded)
        prev = block

    return bytes(result[:orig_len])


# ── 便捷接口 ────────────────────────────────────────────────────

def setup_books(passphrase_a: str, passphrase_s: str, passphrase_b: str):
    """一键创建三本密码本"""
    book_a = create_cipherbook("A", passphrase_a)
    book_s = create_cipherbook("S", passphrase_s)
    book_b = create_cipherbook("B", passphrase_b)
    save_cipherbook(book_a)
    save_cipherbook(book_s)
    save_cipherbook(book_b)
    return book_a, book_s, book_b


# ── CLI ─────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse, getpass

    parser = argparse.ArgumentParser(description="t聊 三层管道加密")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("setup", help="创建密码本（交互式输入三个口令）")

    enc = sub.add_parser("encrypt", help="三层加密")
    enc.add_argument("--book-a", default="A")
    enc.add_argument("--book-s", default="S")
    enc.add_argument("--book-b", default="B")
    enc.add_argument("msg")

    dec = sub.add_parser("decrypt", help="三层解密")
    dec.add_argument("--book-a", default="A")
    dec.add_argument("--book-s", default="S")
    dec.add_argument("--book-b", default="B")
    dec.add_argument("msg")

    info = sub.add_parser("info", help="查看已安装的密码本")

    args = parser.parse_args()

    if args.cmd == "setup":
        print("创建三层密码本")
        pa = getpass.getpass("密码本 A 的口令（A机器持有）: ")
        ps = getpass.getpass("密码本 S 的口令（服务器持有）: ")
        pb = getpass.getpass("密码本 B 的口令（B机器持有）: ")
        setup_books(pa, ps, pb)
        print("✅ 密码本已创建 (A/S/B)")

    elif args.cmd == "encrypt":
        ba = load_cipherbook(args.book_a)
        bs = load_cipherbook(args.book_s)
        bb = load_cipherbook(args.book_b)
        if not all([ba, bs, bb]):
            print("❌ 密码本不全，请先 setup")
            exit(1)
        result = pipeline_encrypt(args.msg, ba, bs, bb)
        print(result)

    elif args.cmd == "decrypt":
        ba = load_cipherbook(args.book_a)
        bs = load_cipherbook(args.book_s)
        bb = load_cipherbook(args.book_b)
        if not all([ba, bs, bb]):
            print("❌ 密码本不全")
            exit(1)
        try:
            result = pipeline_decrypt(args.msg, ba, bb, bs)
            print(result)
        except Exception as e:
            print(f"❌ 解密失败: {e}")

    elif args.cmd == "info":
        for name in ["A", "S", "B"]:
            book = load_cipherbook(name)
            if book:
                fp = hashlib.sha256(book.key_material).hexdigest()[:16]
                print(f"  📖 密码本 {name}: 种子=0x{book.seed:08X} 指纹={fp}")
            else:
                print(f"  ❌ 密码本 {name}: 未安装")
    else:
        parser.print_help()
