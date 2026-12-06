"""Dedicated background daemon thread isolating TqSdk's internal asyncio loop."""
from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from typing import Any


class TqWorkerTimeoutError(TimeoutError):
    """Raised when TqApi initialization or a request exceeds its timeout."""


class TqWorkerThread:
    """Run ``TqApi`` exclusively on a dedicated daemon thread.

    Prevents TqSdk's internal asyncio event loop from colliding with or blocking
    FastAPI's event loop, and guarantees bounded timeouts and clean shutdown.
    """

    def __init__(self, api_factory: Callable[[], Any], *, startup_timeout: float = 15.0):
        self._api_factory = api_factory
        self._tasks: queue.Queue[tuple[Callable[[Any], Any], Future] | None] = queue.Queue()
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None
        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="tqsdk-worker",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout=startup_timeout):
            self.close()
            raise TqWorkerTimeoutError("天勤 TqApi 初始化超时")
        if self._startup_error is not None:
            raise self._startup_error

    @property
    def is_alive(self) -> bool:
        return not self._closed.is_set() and self._thread.is_alive()

    def _run(self) -> None:
        api = None
        try:
            api = self._api_factory()
        except BaseException as exc:  # noqa: BLE001
            self._startup_error = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            while not self._closed.is_set():
                item = self._tasks.get()
                if item is None:
                    break
                fn, fut = item
                if fut.set_running_or_notify_cancel():
                    try:
                        fut.set_result(fn(api))
                    except BaseException as exc:  # noqa: BLE001
                        fut.set_exception(exc)
        finally:
            if api is not None:
                with suppress(Exception):
                    api.close()

    def call(self, fn: Callable[[Any], Any], *, timeout: float = 30.0) -> Any:
        if not self.is_alive:
            raise RuntimeError("TqSdk 工作线程已关闭")
        fut: Future = Future()
        self._tasks.put((fn, fut))
        try:
            return fut.result(timeout=timeout)
        except TimeoutError as exc:
            fut.cancel()
            raise TqWorkerTimeoutError(f"天勤请求超时（>{timeout:g}s）") from exc

    def close(self, *, join_timeout: float = 5.0) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        self._tasks.put(None)
        if self._thread.is_alive():
            self._thread.join(timeout=join_timeout)
