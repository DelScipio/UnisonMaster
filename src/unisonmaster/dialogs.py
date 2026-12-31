"""Profile and ignore-list dialogs."""

import os
import shutil
from html import escape
from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QPushButton, QSpinBox, QVBoxLayout,
)

from . import rclone_cmd
from .cloud_signin import CloudSignIn
from .config import DEFAULT_SETTINGS, load_settings
from .pair_check import (
    CODE_PRESET, GIT_WORKTREES, bad_patterns, check_pair, find_git_repos, git_summary,
    probe_command, read_probe,
)
from .style import fit_height
from .unison_cmd import (
    cleanup_wrapper, direction, has_fsmonitor, local_unison_version,
    process_env_and_sshcmd, ssh_base_options,
)
from .wizard import IgnoreWizardDialog


_DIRECTIONS = (
    ("both", "Two-way (keep both sides the same)",
     "Changes on either side are copied to the other. A file changed on both sides is "
     "left alone until you pick a version. {deletions}"),
    ("to_remote", "One-way: this computer → server",
     "Copies everything here to the server. Files changed on the server are "
     "OVERWRITTEN with the version from here; their last 5 versions are kept in "
     "~/.unison/backup-… on the server. Deletes nothing, and changes nothing here."),
    ("to_local", "One-way: server → this computer",
     "Copies everything on the server here. Files changed here are OVERWRITTEN with "
     "the version from the server; their last 5 versions are kept in "
     "~/.unison/backup-… here. Deletes nothing, and changes nothing on the server."),
)

# the same three for a cloud account
_CLOUD_HELP = {
    "both":
        "Changes on either side are copied to the other. A file changed on both sides is "
        "kept twice, with “conflict” in the names. The first time, the newer of two "
        "different versions wins. {deletions}",
    "to_remote":
        "Copies everything here to the cloud. Files changed there are OVERWRITTEN with the "
        "version from here. Deletes nothing, and changes nothing here.",
    "to_local":
        "Copies everything in the cloud here. Files changed here are OVERWRITTEN with the "
        "version from the cloud. Deletes nothing, and changes nothing in the cloud.",
}
_CLOUD_BACKUPS = (" Replaced and deleted files are kept in “" + rclone_cmd.BACKUPS + "” in the "
                  "cloud and in ~/.config/UnisonMaster/rclone/backups here.")

_LEVEL_MARKS = {"ok": ("✓", "#6fcf7f"), "warn": ("⚠", "#f0a24b"), "error": ("✕", "#ff6b6b")}

TEST_TIMEOUT_MS = 30_000


