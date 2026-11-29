from collections import deque
from collections.abc import Callable
import subprocess
from threading import Event, Timer


class ProgressTimeout(Exception):
    pass


def stream_command(command: list[str], timeout: int, consume: Callable[[str], bool]) -> tuple[int, str]:
    tail: deque[str] = deque(maxlen=12)
    expired = Event()
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        def expire() -> None:
            if process.poll() is None:
                expired.set()
                process.kill()

        timer = Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        try:
            for line in process.stdout:
                value: str = line.strip()
                if value and not consume(value):
                    tail.append(value)
            result: int = process.wait()
        except BaseException:
            if process.poll() is None:
                process.kill()
            raise
        finally:
            timer.cancel()
        if expired.is_set():
            raise ProgressTimeout
    return result, "\n".join(tail)
