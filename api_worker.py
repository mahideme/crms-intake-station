from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal, Slot


class _WorkerTask(QObject):
    finished = Signal(object)
    failed = Signal(Exception)

    def __init__(self, fn: Callable[[], Any]) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(exc)
            return
        self.finished.emit(result)


class _Relay(QObject):
    """Lives in the GUI thread, so the queued signals below run the callbacks there.

    Connecting a worker signal straight to a lambda runs it in the worker thread, and Qt widgets
    must never be touched from there (it warns, and on Windows it can crash).
    """

    def __init__(self, on_success, on_error, on_done, parent: QObject) -> None:
        super().__init__(parent)
        self._on_success, self._on_error, self._on_done = on_success, on_error, on_done

    @Slot(object)
    def ok(self, result: Any) -> None:
        self._on_success(result)

    @Slot(Exception)
    def fail(self, exc: Exception) -> None:
        self._on_error(exc)

    @Slot()
    def done(self) -> None:
        self._on_done()


class BackgroundRunner(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._threads: list[tuple[QThread, _WorkerTask]] = []

    def run(
        self,
        fn: Callable[[], Any],
        on_success: Callable[[Any], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        thread = QThread(self)
        task = _WorkerTask(fn)
        task.moveToThread(thread)

        def done() -> None:
            # GUI thread: forget the thread before deleting it, so nobody touches a deleted QThread.
            self._cleanup(thread, task)
            thread.deleteLater()
            relay.deleteLater()

        relay = _Relay(on_success, on_error, done, self)
        thread.started.connect(task.run)
        task.finished.connect(relay.ok)
        task.failed.connect(relay.fail)

        task.finished.connect(task.deleteLater)
        task.failed.connect(task.deleteLater)
        task.finished.connect(thread.quit)
        task.failed.connect(thread.quit)
        thread.finished.connect(relay.done)

        self._threads.append((thread, task))
        thread.start()

    def _cleanup(self, thread: QThread, task: _WorkerTask) -> None:
        self._threads = [(t, w) for (t, w) in self._threads if t is not thread]
