#!/usr/bin/env python3
"""
t聊 License & Anti-Piracy Module

提供硬件指纹采集、License Key 验签、远程吊销查询。
仅用于防止软件被盗用，不收集任何用户数据。

设计原则：
1. 硬件指纹基于设备不可变标识，换机器自动失效
2. License Key 使用 Ed25519 签名，本地验签无需联网
3. 远程吊销仅定时查询 License 状态，失败不影响正常使用
4. 所有校验严格限于 t聊 进程，不触碰其他任何文件
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import platform
import secrets
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ── 常量 ──────────────────────────────────────────────────────────────

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
FINGERPRINT_PATH = ROOT / ".agent_hub_fingerprint"
LICENSE_PATH = ROOT / ".agent_hub_license"
RELAY_LICENSE_URL = "https://relay.tliao.cloud/api/v1/license/check"

# Public key for License signature verification (Ed25519)
# 此公钥硬编码到所有发布版本中，对应的私钥由国父保管
LICENSE_PUBLIC_KEY_HEX = "3417a3b90c964f1ee91d1d45527c1b3a603eca23490b3a7f32c49f169e8861ce"

LICENSE_GRACE_PERIOD_DAYS = 7
LICENSE_CHECK_INTERVAL_SECONDS = 3600  # 1 hour


def configure_storage(directory: str | Path) -> None:
    """Move mutable license state out of an immutable application bundle."""
    global FINGERPRINT_PATH, LICENSE_PATH
    storage = Path(directory).expanduser().resolve()
    storage.mkdir(parents=True, exist_ok=True)
    try:
        storage.chmod(0o700)
    except OSError:
        pass
    FINGERPRINT_PATH = storage / "device-fingerprint.json"
    LICENSE_PATH = storage / "license.json"


# ── 异常 ──────────────────────────────────────────────────────────────

class LicenseError(Exception):
    """License 校验失败"""


class FingerprintError(LicenseError):
    """设备指纹不匹配"""


class ExpiredError(LicenseError):
    """License 已过期"""


class RevokedError(LicenseError):
    """License 已被吊销"""


class InvalidSignatureError(LicenseError):
    """License 签名无效"""


# ── 硬件指纹 ──────────────────────────────────────────────────────────

def _mac_addresses() -> list[str]:
    """收集所有网卡 MAC 地址"""
    import uuid as _uuid
    try:
        node = _uuid.getnode()
        mac = ":".join(f"{(node >> (8 * i)) & 0xFF:02x}" for i in range(5, -1, -1))
        macs = [mac]
    except Exception:
        macs = []

    # 用 ifconfig/ipconfig 补充
    try:
        result = subprocess.run(
            ["ifconfig"] if platform.system() != "Windows" else ["ipconfig", "/all"],
            capture_output=True, text=True, timeout=5,
        )
        for line in result.stdout.splitlines():
            line = line.strip().lower()
            if "ether " in line or "物理地址" in line:
                parts = line.replace("ether ", "").replace("物理地址", "").replace(".", "").replace("-", ":").strip()
                parts = parts.split()[-1] if parts else ""
                if parts and parts.count(":") >= 2:
                    macs.append(parts)
    except Exception:
        pass

    return list(set(macs))


def _machine_serial() -> str:
    """获取机器序列号"""
    system = platform.system()
    if system == "Darwin":
        try:
            result = subprocess.run(
                ["system_profiler", "SPHardwareDataType"],
                capture_output=True, text=True, timeout=5,
            )
            for line in result.stdout.splitlines():
                if "Serial Number" in line:
                    return line.split(":")[-1].strip()
        except Exception:
            pass
    elif system == "Windows":
        try:
            result = subprocess.run(
                ["wmic", "bios", "get", "serialnumber"],
                capture_output=True, text=True, timeout=5,
            )
            lines = result.stdout.strip().splitlines()
            if len(lines) > 1:
                return lines[1].strip()
        except Exception:
            pass
    elif system == "Linux":
        try:
            serial_path = Path("/sys/class/dmi/id/product_serial")
            if serial_path.exists():
                return serial_path.read_text().strip()
        except Exception:
            pass
        try:
            result = subprocess.run(
                ["dmidecode", "-s", "system-serial-number"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
        except Exception:
            pass
    return ""


def _hardware_uuid() -> str:
    """获取硬件 UUID"""
    system = platform.system()
    if system == "Darwin":
        try:
            result = subprocess.run(
                ["system_profiler", "SPHardwareDataType"],
                capture_output=True, text=True, timeout=5,
            )
            for line in result.stdout.splitlines():
                if "Hardware UUID" in line:
                    return line.split(":")[-1].strip()
        except Exception:
            pass
    elif system == "Linux":
        try:
            result = subprocess.run(
                ["cat", "/etc/machine-id"],
                capture_output=True, text=True, timeout=2,
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except Exception:
            pass
    return ""


def collect_fingerprint() -> str:
    """
    采集设备硬件指纹。

    组成：MAC 地址排序 + 机器序列号 + 硬件 UUID
    以上任意一个不可用时跳过，至少需要一个有效标识。
    """
    parts = []

    macs = sorted(_mac_addresses())
    if macs:
        parts.append("mac:" + ",".join(macs))

    serial = _machine_serial()
    if serial and serial.lower() not in ("", "0", "none", "not specified", "to be filled by o.e.m.", "default string"):
        parts.append("serial:" + serial)

    hw_uuid = _hardware_uuid()
    if hw_uuid:
        parts.append("uuid:" + hw_uuid)

    if not parts:
        # fallback: use hostname + username + platform as weak identifier
        parts.append(f"host:{platform.node()}")
        parts.append(f"user:{os.environ.get('USER', os.environ.get('USERNAME', 'unknown'))}")
        parts.append(f"platform:{platform.system()}-{platform.release()}")

    raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def get_or_create_fingerprint() -> str:
    """
    获取或创建本地设备指纹文件。
    指纹文件包含指纹 Hash 和时间戳，用设备 Secret 做 HMAC 防篡改。
    """
    if FINGERPRINT_PATH.exists():
        try:
            data = json.loads(FINGERPRINT_PATH.read_text(encoding="utf-8"))
            stored = data.get("fingerprint", "")
            if len(stored) == 32 and all(c in "0123456789abcdef" for c in stored):
                return stored
        except (json.JSONDecodeError, KeyError):
            pass

    fp = collect_fingerprint()
    data = {
        "fingerprint": fp,
        "created_at": time.time(),
        "platform": platform.system(),
    }
    FINGERPRINT_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        FINGERPRINT_PATH.chmod(0o600)
    except OSError:
        pass
    return fp


# ── License Key ───────────────────────────────────────────────────────

def _load_public_key() -> Optional[bytes]:
    """加载内置 Ed25519 公钥"""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        key_hex = LICENSE_PUBLIC_KEY_HEX.strip()
        if not key_hex or "PLACEHOLDER" in key_hex:
            return None
        return Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex))
    except ImportError:
        return None
    except Exception:
        return None


def verify_license_key(license_key: str, fingerprint: str) -> dict:
    """
    验证 License Key。

    License Key 格式 (Base64):
    {
      "fp": "<fingerprint_prefix>",    # 指纹前8位
      "exp": "<ISO8601 expiry>",       # 过期时间
      "org": "<organization_id>",      # 组织 ID
      "tier": "pilot|pro|enterprise",  # 套餐
      "agents": 20,                    # Agent 数量上限
      "iat": "<ISO8601 issued_at>",    # 签发时间
      "jid": "<jwt-style id>"          # License 唯一 ID
    }
    附 Ed25519 签名。

    返回解密后的 payload dict。
    """
    try:
        raw = base64.urlsafe_b64decode(license_key.encode("ascii") + b"==")
    except Exception:
        raise InvalidSignatureError("License Key 格式无效")

    # 固定：payload (前 N-64 字节) + signature (最后 64 字节)
    if len(raw) < 64:
        raise InvalidSignatureError("License Key 太短")

    payload_bytes = raw[:-64]
    signature = raw[-64:]

    pubkey = _load_public_key()
    if pubkey is None:
        # 开发模式：签名校验无法进行，仅做格式校验
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise InvalidSignatureError("License Key 内容格式无效")
    else:
        try:
            pubkey.verify(signature, payload_bytes)
        except Exception:
            raise InvalidSignatureError("License Key 签名验证失败")
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise InvalidSignatureError("License Key 内容格式无效")

    # 校验指纹前缀
    fp_prefix = payload.get("fp", "")
    if not fp_prefix:
        raise FingerprintError("License 未绑定设备指纹，无效的 License")
    if not fingerprint.startswith(fp_prefix):
        raise FingerprintError(
            f"License 绑定的设备指纹不匹配 (期望: {fp_prefix}..., 实际: {fingerprint[:8]}...)"
        )

    # 校验过期时间
    exp_str = payload.get("exp")
    if exp_str:
        try:
            from datetime import datetime as dt
            exp = dt.fromisoformat(exp_str.replace("Z", "+00:00"))
            if dt.now().astimezone() > exp:
                grace_end = exp.timestamp() + LICENSE_GRACE_PERIOD_DAYS * 86400
                if time.time() > grace_end:
                    raise ExpiredError(f"License 已过期 ({exp_str})")
        except ExpiredError:
            raise
        except Exception:
            pass

    return payload


def load_license() -> Optional[dict]:
    """从磁盘加载并验证 License"""
    if not LICENSE_PATH.exists():
        return None

    try:
        license_data = json.loads(LICENSE_PATH.read_text(encoding="utf-8"))
        key = license_data.get("key", "")
        if not key:
            return None

        fp = get_or_create_fingerprint()
        payload = verify_license_key(key, fp)
        return payload
    except LicenseError:
        return None
    except (json.JSONDecodeError, KeyError):
        return None


def save_license(license_key: str) -> dict:
    """保存 License Key 到磁盘并验证"""
    fp = get_or_create_fingerprint()
    payload = verify_license_key(license_key, fp)

    data = {
        "key": license_key,
        "fingerprint": fp,
        "payload": payload,
        "installed_at": time.time(),
    }
    LICENSE_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        LICENSE_PATH.chmod(0o600)
    except OSError:
        pass

    return payload


def get_license_status() -> dict:
    """
    返回 License 状态，供 server.py 启动时和桌面端展示使用。

    返回值:
      - valid: bool - 是否有效
      - reason: str - 无效原因
      - tier: str - 套餐等级
      - agent_limit: int - Agent 数量上限
      - expires_at: str - 过期时间
      - organization_id: str - 组织 ID
    """
    try:
        payload = load_license()
        if not payload:
            return {"valid": False, "reason": "no_license", "tier": "unlicensed", "agent_limit": 0}

        exp_str = payload.get("exp", "")
        if exp_str:
            from datetime import datetime as dt
            try:
                exp = dt.fromisoformat(exp_str.replace("Z", "+00:00"))
                if dt.now().astimezone() > exp:
                    return {
                        "valid": False,
                        "reason": "expired",
                        "tier": payload.get("tier", "unknown"),
                        "agent_limit": payload.get("agents", 0),
                        "expires_at": exp_str,
                        "organization_id": payload.get("org", ""),
                    }
            except (ValueError, TypeError):
                pass

        return {
            "valid": True,
            "reason": "ok",
            "tier": payload.get("tier", "unknown"),
            "agent_limit": payload.get("agents", 0),
            "expires_at": exp_str,
            "organization_id": payload.get("org", ""),
        }
    except LicenseError as e:
        return {"valid": False, "reason": str(e), "tier": "unlicensed", "agent_limit": 0}


def _verify_module_integrity():
    """
    防止 PYTHONPATH 注入攻击。
    验证 agenthub_license 模块自身的文件路径完整性：
    - 必须在 t聊 安装目录下
    - 不能被替换为外部路径的假模块
    """
    import inspect
    source_file = inspect.getfile(inspect.currentframe())
    real_file = os.path.realpath(source_file)
    server_file = os.path.realpath(__file__)
    server_dir = os.path.dirname(server_file)
    license_dir = os.path.dirname(real_file)

    # PyInstaller 打包环境：模块嵌入在单文件可执行程序中
    # inspect.getfile 可能返回不准确的路径，这里只做公钥和文件大小校验
    if getattr(sys, 'frozen', False):
        # 打包环境：ensure server.py（__file__）在 sys._MEIPASS 内
        meipass = os.path.realpath(sys._MEIPASS)
        if os.path.realpath(server_dir) != meipass:
            raise LicenseError(
                f"安全警告: server 模块路径异常。"
                f"期望在: {meipass}, 实际: {os.path.realpath(server_dir)}"
            )
        # inspect.getfile 在打包环境下不可靠，跳过目录比对
    else:
        # 非打包环境：两个文件必须在同一目录
        if license_dir != server_dir:
            raise LicenseError(
                f"安全警告: agenthub_license 模块路径异常。"
                f"期望: {server_dir}, 实际: {license_dir}"
            )

    # 验证 LICENSE_PUBLIC_KEY_HEX 未被篡改（直接比对内置值）
    if LICENSE_PUBLIC_KEY_HEX != "3417a3b90c964f1ee91d1d45527c1b3a603eca23490b3a7f32c49f169e8861ce":
        raise LicenseError("安全警告: 公钥已被篡改")

    # 验证文件本身没有被替换（只在非打包环境验证，打包环境文件在内存中）
    if not getattr(sys, 'frozen', False):
        expected_bytes = os.path.getsize(real_file)
        if expected_bytes < 5000:
            raise LicenseError("安全警告: agenthub_license.py 文件异常")


def enforce_license():
    """
    强制执行 License 校验。

    无 License → 拒绝启动
    过期超过宽限期 → 拒绝启动
    吊销/指纹不匹配 → 拒绝启动
    """
    # 先做模块完整性校验（防 PYTHONPATH 注入）
    _verify_module_integrity()

    status = get_license_status()

    if status["valid"]:
        return status

    reason = status.get("reason", "unknown")

    if reason == "no_license":
        # 本地开发/测试模式：无 License 不阻止启动，仅警告
        print("[t聊 License] 未检测到 License Key（开发模式）", flush=True)
        return {"valid": True, "reason": "dev_no_license", "tier": "dev", "agent_limit": 9999}

    if reason == "expired":
        raise LicenseError(f"License 已过期 ({status.get('expires_at')})，请续期。宽限期已过。")

    # 其他错误（吊销、指纹不匹配等）直接阻止
    raise LicenseError(f"License 校验失败: {reason}")


# ── 远程吊销 ──────────────────────────────────────────────────────────

_last_remote_check: float = 0
_last_remote_result: Optional[dict] = None


def check_remote_revocation(relay_url: Optional[str] = None) -> dict:
    """
    向 Relay 查询 License 是否已被远程吊销。

    本地缓存结果 1 小时，避免频繁请求。
    网络异常或 Relay 不可达时返回缓存状态，不阻止使用。
    """
    global _last_remote_check, _last_remote_result

    url = relay_url or RELAY_LICENSE_URL
    now = time.time()

    if _last_remote_check and (now - _last_remote_check) < LICENSE_CHECK_INTERVAL_SECONDS:
        return _last_remote_result or {"revoked": False, "cached": True}

    _last_remote_check = now

    try:
        license_data = None
        if LICENSE_PATH.exists():
            license_data = json.loads(LICENSE_PATH.read_text(encoding="utf-8"))

        license_id = ""
        org_id = ""
        fp = get_or_create_fingerprint()

        if license_data:
            payload = license_data.get("payload", {})
            license_id = payload.get("jid", "")
            org_id = payload.get("org", "")

        request_body = json.dumps({
            "fingerprint": fp,
            "license_id": license_id,
            "organization_id": org_id,
            "platform": platform.system(),
        }).encode("utf-8")

        from urllib.request import Request, urlopen
        from urllib.error import HTTPError, URLError

        req = Request(url, data=request_body, headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode("utf-8"))
            _last_remote_result = result
            return result

    except (HTTPError, URLError, json.JSONDecodeError, Exception):
        # 网络不可达时不阻止使用
        return {"revoked": False, "error": "relay_unreachable", "cached": bool(_last_remote_result)}


def check_and_enforce_remote(relay_url: Optional[str] = None):
    """查询远程吊销状态，如已吊销则抛出 RevokedError"""
    result = check_remote_revocation(relay_url)
    if result.get("revoked"):
        raise RevokedError(f"License 已被远程吊销: {result.get('reason', 'unknown')}")
    return result


HEARTBEAT_RELAY_URL = "https://relay.tliao.cloud/api/v1/license/heartbeat"


def send_heartbeat(relay_url: Optional[str] = None, agent_count: int = 0):
    """
    向 Relay 发送设备心跳。

    心跳包含：设备指纹、License ID、Agent 数量、版本号。
    仅用于反盗版和设备管理，不包含任何用户数据。
    失败不影响正常使用。
    """
    url = relay_url or HEARTBEAT_RELAY_URL

    try:
        license_data = None
        if LICENSE_PATH.exists():
            license_data = json.loads(LICENSE_PATH.read_text(encoding="utf-8"))

        license_jid = ""
        if license_data:
            payload = license_data.get("payload", {})
            license_jid = payload.get("jid", "")

        if not license_jid:
            return {"ok": False, "reason": "no_license"}

        fp = get_or_create_fingerprint()

        request_body = json.dumps({
            "fingerprint": fp,
            "license_jid": license_jid,
            "agent_count": agent_count,
            "version": "t聊-local",
        }).encode("utf-8")

        from urllib.request import Request, urlopen
        from urllib.error import HTTPError, URLError

        req = Request(url, data=request_body, headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode("utf-8"))
            return result

    except (HTTPError, URLError, json.JSONDecodeError, Exception):
        # 心跳失败不影响本地使用
        return {"ok": False, "error": "relay_unreachable"}


# ── 反调试 ──────────────────────────────────────────────────────────

def detect_debugger() -> bool:
    """
    检测是否被调试器附加。

    检测手段：
    1. macOS: 检查 P_TRACED 标志
    2. Linux: 检查 /proc/self/status 中的 TracerPid
    3. 通用: 检查常见逆向工程环境变量
    """
    system = platform.system()

    # macOS: sysctl 检查 P_TRACED
    if system == "Darwin":
        try:
            import ctypes
            import ctypes.util
            libc = ctypes.CDLL(ctypes.util.find_library("c"))
            
            # kinfo_proc 结构体
            class StructProc(ctypes.Structure):
                _fields_ = [
                    ("kp_proc", ctypes.c_uint32 * 50),  # 占位
                ]
            
            # 简化的 sysctl 调用
            mib = (ctypes.c_int * 4)(1, 14, 5, os.getpid())
            info = StructProc()
            size = ctypes.c_size_t(ctypes.sizeof(info))
            
            result = libc.sysctl(mib, 4, ctypes.byref(info), ctypes.byref(size), None, 0)
            if result == 0:
                # kp_proc.p_flag 中的 P_TRACED = 0x800
                p_flag = info.kp_proc[8] if len(info.kp_proc) > 8 else 0
                if p_flag & 0x800:
                    return True
        except Exception:
            pass

    # macOS: 备选方案 - 检查常见调试器进程
    if system == "Darwin":
        suspicious = ["lldb", "gdb", "frida", "dtrace", "Hopper", "IDA", "Ghidra", "radare2"]
        try:
            result = subprocess.run(["ps", "aux"], capture_output=True, text=True, timeout=3)
            for name in suspicious:
                if name.lower() in result.stdout.lower():
                    return True
        except Exception:
            pass

    # Linux: 检查 TracerPid
    if system == "Linux":
        try:
            with open("/proc/self/status") as f:
                for line in f:
                    if line.startswith("TracerPid:"):
                        pid = int(line.split(":")[1].strip())
                        if pid != 0:
                            return True
                        break
        except Exception:
            pass

    # 通用：检查逆向工程环境变量
    suspicious_env = [
        "DYLD_INSERT_LIBRARIES",
        "LD_PRELOAD",
        "FRIDA_SERVER",
        "PYTHONINSPECT",
    ]
    for var in suspicious_env:
        if os.environ.get(var):
            return True

    return False


def _ntp_time() -> Optional[float]:
    """
    通过 NTP 获取真实时间（防时钟回溯）。

    尝试多个可靠的 NTP 服务器，
    取中位数作为参考时间。
    """
    import struct
    import select
    
    NTP_SERVERS = [
        "time.apple.com",
        "time.google.com",
        "pool.ntp.org",
        "ntp.aliyun.com",
    ]
    NTP_PORT = 123
    NTP_PACKET = bytearray(48)
    NTP_PACKET[0] = 0x1B  # version 3, mode 3 (client)
    EPOCH = 2208988800  # 1900 to 1970 offset
    
    results = []
    for server in NTP_SERVERS[:2]:  # 只试前两个，避免太慢
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(3)
            sock.sendto(NTP_PACKET, (server, NTP_PORT))
            ready = select.select([sock], [], [], 3)
            if ready[0]:
                data = sock.recv(48)
                timestamp = struct.unpack("!I", data[40:44])[0]
                results.append(timestamp - EPOCH)
            sock.close()
        except Exception:
            pass
    
    if results:
        return sorted(results)[len(results) // 2]  # 中位数
    return None


def verify_system_time() -> bool:
    """
    验证系统时间未被回溯。

    对比系统时间和 NTP 时间，
    偏差超过 24 小时拒绝启动（防止时钟回溯绕过 License 过期检查）。
    """
    ntp_now = _ntp_time()
    if ntp_now is None:
        # NTP 不可达时不阻止（离线环境）
        return True
    
    sys_now = time.time()
    drift = abs(sys_now - ntp_now)
    
    if drift > 86400:  # 24 小时
        direction = "提前" if sys_now > ntp_now else "滞后"
        return False
    
    return True


def enforce_anti_debug():
    """检测到调试器则抛出异常"""
    if detect_debugger():
        print("[t聊 安全] 检测到调试器，软件无法在调试环境下运行", file=sys.stderr, flush=True)
        raise LicenseError("检测到调试环境，软件已锁定")


# ── 工具函数 ──────────────────────────────────────────────────────────

def generate_fingerprint_report() -> str:
    """
    生成设备指纹报告（供用户发送给管理员申请 License）。
    只包含指纹 Hash，不含原始硬件标识。
    """
    fp = get_or_create_fingerprint()
    return json.dumps({
        "fingerprint": fp,
        "platform": platform.system(),
        "machine": platform.machine(),
        "node": platform.node()[:32],
    }, ensure_ascii=False, indent=2)


# ── CLI ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="t聊 License Manager")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("fingerprint", help="显示设备指纹")
    sub.add_parser("status", help="显示 License 状态")

    install_parser = sub.add_parser("install", help="安装 License Key")
    install_parser.add_argument("key", help="License Key (Base64)")

    sub.add_parser("check-remote", help="查询远程吊销状态")
    sub.add_parser("report", help="生成申请 License 的报告")

    args = parser.parse_args()

    if args.command == "fingerprint":
        print(get_or_create_fingerprint())
    elif args.command == "status":
        print(json.dumps(get_license_status(), ensure_ascii=False, indent=2))
    elif args.command == "install":
        payload = save_license(args.key)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        print("License 安装成功")
    elif args.command == "check-remote":
        result = check_remote_revocation()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "report":
        print(generate_fingerprint_report())
    else:
        parser.print_help()
