"""Signing in to a cloud account: runs rclone's own set-up, which opens the
browser, and answers its questions."""

import json
import re

from PySide6.QtCore import QObject, QProcess, Signal

from . import rclone_cmd as rc

_LINK_RE = re.compile(r"http://127\.0\.0\.1:\d+/auth\S*")


class CloudSignIn(QObject):
    link = Signal(str)      # where to go if the browser did not open
    finished = Signal(str)  # why it failed, "" when signed in

    def __init__(self, parent, name: str):
        super().__init__(parent)
        self.name = name
        self._proc: QProcess | None = None
        self._stderr = ""

    def start(self):
        self._run([])

    def cancel(self):
        proc, self._proc = self._proc, None
        if proc:
            proc.blockSignals(True)
            proc.kill()  # or it keeps its port, and the next sign-in fails
            proc.waitForFinished(1000)

    def _run(self, extra: list[str]):
        self._stderr = ""
        proc = self._proc = QProcess(self)
        proc.readyReadStandardError.connect(self._read_stderr)
        proc.finished.connect(self._step_done)
        proc.errorOccurred.connect(
            lambda error: error == QProcess.ProcessError.FailedToStart
            and self._end(f"Could not run rclone: {proc.errorString()}"))
        proc.start(rc.find_rclone(), ["config", "update", self.name, *extra,
                                      "--non-interactive", "--config", str(rc.config_file())])

    def _read_stderr(self):
        self._stderr += bytes(self._proc.readAllStandardError()).decode(errors="replace")
        if m := _LINK_RE.search(self._stderr):
            self.link.emit(m.group())

    def _step_done(self, code: int, _status):
        self._read_stderr()
        out = bytes(self._proc.readAllStandardOutput()).decode(errors="replace")
        try:
            reply = json.loads(out)
        except ValueError:
            reply = {}
        if code != 0 or reply.get("Error"):
            lines = self._stderr.strip().splitlines()
            self._end(reply.get("Error") or (lines[-1] if lines else f"rclone failed ({code})"))
        elif reply.get("State"):
            self._run(["--continue", "--state", reply["State"],
                       "--result", rc.answer(reply["Option"])])
        else:
            self._end("" if self.name in rc.accounts() else "The sign-in was not completed.")

    def _end(self, error: str):
        self._proc = None
        self.finished.emit(error)
