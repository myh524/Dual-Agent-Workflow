import os
import msvcrt

from pathlib import Path


class WorkflowLockedError(RuntimeError):
    pass


class WorkflowLock:

    def __init__(self, runtime_dir):

        self.runtime = Path(runtime_dir)
        self.path = self.runtime / "workflow.lock"
        self.file = None

    def acquire(self):

        if self.file is not None:
            raise RuntimeError("Lock already acquired")

        self.runtime.mkdir(
            parents=True,
            exist_ok=True
        )

        fd = os.open(
            self.path,
            os.O_RDWR | os.O_CREAT | os.O_BINARY
        )

        file = os.fdopen(fd, "r+b", buffering=0)

        try:

            if os.fstat(file.fileno()).st_size == 0:
                file.write(b"\0")

            file.seek(0)

            msvcrt.locking(
                file.fileno(),
                msvcrt.LK_NBLCK,
                1
            )

        except OSError as exc:

            file.close()

            raise WorkflowLockedError(
                f"Cannot acquire workflow lock: {self.path}"
            ) from exc

        self.file = file

        return self

    def release(self):

        if self.file is None:
            return

        try:

            self.file.seek(0)

            msvcrt.locking(
                self.file.fileno(),
                msvcrt.LK_UNLCK,
                1
            )

        finally:

            self.file.close()
            self.file = None

    def __enter__(self):

        return self.acquire()

    def __exit__(self, exc_type, exc_value, traceback):

        self.release()

        return False