"""Bounded HTTP-200 readiness for the synthetic local fixture only."""

import inspect
import time
from urllib.error import HTTPError
from urllib.request import urlopen


def wait_for_http200(
    url,
    *,
    total_seconds=30.0,
    attempt_timeout=3.0,
    interval=0.2,
    opener=urlopen,
    clock=time.monotonic,
    sleeper=time.sleep,
):
    for value, maximum in ((total_seconds, 30.0), (attempt_timeout, 3.0), (interval, 0.5)):
        if type(value) not in (int, float) or not 0 < value <= maximum:
            raise ValueError("Invalid bounded fixture readiness interval")
    deadline = clock() + total_seconds
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            raise RuntimeError("Fixture readiness deadline expired without HTTP 200")
        try:
            with opener(url, timeout=min(attempt_timeout, remaining)) as response:
                if response.status == 200 and clock() < deadline:
                    return
        except HTTPError as error:
            # A 503 is a failed attempt, never an accepted readiness result.
            error.close()
        except OSError:
            # Includes refused connections and socket/URL timeouts during startup.
            pass
        remaining = deadline - clock()
        if remaining <= 0:
            raise RuntimeError("Fixture readiness deadline expired without HTTP 200")
        sleeper(min(interval, remaining))


def build_readiness_program(url, *, container_name=None):
    """Emit the same fixed bounded check inside/outside the fixture container."""
    inner = (
        "import time\nfrom urllib.error import HTTPError\nfrom urllib.request import urlopen\n"
        + inspect.getsource(wait_for_http200)
        + f"\nwait_for_http200({url!r})\nprint('PASS')\n"
    )
    if container_name is None:
        return inner
    argv = ["docker", "exec", container_name, "python", "-c", inner]
    return (
        "import subprocess\n"
        + f"result=subprocess.run({argv!r},check=True,capture_output=True,timeout=35)\n"
        + "assert result.stdout.strip()==b'PASS'\nprint('PASS')\n"
    )
