"""Run AXEPAY API and background processes in one Railway service.

Each child is supervised independently. A bot/worker crash must not take the
Mini App/API offline; the failed child is restarted with exponential backoff.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Sequence

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("axepay.supervisor")


def commands() -> list[tuple[str, Sequence[str]]]:
    port = int(os.getenv("PORT", "8000"))
    py = sys.executable
    return [
        ("api", [py, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", str(port)]),
        ("telegram-bot", [py, "-m", "app.telegram_bot"]),
        ("deposit-worker", [py, "-m", "app.deposit_worker"]),
        ("ops-monitor", [py, "-m", "app.ops_monitor"]),
    ]


async def wait_for_api(port: int, timeout: float = 60.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        try:
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            await writer.wait_closed()
            logger.info("API is listening on port %s", port)
            return
        except OSError:
            await asyncio.sleep(0.5)
    raise RuntimeError(f"API did not listen on port {port} within {timeout:.0f}s")


async def stop_child(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=10)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()


async def supervise_child(name: str, command: Sequence[str], port: int | None = None) -> None:
    delay = 2.0
    while True:
        proc = None
        try:
            logger.info("Starting %s: %s", name, " ".join(command))
            proc = await asyncio.create_subprocess_exec(*command)
            if port is not None:
                try:
                    await wait_for_api(port)
                except Exception:
                    await stop_child(proc)
                    raise
            code = await proc.wait()
            logger.error("Process %s exited with code %s; restarting in %.0fs", name, code, delay)
        except asyncio.CancelledError:
            if proc is not None:
                await stop_child(proc)
            raise
        except Exception:
            logger.exception("Could not run process %s; restarting in %.0fs", name, delay)
            if proc is not None:
                await stop_child(proc)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60.0)


async def main() -> None:
    specs = commands()
    port = int(os.getenv("PORT", "8000"))
    tasks = [
        asyncio.create_task(supervise_child(name, command, port if name == "api" else None), name=name)
        for name, command in specs
    ]
    logger.info("AXEPAY supervisor started; each process will be restarted independently")
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("AXEPAY supervisor stopped")
