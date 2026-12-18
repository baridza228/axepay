"""Run all Payday backend processes inside one Railway service.

Railway starts this module as the single service command. The API binds to
Railway's PORT; Telegram polling and background workers run as child processes.
If any child exits unexpectedly, all children are stopped so Railway can
restart the complete service instead of silently leaving part of Payday down.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from collections.abc import Sequence

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("payday.supervisor")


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
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            await writer.wait_closed()
            logger.info("API is listening on port %s", port)
            return
        except OSError:
            await asyncio.sleep(0.5)
    raise RuntimeError(f"API did not start listening on port {port} within {timeout:.0f}s")


async def stop_processes(processes: dict[str, asyncio.subprocess.Process]) -> None:
    running = {name: proc for name, proc in processes.items() if proc.returncode is None}
    for proc in running.values():
        proc.terminate()
    if running:
        try:
            await asyncio.wait_for(
                asyncio.gather(*(proc.wait() for proc in running.values())),
                timeout=10,
            )
        except asyncio.TimeoutError:
            for proc in running.values():
                if proc.returncode is None:
                    proc.kill()
            await asyncio.gather(*(proc.wait() for proc in running.values()))


async def main() -> None:
    specs = commands()
    port = int(os.getenv("PORT", "8000"))
    processes: dict[str, asyncio.subprocess.Process] = {}
    try:
        name, command = specs[0]
        logger.info("Starting %s: %s", name, " ".join(command))
        processes[name] = await asyncio.create_subprocess_exec(*command)
        await wait_for_api(port)

        for name, command in specs[1:]:
            logger.info("Starting %s: %s", name, " ".join(command))
            processes[name] = await asyncio.create_subprocess_exec(*command)

        logger.info("All Payday processes started in this Railway service")
        waiters = {
            asyncio.create_task(proc.wait(), name=name): name
            for name, proc in processes.items()
        }
        done, pending = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            name = waiters[task]
            code = task.result()
            logger.error("Process %s exited unexpectedly with code %s", name, code)
        for task in pending:
            task.cancel()
        raise RuntimeError("A Payday process exited; stopping service for Railway restart")
    finally:
        await stop_processes(processes)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Supervisor interrupted")
