#!/usr/bin/env python3
"""把 muse_qt 二進制入面寫死的橋 IP 換成你自己的（同長度內替换，零填充）。
用法: python3 set-bridge-ip.py 192.168.1.23 [muse_qt 路徑]"""
import sys
ip = sys.argv[1]
path = sys.argv[2] if len(sys.argv) > 2 else 'muse_qt'
old = b'192.168.1.100'
new = ip.encode()
assert len(new) <= len(old), 'IP 太長，只支援 13 字節以內的局域網 IP（如 192.168.1.x）'
b = open(path, 'rb').read()
assert old in b, '找不到預設 IP，呢個二進制可能已經改過'
b = b.replace(old, new + b'\x00' * (len(old) - len(new)))
open(path, 'wb').write(b)
print('bridge IP set to', ip)
