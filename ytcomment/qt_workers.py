"""Qt thread-pool adapter: only signals cross back to the GUI thread."""
from PySide6.QtCore import QObject, QRunnable, Signal, Slot


class WorkerSignals(QObject):
    progress = Signal(str, str, str)
    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()


class Task(QRunnable):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.signals = WorkerSignals()
        self.setAutoDelete(False)

    @Slot()
    def run(self):
        try:
            self.signals.succeeded.emit(self.action(self.signals.progress.emit))
        except Exception as exc:
            self.signals.failed.emit(f'{type(exc).__name__}: {exc}')
        finally:
            self.signals.finished.emit()
