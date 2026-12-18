#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trae 每日签到 · 一键初始化（纯 Python，跨平台，不依赖 bash / openssl）

流程：
  1. 生成设备身份（P-256 密钥对 + 15 位 device_id；已存在则沿用）
  2. 带上设备身份调用原版 trae_sms_login.py 做网页 OAuth 登录
  3. 把 deviceId / deviceKeyPem / devicePubPem / machineId 写回 trae_sms_accounts.json

用法：
  python3 setup.py                 # 正常初始化
  python3 setup.py --timeout 600   # 其它参数会原样传给 trae_sms_login.py
"""
import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys

# ───────────────────────── P-256 常量 ─────────────────────────
P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
     0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)

OID_EC_PUBLIC_KEY = "1.2.840.10045.2.1"
OID_PRIME256V1 = "1.2.840.10045.3.1.7"


def ec_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % P == 0:
        return None
    if p1 == p2:
        lam = (3 * x1 * x1 + A) * pow(2 * y1, -1, P) % P
    else:
        lam = (y2 - y1) * pow(x2 - x1, -1, P) % P
    x3 = (lam * lam - x1 - x2) % P
    return x3, (lam * (x1 - x3) - y1) % P


def ec_mul(k, pt):
    r = None
    while k:
        if k & 1:
            r = ec_add(r, pt)
        pt = ec_add(pt, pt)
        k >>= 1
    return r


# ───────────────────────── DER / PEM ─────────────────────────
def der_len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def der_tlv(tag, content):
    return bytes([tag]) + der_len(len(content)) + content


def der_int(x):
    b = x.to_bytes((x.bit_length() + 7) // 8 or 1, "big")
    if b[0] & 0x80:
        b = b"\x00" + b
    return der_tlv(0x02, b)


def der_oid(dotted):
    parts = [int(x) for x in dotted.split(".")]
    out = bytes([40 * parts[0] + parts[1]])
    for v in parts[2:]:
        if v < 128:
            out += bytes([v])
        else:
            enc = []
            while v:
                enc.insert(0, v & 0x7F)
                v >>= 7
            enc = [(x | 0x80) for x in enc[:-1]] + [enc[-1]]
            out += bytes(enc)
    return der_tlv(0x06, out)


def der_seq(*items):
    return der_tlv(0x30, b"".join(items))


def der_octets(b):
    return der_tlv(0x04, b)


def der_bitstring(b):
    return der_tlv(0x03, b"\x00" + b)


def der_ctx(n, content):
    return der_tlv(0xA0 + n, content)


def pem_wrap(label, der):
    b64 = base64.b64encode(der).decode("ascii")
    lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
    return "-----BEGIN %s-----\n%s\n-----END %s-----\n" % (label, "\n".join(lines), label)


def generate_keypair_pem():
    """生成 P-256 密钥对，返回 (private_pkcs8_pem, public_spki_pem)。"""
    d = secrets.randbelow(N - 1) + 1
    x, y = ec_mul(d, G)
    pub_point = b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")

    algo = der_seq(der_oid(OID_EC_PUBLIC_KEY), der_oid(OID_PRIME256V1))

    # SEC1 ECPrivateKey
    sec1 = der_seq(
        der_int(1),
        der_octets(d.to_bytes(32, "big")),
        der_ctx(0, der_oid(OID_PRIME256V1)),
        der_ctx(1, der_bitstring(pub_point)),
    )
    # PKCS#8 PrivateKeyInfo
    pkcs8 = der_seq(der_int(0), algo, der_octets(sec1))
    spki = der_seq(algo, der_bitstring(pub_point))

    return pem_wrap("PRIVATE KEY", pkcs8), pem_wrap("PUBLIC KEY", spki)


def machine_id_of(device_id):
    return hashlib.sha256(("trae-oauth-machine:" + device_id).encode()).hexdigest()[:32]


def new_device_id():
    return "".join([str(secrets.randbelow(9) + 1)] +
                   [str(secrets.randbelow(10)) for _ in range(14)])


def read_text(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read().strip()


def write_text(path, text, mode=None):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    if mode is not None and os.name != "nt":
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def prepare_identity(base):
    """确保 device_id.txt / device_key.pem / device_pub.pem 存在，返回 (id, priv, pub)。"""
    id_path = os.path.join(base, "device_id.txt")
    key_path = os.path.join(base, "device_key.pem")
    pub_path = os.path.join(base, "device_pub.pem")

    have_keys = os.path.isfile(key_path) and os.path.getsize(key_path) > 0 and \
        os.path.isfile(pub_path) and os.path.getsize(pub_path) > 0
    if not have_keys:
        priv, pub = generate_keypair_pem()
        write_text(key_path, priv, 0o600)
        write_text(pub_path, pub)
        print("已生成 P-256 设备密钥对")
    else:
        priv, pub = read_text(key_path) + "\n", read_text(pub_path) + "\n"
        print("沿用已有设备密钥对")

    if os.path.isfile(id_path) and os.path.getsize(id_path) > 0:
        did = read_text(id_path)
        print("沿用已有设备身份：%s" % did)
    else:
        did = new_device_id()
        write_text(id_path, did + "\n")
        print("已生成设备身份：%s" % did)

    return did, priv, pub


def enrich_accounts(base, did, priv, pub):
    path = os.path.join(base, "trae_sms_accounts.json")
    if not os.path.isfile(path):
        print("❌ 未找到 %s，登录似乎没有成功" % path)
        return False
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = [data]
    mid = machine_id_of(did)
    for acc in data:
        acc["deviceId"] = did
        acc["deviceKeyPem"] = priv
        acc["devicePubPem"] = pub
        acc["machineId"] = mid
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    print("✅ 已写入 deviceId / deviceKeyPem / devicePubPem / machineId 到 %s（%d 个账号）"
          % (os.path.basename(path), len(data)))
    return True


def main():
    base = os.path.dirname(os.path.abspath(__file__))
    os.chdir(base)

    print("=== [1/3] 准备设备身份 ===")
    did, priv, pub = prepare_identity(base)

    print()
    print("=== [2/3] 网页登录（用你自己的手机号收验证码） ===")
    env = os.environ.copy()
    env["TRAE_DEVICE_ID"] = did
    env["TRAE_DEVICE_KEY_PEM"] = priv
    env["TRAE_DEVICE_PUB_PEM"] = pub
    login = os.path.join(base, "trae_sms_login.py")
    cmd = [sys.executable, "-u", login, "--no-open"] + sys.argv[1:]
    rc = subprocess.run(cmd, env=env).returncode
    if rc != 0:
        print("❌ 登录脚本退出码 %s；若退出原因是验证码未完成，可重跑本脚本。" % rc)

    print()
    print("=== [3/3] 把设备字段写入账号 JSON ===")
    if not enrich_accounts(base, did, priv, pub):
        sys.exit(1)

    print()
    print("✅ 初始化完成。")
    print("   立即试签一次： python3 trae_checkin.py  （需 TRAE_ACCOUNTS，或 cron 直接调 run_checkin.py）")
    print("   定时任务可调用同目录的 run_checkin.py")


if __name__ == "__main__":
    main()
