"""Profile and ignore-list dialogs."""

import os
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QPushButton, QSpinBox, QVBoxLayout,
)

from .config import DEFAULT_SETTINGS
from .wizard import IgnoreWizardDialog


class ProfileDialog(QDialog):
    """Dialog to add/edit a folder pair."""

    def __init__(self, parent=None, profile: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Synced folder")
        self.setMinimumWidth(480)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Optional — shown in the list")
        self.local_edit = QLineEdit()
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_local)
        local_row = QHBoxLayout()
        local_row.addWidget(self.local_edit)
        local_row.addWidget(browse_btn)

        self.host_edit = QLineEdit()
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(22)
        self.user_edit = QLineEdit()
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("Empty = use SSH key")
        self.remote_edit = QLineEdit()
        self.remote_edit.setPlaceholderText("/absolute/path or relative to home")
        self.servercmd_edit = QLineEdit()
        self.servercmd_edit.setPlaceholderText("Empty = 'unison' on the remote PATH")

        form = QFormLayout()
        form.addRow("Name:", self.name_edit)
        form.addRow("Local folder:", local_row)
        form.addRow("SSH host:", self.host_edit)
        form.addRow("Port:", self.port_spin)
        form.addRow("User:", self.user_edit)
        form.addRow("Password:", self.pass_edit)
        form.addRow("Remote folder:", self.remote_edit)
        form.addRow("Remote unison:", self.servercmd_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

        if profile:
            self.name_edit.setText(profile.get("name", ""))
            self.local_edit.setText(profile.get("local", ""))
            self.host_edit.setText(profile.get("host", ""))
            self.port_spin.setValue(profile.get("port", 22))
            self.user_edit.setText(profile.get("user", ""))
            self.pass_edit.setText(profile.get("password", ""))
            self.remote_edit.setText(profile.get("remote", ""))
            self.servercmd_edit.setText(profile.get("servercmd", ""))

    def _browse_local(self):
        path = QFileDialog.getExistingDirectory(
            self, "Choose local folder", self.local_edit.text() or str(Path.home())
        )
        if path:
            self.local_edit.setText(path)

    def _validate(self):
        if not self.local_edit.text().strip():
            QMessageBox.warning(self, "Missing field", "Choose the local folder.")
            return
        if not self.host_edit.text().strip():
            QMessageBox.warning(self, "Missing field", "Enter the SSH host.")
            return
        if not self.user_edit.text().strip():
            QMessageBox.warning(self, "Missing field", "Enter the SSH user.")
            return
        if not self.remote_edit.text().strip():
            QMessageBox.warning(self, "Missing field", "Enter the remote folder.")
            return
        self.accept()

    def profile(self) -> dict:
        local = self.local_edit.text().strip()
        return {
            "name": self.name_edit.text().strip() or os.path.basename(local.rstrip("/")),
            "local": local,
            "host": self.host_edit.text().strip(),
            "port": self.port_spin.value(),
            "user": self.user_edit.text().strip(),
            "password": self.pass_edit.text(),
            "remote": self.remote_edit.text().strip(),
            "servercmd": self.servercmd_edit.text().strip(),
            "ignores": [],
        }


class SettingsDialog(QDialog):
    """Global transfer settings, applied to every pair on the next unison start."""

    def __init__(self, parent=None, settings: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(440)
        settings = settings or {}

        self.compression_box = QCheckBox("Compress the SSH stream")
        self.compression_box.setToolTip(
            "Speeds up slow links (DSL, mobile), slows down fast LANs."
        )
        self.ciphers_box = QCheckBox("Prefer fast ciphers (AES-GCM)")
        self.ciphers_box.setToolTip(
            "Prepends AES-GCM to the SSH cipher list; older servers still "
            "fall back to the defaults."
        )
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(1, 100)
        self.threads_spin.setToolTip("Files transferred in parallel (unison default: 20).")
        self.resume_box = QCheckBox("Resume interrupted large files")
        self.resume_box.setToolTip(
            "Transfers files above the threshold with rsync so they resume "
            "instead of restarting. Requires rsync on both sides."
        )
        self.threshold_spin = QSpinBox()
        self.threshold_spin.setRange(1, 100_000)
        self.threshold_spin.setSuffix(" MB")
        self.resume_box.toggled.connect(self.threshold_spin.setEnabled)
        self.deletion_guard_box = QCheckBox("Confirm deletions before propagating them")
        self.deletion_guard_box.setToolTip(
            "Holds back every deletion, in both directions, and asks in a "
            "dialog before applying it. Protects against a wiped or pruned "
            "replica being mirrored to the other side."
        )

        self.compression_box.setChecked(settings.get("ssh_compression", False))
        self.ciphers_box.setChecked(settings.get("fast_ciphers", True))
        self.threads_spin.setValue(settings.get("max_threads", 20))
        self.resume_box.setChecked(settings.get("large_file_resume", False))
        self.threshold_spin.setValue(settings.get("large_file_threshold_mb", 100))
        self.threshold_spin.setEnabled(self.resume_box.isChecked())
        self.deletion_guard_box.setChecked(settings.get("deletion_guard", True))

        primary = QFormLayout()
        primary.addRow(self.deletion_guard_box)
        primary.addRow(self.compression_box)
        primary.addRow("Parallel transfers:", self.threads_spin)

        advanced_form = QFormLayout()
        advanced_form.addRow(self.ciphers_box)
        advanced_form.addRow(self.resume_box)
        advanced_form.addRow("Large-file threshold:", self.threshold_spin)

        # checkable group box = a disclosure: collapsed unless something in
        # it is already off its default, so a non-default never hides
        self.advanced_box = QGroupBox("Advanced")
        self.advanced_box.setCheckable(True)
        self.advanced_box.setLayout(advanced_form)
        # Every control actually inside the section, paired with the
        # settings key it edits — read from a single list so a control
        # added to advanced_form later can't be forgotten here.
        advanced_controls = (
            (self.ciphers_box, "fast_ciphers"),
            (self.resume_box, "large_file_resume"),
            (self.threshold_spin, "large_file_threshold_mb"),
        )
        non_default = any(
            (widget.isChecked() if isinstance(widget, QCheckBox) else widget.value())
            != DEFAULT_SETTINGS[key]
            for widget, key in advanced_controls
        )
        self.advanced_box.setChecked(non_default)

        info = QLabel("Applies to all pairs the next time a sync or watch starts.")
        info.setObjectName("subtle")
        info.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(primary)
        layout.addWidget(self.advanced_box)
        layout.addWidget(info)
        layout.addWidget(buttons)

    def settings(self) -> dict:
        return {
            "ssh_compression": self.compression_box.isChecked(),
            "fast_ciphers": self.ciphers_box.isChecked(),
            "max_threads": self.threads_spin.value(),
            "large_file_resume": self.resume_box.isChecked(),
            "large_file_threshold_mb": self.threshold_spin.value(),
            "deletion_guard": self.deletion_guard_box.isChecked(),
        }


class IgnoresDialog(QDialog):
    """Editor for ignore patterns in Unison format (one per line)."""

    def __init__(self, parent=None, ignores: list[str] | None = None, local_root: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Ignores (Unison format)")
        self.resize(560, 400)
        self.local_root = local_root

        info = QLabel(
            "One pattern per line, in Unison format. Examples:  "
            "Name *.tmp   Name .git   Path node_modules"
        )
        info.setObjectName("subtle")
        info.setWordWrap(True)
        self.editor = QPlainTextEdit()
        self.editor.setPlainText("\n".join(ignores or []))

        wizard_btn = QPushButton("Wizard…")
        wizard_btn.clicked.connect(self._open_wizard)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        bottom = QHBoxLayout()
        bottom.addWidget(wizard_btn)
        bottom.addStretch()
        bottom.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addWidget(info)
        layout.addWidget(self.editor)
        layout.addLayout(bottom)

    def _open_wizard(self):
        dlg = IgnoreWizardDialog(self, self.local_root)
        if dlg.exec():
            existing = self.ignores()
            new = [p for p in dlg.patterns() if p not in existing]
            if new:
                text = self.editor.toPlainText().rstrip()
                self.editor.setPlainText((text + "\n" if text else "") + "\n".join(new))

    def ignores(self) -> list[str]:
        return [ln.strip() for ln in self.editor.toPlainText().splitlines() if ln.strip()]
