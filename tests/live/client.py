"""Exercise the proxy on A. No retries. Times are monotonic seconds."""

import asyncio
import json
import select
import sys
from time import monotonic


async def load(host, rate, port):
    start = monotonic()
    rows = []
    stopped = False

    async def request(path, stream=None):
        began = monotonic()
        writer = None
        try:
            async with asyncio.timeout(20):
                reader, writer = stream or await asyncio.open_connection(host, port)
                writer.write(f"GET {path} HTTP/1.1\r\nHost: bench\r\n\r\n".encode())
                await writer.drain()
                header = await reader.readuntil(b"\r\n\r\n")
                status, *lines = header.decode().strip().split("\r\n")
                if status.split()[1] != "200":
                    raise ValueError(status)
                headers = dict(line.lower().split(": ", 1) for line in lines)
                body = await reader.readexactly(int(headers["content-length"]))
                boot, seq, state, offset = body.decode().split()
                row = [headers["x-backend"], boot, int(seq), state, int(offset)]
        except (
            OSError,
            ValueError,
            EOFError,
            KeyError,
            IndexError,
            asyncio.LimitOverrunError,
        ) as exc:
            row = ["error", repr(exc)]
        finally:
            if not stream and writer:
                writer.close()
        rows.append([path, began - start, monotonic() - start, *row])

    async def persistent():
        # Keep exactly one downstream connection. Never reconnect it.
        stream = await asyncio.open_connection(host, port)
        try:
            while not stopped:
                await request("/ping", stream)
                await asyncio.sleep(0.05)
        finally:
            stream[1].close()

    ping = asyncio.create_task(persistent())
    tasks = []
    while not select.select([sys.stdin], [], [], 0)[0]:
        await asyncio.sleep(max(0, start + len(tasks) / rate - monotonic()))
        tasks.append(asyncio.create_task(request(f"/op/{len(tasks)}")))
        if len(tasks) == rate:
            print("ready", flush=True)
        if monotonic() - start > 600:
            raise TimeoutError("no stop signal")
    stopped = True
    await asyncio.gather(ping, *tasks)
    print(json.dumps(rows))


if __name__ == "__main__":
    asyncio.run(load(sys.argv[1], int(sys.argv[2]), int(sys.argv[3])))
