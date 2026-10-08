"""Owned, cancellable SSE I/O behind the runtime's synchronous iterator contract."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, suppress


class SSECancelled(Exception):
    """The subscription was deliberately stopped, not disconnected."""


class _Response:
    def __init__(self, response, runner, stopped):
        self._response = response
        self._runner = runner
        self._stopped = stopped
        self.status_code = response.status_code
        self.headers = response.headers

    def json(self):
        self._runner.run(_interruptible(self._response.aread(), self._stopped))
        return self._response.json()

    def close(self):
        self._runner.run(self._response.aclose())

    def iter_raw(self):
        yield from self._iterate(self._response.aiter_raw())

    def iter_bytes(self, chunk_size=None):
        yield from self._iterate(self._response.aiter_bytes(chunk_size=chunk_size))

    def iter_lines(self):
        yield from self._iterate(self._response.aiter_lines())

    def _iterate(self, iterator):
        while True:
            try:
                yield self._runner.run(_interruptible(anext(iterator), self._stopped))
            except StopAsyncIteration:
                return


async def _interruptible(awaitable, stopped):
    task = asyncio.ensure_future(awaitable)
    try:
        while not stopped():
            done, _pending = await asyncio.wait({task}, timeout=.05)
            if done:
                # The caller checks cancellation again before emitting an event.
                return task.result()
        raise SSECancelled()
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


@contextmanager
def request_session(factory, stopped):
    """Own one cancellable client for a read cycle on its worker thread."""
    with asyncio.Runner() as runner:
        client = factory()

        @contextmanager
        def stream(*args, **kwargs):
            response = None
            try:
                request = client.build_request(*args, **kwargs)
                response = runner.run(_interruptible(client.send(request, stream=True), stopped))
                yield _Response(response, runner, stopped)
            finally:
                if response is not None:
                    runner.run(response.aclose())

        try:
            yield stream
        finally:
            runner.run(client.aclose())


@contextmanager
def subscription_stream(factory, stopped, *args, **kwargs):
    """Own the client and event loop on the listener thread, including cleanup.

    Custom transports must support asyncio cancellation. DNS resolver and
    synchronous credential callbacks remain separate cancellation boundaries.
    """
    with request_session(factory, stopped) as stream:
        with stream(*args, **kwargs) as response:
            yield response