class ProfileDialog(QDialog):
    """Dialog to add/edit a folder pair."""

    def __init__(self, parent=None, profile: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Edit pair" if profile else "Add pair")
        self.setMinimumWidth(520)
        self.others: list[dict] = []  # the other pairs, to spot duplicates
        self._before = profile or {}
        self._test_proc: QProcess | None = None
        self._test_wrapper = ""

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Optional — shown in the list")
        self.local_edit = QLineEdit()
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_local)
        local_row = QHBoxLayout()
        local_row.addWidget(self.local_edit)
        local_row.addWidget(browse_btn)

        # (account name, type); the name is empty until it is signed in
        self.where_combo = QComboBox()
        self.where_combo.addItem("A server, over SSH", None)
        for name, kind in rclone_cmd.accounts().items():
            self.where_combo.addItem(name, (name, kind))
        account = self._before.get("cloud")
        if account and self.where_combo.findText(account) < 0:
            self.where_combo.addItem(account, (account, "drive"))
        for kind, (label, _options) in rclone_cmd.PROVIDERS.items():
            self.where_combo.addItem(f"Connect {label}…", ("", kind))
        self.where_combo.currentIndexChanged.connect(self._where_changed)
        self.client_id_edit = QLineEdit()
        self.client_id_edit.setPlaceholderText("Empty = the one rclone shares")
        self.client_secret_edit = QLineEdit()
        self.client_secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.client_help = QLabel(
            "Google is retiring the shared ID during 2026. If signing in or syncing fails, "
            '<a style="color:#7ab7ff;" '
            'href="https://rclone.org/drive/#making-your-own-client-id">create your own</a> '
            "(free) and enter it here.")
        self.client_help.setObjectName("subtle")
        self.client_help.setWordWrap(True)
        self.client_help.setOpenExternalLinks(True)
        self.signin_btn = QPushButton("Sign in")
        self.signin_btn.setAutoDefault(False)
        self.signin_btn.clicked.connect(self._toggle_signin)
        self._signin: CloudSignIn | None = None

        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText("server.example.com")
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(22)
        self.user_edit = QLineEdit()
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("Empty = use SSH key")
        self.remote_edit = QLineEdit()
        self.remote_edit.setPlaceholderText("/full/path, or a folder inside the user's home")
        self.servercmd_edit = QLineEdit()
        self.servercmd_edit.setPlaceholderText("Empty = 'unison' on the remote PATH")

        self.direction_combo = QComboBox()
        for key, label, _help in _DIRECTIONS:
            self.direction_combo.addItem(label, key)
        self.direction_help = QLabel()
        self.direction_help.setObjectName("subtle")
        self.direction_help.setWordWrap(True)
        self.direction_combo.currentIndexChanged.connect(self._explain_direction)

        self.autostart_box = QCheckBox("Start watching when UnisonMaster opens")
        self.preset_box = QCheckBox("Skip caches, node_modules and virtual environments")
        self.preset_box.setToolTip(
            "Adds this list to Ignores, where you can change it later:\n\n"
            + "\n".join(CODE_PRESET))
        self.preset_box.setChecked(True)
        self.preset_box.setVisible(not profile)

        form = QFormLayout()
        self._form = form
        form.addRow("Name:", self.name_edit)
        form.addRow("Local folder:", local_row)
        form.addRow("Sync with:", self.where_combo)
        form.addRow("Client ID:", self.client_id_edit)
        form.addRow("Client secret:", self.client_secret_edit)
        form.addRow("", self.client_help)
        form.addRow("", self.signin_btn)
        form.addRow("SSH host:", self.host_edit)
        form.addRow("Port:", self.port_spin)
        form.addRow("User:", self.user_edit)
        form.addRow("Password:", self.pass_edit)
        form.addRow("Remote folder:", self.remote_edit)
        form.addRow("Remote unison:", self.servercmd_edit)
        form.addRow("Direction:", self.direction_combo)
        form.addRow("", self.direction_help)
        form.addRow("", self.autostart_box)
        form.addRow("", self.preset_box)

        self.test_btn = QPushButton("Test connection")
        self.test_btn.setToolTip(
            "Log in and check Unison and the folder on the server. Changes nothing.")
        self.test_btn.setAutoDefault(False)
        self.test_btn.clicked.connect(self._test_connection)
        self.test_label = QLabel()
        self.test_label.setWordWrap(True)
        self.test_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.test_label.hide()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(self.test_btn)
        bottom.addStretch()
        bottom.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.test_label)
        layout.addLayout(bottom)

        if profile:
            self.name_edit.setText(profile.get("name", ""))
            self.local_edit.setText(profile.get("local", ""))
            self.host_edit.setText(profile.get("host", ""))
            self.port_spin.setValue(profile.get("port", 22))
            self.user_edit.setText(profile.get("user", ""))
            self.pass_edit.setText(profile.get("password", ""))
            self.remote_edit.setText(profile.get("remote", ""))
            self.servercmd_edit.setText(profile.get("servercmd", ""))
            self.autostart_box.setChecked(profile.get("autostart") is True)
            # -1 (nothing selected) for a direction this version does not know
            self.direction_combo.setCurrentIndex(
                self.direction_combo.findData(direction(profile)))
        if account:
            self.where_combo.setCurrentIndex(self.where_combo.findText(account))
        self._where_changed()

    # ---------- cloud accounts ----------

    def _account(self) -> tuple[str, str] | None:
        """(name, type) of the cloud account chosen; None for a server."""
        return self.where_combo.currentData()

    def _where_changed(self):
        account = self._account()
        for widget in (self.host_edit, self.port_spin, self.user_edit, self.pass_edit,
                       self.servercmd_edit):
            self._form.setRowVisible(widget, not account)
        for widget in (self.client_id_edit, self.client_secret_edit, self.client_help):
            self._form.setRowVisible(widget, bool(account) and account[1] == "drive")
        self._form.setRowVisible(self.signin_btn, bool(account))
        self.signin_btn.setText("Sign in again" if account and account[0] else "Sign in")
        self.remote_edit.setPlaceholderText(
            "Folder in the cloud, such as Documents/Work" if account
            else "/full/path, or a folder inside the user's home")
        self.test_btn.setToolTip(
            "Open the account and look for the folder. Changes nothing." if account
            else "Log in and check Unison and the folder on the server. Changes nothing.")
        for i, (_key, label, _help) in enumerate(_DIRECTIONS):
            self.direction_combo.setItemText(
                i, label.replace("server", "cloud") if account else label)
        self._explain_direction()

    def _toggle_signin(self):
        if self._signin:
            self._stop_signin()
            self._show_test([("warn", "The sign-in was cancelled.")])
            return
        if not rclone_cmd.find_rclone():
            self._show_test([("error", "Cloud pairs need the 'rclone' program. Install the "
                                       "'rclone' package and try again.")])
            return
        client_id = self.client_id_edit.text().strip()
        secret = self.client_secret_edit.text().strip()
        if bool(client_id) != bool(secret):
            self._show_test([("error", "Enter both the client ID and its secret, or neither.")])
            return
        name, kind = self._account()
        name = name or rclone_cmd.new_account_name(kind)
        try:
            rclone_cmd.save_account(name, kind, client_id, secret)
        except OSError as exc:
            self._show_test([("error", f"Could not save the account: {exc}")])
            return
        self._signin = CloudSignIn(self, name)
        self._signin.link.connect(lambda link: self._show_test([(
            "ok", f"Finish signing in in your browser. If it did not open, go to {link}")]))
        self._signin.finished.connect(lambda error: self._signin_done(name, kind, error))
        self.where_combo.setEnabled(False)
        self.signin_btn.setText("Cancel")
        self._signin.start()

    def _stop_signin(self):
        self._signin.cancel()  # and stays with the dialog, which owns it
        self._signin = None
        self.where_combo.setEnabled(True)
        self._where_changed()

    def _signin_done(self, name: str, kind: str, error: str):
        self._stop_signin()
        if error:
            self._show_test([("error", f"Could not sign in: {error}")])
            return
        if self.where_combo.findText(name) < 0:
            self.where_combo.insertItem(1, name, (name, kind))
        self.where_combo.setCurrentIndex(self.where_combo.findText(name))
        self._show_test([("ok", f"Signed in to {name}.")])

    def _explain_direction(self):
        i = self.direction_combo.currentIndex()
        if i < 0:
            self.direction_help.setText("Pick how this pair should sync.")
            return
        text = (_CLOUD_HELP[_DIRECTIONS[i][0]] + _CLOUD_BACKUPS if self._account()
                else _DIRECTIONS[i][2])
        self.direction_help.setText(text.format(deletions=(
            "Deletions are held back until you confirm them."
            if load_settings()["deletion_guard"] else
            "Files deleted on one side are DELETED on the other without asking "
            "(“Confirm deletions” is off in Settings).")))
        fit_height(self)

    def showEvent(self, event):
        super().showEvent(event)
        fit_height(self)

    def _browse_local(self):
        path = QFileDialog.getExistingDirectory(
            self, "Choose local folder", self.local_edit.text() or str(Path.home())
        )
        if path:
            self.local_edit.setText(path)

    def _validate(self):
        profile = self.profile()
        errors, warnings = check_pair(profile, self.others)
        if self.direction_combo.currentIndex() < 0:
            errors.append("Pick a direction.")
        if errors:
            QMessageBox.warning(self, "Check the pair", "\n\n".join(errors))
            return
        # a folder that vanished from an existing pair may be an unplugged
        # drive: leave that alone
        create = (profile["local"] != self._before.get("local")
                  and not os.path.isdir(profile["local"]))
        if create:
            warnings.append(
                f"{profile['local']} does not exist. It will be created, empty.")
        way = profile["direction"]
        if way != "both" and way != direction(self._before):
            warnings.append(self.direction_help.text())
        if warnings and QMessageBox.warning(
            self, "Are you sure?", "\n\n".join(warnings) + "\n\nSave this pair?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Save:
            return
        try:
            if create:
                os.makedirs(profile["local"], exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Check the pair", f"Could not create the folder: {exc}")
            return
        self.accept()

    def profile(self) -> dict:
        local = os.path.expanduser(self.local_edit.text().strip())
        remote = self.remote_edit.text().strip()
        account = self._account()
        if account:
            where = {"cloud": account[0], "remote": remote.strip("/")}
        else:
            where = self._server(remote)
        return {
            "name": self.name_edit.text().strip() or os.path.basename(local.rstrip("/")),
            "local": local,
            **where,
            "direction": self.direction_combo.currentData() or direction(self._before),
            "autostart": self.autostart_box.isChecked(),
            "ignores": list(CODE_PRESET) if self.preset_box.isChecked()
            and not self._before else [],
        }

    def _server(self, remote: str) -> dict:
        # unison takes ~ literally; paths without a leading / start at home
        if remote in ("~", "~/"):
            remote = "."
        elif remote.startswith("~/"):
            remote = remote[2:].lstrip("/")
        return {
            "host": self.host_edit.text().strip(),
            "port": self.port_spin.value(),
            "user": self.user_edit.text().strip(),
            "password": self.pass_edit.text(),
            "remote": remote,
            "servercmd": self.servercmd_edit.text().strip(),
        }

    # ---------- connection test ----------

    def _test_connection(self):
        profile = self.profile()
        errors, _warnings = check_pair(profile, [])
        if not errors and profile.get("password") and not shutil.which("sshpass"):
            errors = ["A password needs the 'sshpass' program on this computer. "
                      "Install it, or use an SSH key."]
        if not errors and "cloud" in profile and not rclone_cmd.find_rclone():
            errors = [rclone_cmd.preflight(profile)]
        if errors:
            self._show_test([("error", e) for e in errors])
            return
        proc = QProcess(self)
        if "cloud" in profile:
            program, args = rclone_cmd.find_rclone(), rclone_cmd.test_args(profile)
        else:
            env, _extra, program = process_env_and_sshcmd(profile)
            self._test_wrapper = program
            proc.setProcessEnvironment(env)
            # ControlPath=none: an already open connection would hide a wrong login
            args = ["-p", str(profile["port"]), "-o", "ControlPath=none",
                    *ssh_base_options(load_settings()),
                    f"{profile['user']}@{profile['host']}", probe_command(profile)]
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setStandardInputFile(QProcess.nullDevice())
        proc.finished.connect(lambda *_: self._test_finished(profile))
        proc.errorOccurred.connect(
            lambda error: error == QProcess.ProcessError.FailedToStart
            and self._test_finished(profile))
        self._test_proc = proc
        self.test_btn.setEnabled(False)
        self.test_btn.setText("Testing…")
        QTimer.singleShot(TEST_TIMEOUT_MS, proc, proc.kill)
        proc.start(program, args)

    def _test_finished(self, profile: dict):
        cleanup_wrapper(self._test_wrapper)
        proc, self._test_proc = self._test_proc, None
        out = bytes(proc.readAllStandardOutput()).decode(errors="replace")
        code = proc.exitCode()
        proc.deleteLater()
        self.test_btn.setEnabled(True)
        self.test_btn.setText("Test connection")
        self._show_test(
            rclone_cmd.read_test(code, out, profile) if "cloud" in profile
            else read_probe(out, profile, local_unison_version(), has_fsmonitor()))

    def _show_test(self, results: list[tuple[str, str]]):
        self.test_label.setText("<br>".join(
            f'<span style="color:{_LEVEL_MARKS[level][1]};">{_LEVEL_MARKS[level][0]}</span> '
            f"{escape(text)}" for level, text in results))
        self.test_label.show()
        fit_height(self)

    def done(self, result: int):
        if self._signin:
            self._stop_signin()
        if self._test_proc:
            self._test_proc.blockSignals(True)
            self._test_proc.kill()
            self._test_proc.waitForFinished(1000)
            cleanup_wrapper(self._test_wrapper)
        super().done(result)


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

        self.background_box = QCheckBox("Keep syncing when the window is closed")
        self.background_box.setToolTip(
            "Closing the window leaves an icon in the system tray (or, without a "
            "tray, a minimised window). Quit with Ctrl+Q or from the tray icon."
        )

        self.background_box.setChecked(settings.get("keep_running", False))
        self.compression_box.setChecked(settings.get("ssh_compression", False))
        self.ciphers_box.setChecked(settings.get("fast_ciphers", True))
        self.threads_spin.setValue(settings.get("max_threads", 20))
        self.resume_box.setChecked(settings.get("large_file_resume", False))
        self.threshold_spin.setValue(settings.get("large_file_threshold_mb", 100))
        self.threshold_spin.setEnabled(self.resume_box.isChecked())
        self.deletion_guard_box.setChecked(settings.get("deletion_guard", True))

        primary = QFormLayout()
        primary.addRow(self.deletion_guard_box)
        primary.addRow(self.background_box)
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

        info = QLabel("Transfer settings apply to all pairs the next time a sync or "
                      "watch starts.")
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
            "keep_running": self.background_box.isChecked(),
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
            "Name *.tmp   Name node_modules   Path docs/drafts\n"
            "Ignored files stay where they are; they are just not synced any more."
        )
        info.setObjectName("subtle")
        info.setWordWrap(True)
        self.editor = QPlainTextEdit()
        self.editor.setPlainText("\n".join(ignores or []))

        wizard_btn = QPushButton("Wizard…")
        wizard_btn.clicked.connect(self._open_wizard)
        self.code_btn = QPushButton("Add code preset")
        self.code_btn.setToolTip("Caches, node_modules, virtual environments:\n\n"
                            + "\n".join(CODE_PRESET))
        self.code_btn.clicked.connect(lambda: self._add(CODE_PRESET))

        self.git_label = QLabel()
        self.git_label.setWordWrap(True)
        self.git_btn = QPushButton("Skip worktree records")
        self.git_btn.setToolTip(
            "Extra Git checkouts are recorded with paths that only exist on one "
            "computer. This also leaves out the folders in .claude/worktrees, with "
            "any uncommitted work in them:\n\n" + "\n".join(GIT_WORKTREES))
        self.git_btn.clicked.connect(lambda: self._add(GIT_WORKTREES))
        git_row = QHBoxLayout()
        git_row.addWidget(self.git_label, 1)
        git_row.addWidget(self.git_btn)
        repos = find_git_repos(local_root) if local_root else []
        self.git_label.setText(
            f"⚠ {git_summary(repos)} History is synced too, so use Git on one side at "
            "a time: commits made on both at once can damage a repository."
            if repos else "")
        self.git_label.setVisible(bool(repos))
        self.git_btn.setVisible(bool(repos))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)

        bottom = QHBoxLayout()
        bottom.addWidget(wizard_btn)
        bottom.addWidget(self.code_btn)
        bottom.addStretch()
        bottom.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addWidget(info)
        layout.addWidget(self.editor)
        layout.addLayout(git_row)
        layout.addLayout(bottom)

    def showEvent(self, event):
        super().showEvent(event)
        fit_height(self)

    def _open_wizard(self):
        dlg = IgnoreWizardDialog(self, self.local_root)
        if dlg.exec():
            self._add(dlg.patterns())

    def _add(self, patterns: list[str]):
        existing = self.ignores()
        new = [p for p in patterns if p not in existing]
        if new:
            text = self.editor.toPlainText().rstrip()
            self.editor.setPlainText((text + "\n" if text else "") + "\n".join(new))

    def _validate(self):
        bad = bad_patterns(self.ignores())
        if bad:
            QMessageBox.warning(
                self, "Check the patterns",
                "These lines are not patterns Unison understands, and one is enough "
                "to stop every sync:\n\n  " + "\n  ".join(bad[:10])
                + "\n\nEach line starts with Name, Path, BelowPath or Regex, "
                "for example: Name *.log")
            return
        self.accept()

    def ignores(self) -> list[str]:
        return [ln.strip() for ln in self.editor.toPlainText().splitlines() if ln.strip()]
