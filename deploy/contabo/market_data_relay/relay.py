"""The backend's only way to market data: a CONNECT relay that reaches a fixed list of public data hosts and nothing else.

The backend has no internet route and keeps none. It asks this relay for ``host:443``; the relay answers only for an exact name in
``ALLOWED``, resolves it here, refuses any address that is not public, and then copies encrypted bytes it cannot read. There is no
plain HTTP, no other port, no wildcard, no upstream setting and no credential. Standard library only.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket

ALLOWED = frozenset({
    # yfinance 1.6: quotes, history, option chains, and the cookie and consent pages it needs to get them
    "query1.finance.yahoo.com", "query2.finance.yahoo.com", "finance.yahoo.com", "fc.yahoo.com", "guce.yahoo.com", "consent.yahoo.com",
    "feeds.finance.yahoo.com",          # headlines (services/intel/providers/rss_news.py)
    "www.sec.gov",                      # company filings (edgar.py)
})
PORT, MAX_HEAD, MAX_CONNECTIONS = 8080, 8192, 64
HEAD_TIMEOUT, CONNECT_TIMEOUT, IDLE_TIMEOUT = 10, 10, 120
REQUEST = re.compile(rb"CONNECT ([A-Za-z0-9.-]{1,253}):443 HTTP/1\.[01]\r\n")


def target(head: bytes) -> str | None:
    """The allowed host a complete request head asks for, else None."""
    match = REQUEST.match(head)
    host = match[1].decode().lower() if match else None
    return host if host in ALLOWED else None


async def addresses(host: str) -> list[str]:
    """Every IPv4 address of the name, or nothing when any of them is not public."""
    found = await asyncio.get_running_loop().getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
    ips = list(dict.fromkeys(item[4][0] for item in found))
    return ips if all(ipaddress.ip_address(ip).is_global for ip in ips) else []


async def copy(reader, writer) -> None:
    while data := await asyncio.wait_for(reader.read(65536), IDLE_TIMEOUT):
        writer.write(data)
        await asyncio.wait_for(writer.drain(), IDLE_TIMEOUT)


async def answer(writer, status: str) -> None:
    writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
    await asyncio.wait_for(writer.drain(), HEAD_TIMEOUT)


async def open_upstream(host: str):
    for ip in await asyncio.wait_for(addresses(host), CONNECT_TIMEOUT):
        try:
            return await asyncio.wait_for(asyncio.open_connection(ip, 443), CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError):
            continue
    return None


async def serve(reader, writer, state) -> None:
    upstream = None
    state["open"] += 1
    try:
        if state["open"] > MAX_CONNECTIONS:
            return await answer(writer, "503 Busy")
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT)
        if head.startswith(b"GET /health HTTP/1."):
            return await answer(writer, "200 OK")
        host = target(head)
        if host is None:
            print("refused:", ascii(head.split(b"\r\n", 1)[0][:120].decode("latin-1")), flush=True)
            return await answer(writer, "403 Forbidden")
        upstream = await open_upstream(host)
        if upstream is None:
            print("unreachable:", host, flush=True)
            return await answer(writer, "502 Bad Gateway")
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        tasks = [asyncio.create_task(copy(reader, upstream[1])), asyncio.create_task(copy(upstream[0], writer))]
        _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass                                            # a caller or a data host went away; the backend sees a closed connection
    finally:
        state["open"] -= 1
        for stream in (writer, *(upstream[1:] if upstream else ())):
            stream.close()


async def main(host: str = "0.0.0.0", port: int = PORT):
    state = {"open": 0}
    server = await asyncio.start_server(lambda r, w: serve(r, w, state), host, port, limit=MAX_HEAD)
    print("market data relay ready:", len(ALLOWED), "hosts", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
