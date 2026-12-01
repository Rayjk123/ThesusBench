"""A stub app for the k6 calibration check: every request answers after exactly DELAY_MS.
POST -> 201 {"id": n}, DELETE -> 204, anything else -> 200 {"id": 1}. Stdlib only; HTTP/1.1 keep-alive."""
import asyncio
import itertools
import json
import os

DELAY = float(os.environ.get("DELAY_MS", "50")) / 1000
PORT = int(os.environ.get("PORT", "8080"))
ids = itertools.count(1)


async def handle(reader, writer):
    try:
        while True:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method = lines[0].split(" ")[0]
            length = 0
            for h in lines[1:]:
                if h.lower().startswith("content-length:"):
                    length = int(h.split(":", 1)[1])
            if length:
                await reader.readexactly(length)
            await asyncio.sleep(DELAY)
            if method == "POST":
                status, body = "201 Created", {"id": next(ids)}
            elif method == "DELETE":
                status, body = "204 No Content", None
            else:
                status, body = "200 OK", {"id": 1}
            data = b"" if body is None else json.dumps(body).encode()
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError, asyncio.LimitOverrunError):
        pass
    finally:
        writer.close()


async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", PORT, backlog=1024)
    async with server:
        await server.serve_forever()


asyncio.run(main())
