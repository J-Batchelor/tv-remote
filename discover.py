#!/usr/bin/env python3
"""Find the TVs on the local network by their control ports.

  onn / Google TV : TCP 6466    Samsung Frame : TCP 8002    LG webOS : TCP 3001

Other devices, such as routers, use port 3001 too, so an LG must also answer
as webOS.

Run on a machine on the same LAN as the TVs:  python3 discover.py
Optionally pass a subnet prefix:              python3 discover.py 192.168.1
"""
import asyncio
import json
import os
import socket
import ssl
import sys

PORTS = {6466: "onn / Google TV", 8002: "Samsung (Frame)", 3001: "LG webOS"}


def local_prefix() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return ".".join(s.getsockname()[0].split(".")[:3])
    finally:
        s.close()


async def probe(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), 0.6)
        writer.close()
        return True
    except Exception:
        return False


async def is_webos(host: str) -> bool:
    """Say hello the way LG's own apps do. No pairing prompt appears."""
    tls = ssl.create_default_context()  # the TV signs its own certificate
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_NONE
    writer = None

    async def ask() -> bool:
        nonlocal writer
        reader, writer = await asyncio.open_connection(host, 3001, ssl=tls)
        writer.write((f"GET / HTTP/1.1\r\nHost: {host}:3001\r\n"
                      "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Key: dHYtcmVtb3RlLWhlbGxvIQ==\r\n"
                      "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = await reader.readuntil(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            return False
        text = json.dumps(
            {"id": "hello", "type": "hello", "payload": {}}).encode()
        mask = os.urandom(4)
        writer.write(bytes([0x81, 0x80 | len(text)]) + mask +
                     bytes(b ^ mask[i % 4] for i, b in enumerate(text)))
        seen = b""
        while b"webos" not in seen.lower():
            chunk = await reader.read(4096)
            if not chunk or len(seen) > 20000:
                return False
            seen += chunk
        return True
    try:
        return await asyncio.wait_for(ask(), 5)
    except Exception:
        return False
    finally:
        if writer:
            writer.close()


async def main() -> None:
    prefix = sys.argv[1] if len(sys.argv) > 1 else local_prefix()
    print(f"Scanning {prefix}.0/24 …")
    hosts = [f"{prefix}.{i}" for i in range(1, 255)]
    results = await asyncio.gather(
        *(probe(h, p) for h in hosts for p in PORTS))
    lgs = [h for i, h in enumerate(hosts)
           if results[i * len(PORTS) + list(PORTS).index(3001)]]
    webos = dict(zip(lgs, await asyncio.gather(*map(is_webos, lgs))))
    found = []
    for i, h in enumerate(hosts):
        for j, (port, label) in enumerate(PORTS.items()):
            if results[i * len(PORTS) + j] and \
                    (port != 3001 or webos[h]):
                try:
                    name = socket.gethostbyaddr(h)[0]
                except Exception:
                    name = ""
                found.append((h, label, name))
    if not found:
        print("No TVs found. Are they on, and is this machine on the same "
              "network/VLAN? Guest Wi-Fi and AP isolation block this.")
    for host, label, name in found:
        print(f"  {host:<16} {label:<18} {name}")


if __name__ == "__main__":
    asyncio.run(main())
