"""Connection checks and single-file transfers for an authorized Android device."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

from PySide6.QtCore import QIODevice, QProcess, QProcessEnvironment, QSaveFile, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from flashdock.core.adb_workspace import (
    SHARED_ROOT, capture_screen, list_apps, network_counters, pair_wireless, set_app_enabled, shared_destination_exists,
    shared_entries, shared_storage, tool_report,
)
from flashdock.core.firmware_review import review_firmware
from flashdock.core.tools_manager import PlatformToolsManager


class _Probe(QThread):
    result = Signal(object, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.operation = None

    def run(self) -> None:
        try:
            self.result.emit(self.operation(), "")
        except ValueError as error:
            self.result.emit(None, str(error))
        except subprocess.TimeoutExpired:
            self.result.emit(None, "The operation timed out. Check the phone and try again.")
        except (OSError, RuntimeError):
            self.result.emit(None, "The operation failed. Check the connection and tool installation.")


class AdbWorkspaceDialog(QDialog):
    def __init__(self, adb, fastboot, mirror, selected_device, can_write, *, config, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ADB Workspace")
        self.resize(670, 500)
        self._adb = adb
        self._tools = PlatformToolsManager(adb, fastboot)
        self._mirror = mirror
        self._selected_device = selected_device
        self._can_write = can_write
        self._config = config
        self._target = None
        self._folder = SHARED_ROOT
        self._probe = None
        self._probe_callback = None
        self._worker = _Probe(self)
        self._worker.result.connect(self._probe_result)
        self._worker.finished.connect(self._probe_finished)
        self._transfer = None
        self._transfer_output = ""
        self._destination = None
        self._partial = None
        self._cancelled = False
        self._closing = False
        self._file_size = None
        self._batch_target = None
        self._batch_pending = []
        self._batch_current = ""

        layout = QVBoxLayout(self)
        self._device = QLabel()
        self._device.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self._device)
        tabs = QTabWidget()
        tabs.addTab(self._connection_page(), "Connection Check")
        tabs.addTab(self._files_page(), "Shared Files")
        tabs.addTab(self._apps_page(), "App Manager")
        tabs.addTab(self._firmware_page(), "Firmware Review")
        layout.addWidget(tabs)
        self._status = QLabel()
        self._status.setWordWrap(True)
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self._status)
        self._close = QPushButton("Close")
        self._close.clicked.connect(self.reject)
        layout.addWidget(self._close)
        self._timer = QTimer(self, interval=400)
        self._timer.timeout.connect(self._sync_target)
        self._timer.start()
        self._sync_target()
        self._refresh_tools()

    def _connection_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self._report = QLabel()
        self._report.setTextFormat(Qt.TextFormat.PlainText)
        self._report.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._report.setWordWrap(True)
        layout.addWidget(self._report)
        self._refresh = QPushButton("Refresh tool status")
        self._refresh.clicked.connect(self._refresh_tools)
        layout.addWidget(self._refresh)
        device_actions = QHBoxLayout()
        self._storage = QPushButton("Check storage")
        self._storage.clicked.connect(self._read_storage)
        self._traffic = QPushButton("Check network usage")
        self._traffic.clicked.connect(self._read_traffic)
        self._screenshot = QPushButton("Save screenshot…")
        self._screenshot.clicked.connect(self._save_screenshot)
        self._nickname = QPushButton("Set nickname…")
        self._nickname.clicked.connect(self._set_nickname)
        for button in (self._storage, self._traffic, self._screenshot, self._nickname):
            device_actions.addWidget(button)
        layout.addLayout(device_actions)
        guide = QLabel("On Android 11 or newer, open Wireless debugging and choose Pair device with pairing code.")
        guide.setWordWrap(True)
        layout.addWidget(guide)
        form = QGridLayout()
        self._address = QLineEdit()
        self._address.setPlaceholderText("192.168.1.10:37119")
        self._address.setAccessibleName("Phone pairing address")
        self._code = QLineEdit()
        self._code.setEchoMode(QLineEdit.EchoMode.Password)
        self._code.setMaxLength(6)
        self._code.setAccessibleName("Six-digit pairing code")
        self._pair = QPushButton("Pair over Wi-Fi")
        self._pair.clicked.connect(self._pair_phone)
        form.addWidget(QLabel("Pairing address"), 0, 0)
        form.addWidget(self._address, 0, 1)
        form.addWidget(QLabel("Pairing code"), 1, 0)
        form.addWidget(self._code, 1, 1)
        form.addWidget(self._pair, 2, 1)
        layout.addLayout(form)
        layout.addStretch()
        return page

    def _files_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        navigation = QHBoxLayout()
        self._up = QPushButton("Up")
        self._up.clicked.connect(self._go_up)
        navigation.addWidget(self._up)
        self._path = QLabel()
        self._path.setTextFormat(Qt.TextFormat.PlainText)
        navigation.addWidget(self._path, 1)
        self._browse = QPushButton("Refresh folder")
        self._browse.clicked.connect(self._refresh_folder)
        navigation.addWidget(self._browse)
        layout.addLayout(navigation)
        self._entries = QListWidget()
        self._entries.itemDoubleClicked.connect(self._open_folder)
        self._entries.currentItemChanged.connect(self._update_controls)
        layout.addWidget(self._entries)
        actions = QHBoxLayout()
        self._pull = QPushButton("Save selected file…")
        self._pull.clicked.connect(self._pull_file)
        self._push = QPushButton("Copy file to phone…")
        self._push.clicked.connect(self._push_file)
        self._cancel_transfer = QPushButton("Cancel transfer")
        self._cancel_transfer.clicked.connect(self._stop_transfer)
        for button in (self._pull, self._push, self._cancel_transfer):
            actions.addWidget(button)
        layout.addLayout(actions)
        self._progress = QProgressBar()
        self._progress.hide()
        layout.addWidget(self._progress)
        return page

    def _apps_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Enable or disable third-party apps for the phone's primary user."))
        filters = QHBoxLayout()
        self._app_action = QComboBox()
        self._app_action.addItem("Enable disabled apps", True)
        self._app_action.addItem("Disable enabled apps", False)
        self._app_action.currentIndexChanged.connect(self._clear_apps)
        filters.addWidget(self._app_action, 1)
        self._read_apps = QPushButton("Refresh installed apps")
        self._read_apps.clicked.connect(self._refresh_apps)
        filters.addWidget(self._read_apps)
        layout.addLayout(filters)
        self._apps = QListWidget()
        self._apps.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._apps.itemSelectionChanged.connect(self._update_controls)
        layout.addWidget(self._apps, 2)
        self._review_apps = QPushButton("Review selected apps…")
        self._review_apps.clicked.connect(self._review_app_changes)
        layout.addWidget(self._review_apps)
        self._app_results = QPlainTextEdit()
        self._app_results.setReadOnly(True)
        self._app_results.setAccessibleName("App change results")
        layout.addWidget(self._app_results, 1)
        return page

    def _device_key(self):
        device = self._selected_device()
        return (device.serial, device.mode) if device and device.serial else None

    def _firmware_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self._firmware_select = QPushButton("Choose firmware file…")
        self._firmware_select.clicked.connect(self._inspect_firmware)
        layout.addWidget(self._firmware_select)
        self._firmware_report = QPlainTextEdit()
        self._firmware_report.setReadOnly(True)
        self._firmware_report.setPlaceholderText("Select a manufacturer firmware ZIP or image to review it offline.")
        layout.addWidget(self._firmware_report)
        return page

    @Slot()
    def _inspect_firmware(self):
        if self._probe or self._transfer:
            return
        name, _ = QFileDialog.getOpenFileName(self, "Review firmware", filter="Firmware files (*.zip *.img)")
        if not name:
            return
        device = self._selected_device()
        codename = device.device if device else ""
        self._start_probe(
            lambda: review_firmware(Path(name), codename,
                                    interrupted=QThread.currentThread().isInterruptionRequested),
            self._show_firmware, "Calculating checksum and reading firmware metadata…",
        )

    @Slot(object, str)
    def _show_firmware(self, report, error):
        self._firmware_report.setPlainText(report or error)
        self._status.setText(error)

    @Slot()
    def _sync_target(self):
        latest = self._device_key()
        device = self._selected_device()
        if not latest:
            self._device.setText("No phone selected. Select an authorized phone in the FlashDock footer.")
        else:
            battery = f"{device.battery_level}%" if device.battery_level >= 0 else "Unknown"
            nickname = self._nicknames().get(device.serial, "")
            name = f"{nickname}  ·  {device.summary_line}" if nickname else device.summary_line
            android = f"Android {device.android_version}  |  " if device.android_version else ""
            self._device.setText(f"{name}  |  {device.mode}  |  {android}Battery {battery}")
        if latest != self._target:
            self._target = latest
            self._folder = SHARED_ROOT
            self._entries.clear()
            self._apps.clear()
            if not self._transfer and not self._probe:
                self._status.clear()
            if self._transfer:
                self._stop_transfer()
        elif self._transfer and self._partial is None and not self._can_write():
            self._stop_transfer()
        self._update_controls()
        if self._transfer and self._partial and self._file_size:
            try:
                self._progress.setValue(min(99, self._partial.stat().st_size * 100 // self._file_size))
            except OSError:
                pass

    def _entry(self):
        item = self._entries.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    @Slot()
    def _update_controls(self):
        idle = self._probe is None and self._transfer is None and self._batch_target is None
        ready = bool(self._adb.binary_path and self._target and self._target[1] == "system")
        entry = self._entry()
        self._path.setText(str(self._folder))
        self._refresh.setEnabled(idle)
        self._firmware_select.setEnabled(idle)
        self._pair.setEnabled(idle and bool(self._adb.binary_path) and not self._config.dry_run)
        self._pair.setToolTip("Pairing is unavailable during Dry Run." if self._config.dry_run else "")
        self._storage.setEnabled(idle and ready)
        self._traffic.setEnabled(idle and ready)
        self._screenshot.setEnabled(idle and ready)
        self._nickname.setEnabled(idle and bool(self._target))
        self._browse.setEnabled(idle and ready)
        self._up.setEnabled(idle and ready and self._folder != SHARED_ROOT)
        self._pull.setEnabled(idle and ready and bool(entry and not entry.directory))
        writes = self._can_write()
        self._push.setEnabled(idle and ready and writes)
        reason = "" if writes else "Available on Windows with Write Armed and Dry Run off."
        self._push.setToolTip(reason)
        self._app_action.setEnabled(idle)
        self._read_apps.setEnabled(idle and ready)
        self._review_apps.setEnabled(idle and ready and writes and bool(self._apps.selectedItems()))
        self._review_apps.setToolTip(reason)
        self._cancel_transfer.setEnabled(self._transfer is not None)

    def _start_probe(self, operation, show_result, message):
        if self._probe or self._transfer:
            return
        self._probe = self._worker
        self._probe.operation = operation
        self._probe_callback = show_result
        self._status.setText(message)
        self._update_controls()
        self._probe.start()

    @Slot(object, str)
    def _probe_result(self, result, error):
        callback = self._probe_callback
        if callback is not None:
            callback(result, error)

    @Slot()
    def _probe_finished(self):
        self._worker.operation = None
        self._probe_callback = None
        self._probe = None
        self._update_controls()
        if self._batch_target is not None:
            self._next_app_change()
        elif self._closing and self._transfer is None:
            super().reject()

    @Slot()
    def _refresh_tools(self):
        self._start_probe(lambda: tool_report(self._tools, self._mirror), self._show_report, "Checking tools…")

    @Slot(object, str)
    def _show_report(self, report, error):
        self._report.setText(report or error)
        self._status.setText(error)

    @Slot()
    def _pair_phone(self):
        if not self._pair.isEnabled():
            return
        code = self._code.text()
        self._code.clear()
        address = self._address.text().strip()
        self._start_probe(lambda: pair_wireless(self._adb, address, code), self._pair_result, "Pairing with the phone…")

    @Slot(object, str)
    def _pair_result(self, paired, error):
        if paired:
            self._status.setText("Paired. Check the device selector. To remove pairing, use Forget on the phone.")
        else:
            self._status.setText(error or "Pairing failed. Open a new pairing code on the phone and retry.")

    def _nicknames(self):
        saved = self._config.get("device_nicknames", {})
        return dict(saved) if isinstance(saved, dict) else {}

    @Slot()
    def _set_nickname(self):
        target = self._device_key()
        if not target:
            return
        nicknames = self._nicknames()
        name, accepted = QInputDialog.getText(
            self, "Local device nickname", "Nickname", text=nicknames.get(target[0], ""),
        )
        if accepted and self._device_key() == target:
            name = name.strip()[:64]
            if name:
                nicknames[target[0]] = name
            else:
                nicknames.pop(target[0], None)
            self._config.set("device_nicknames", nicknames)
            self._sync_target()

    @Slot()
    def _read_storage(self):
        target = self._device_key()
        if not target or target[1] != "system" or not self._storage.isEnabled():
            return
        self._start_probe(
            lambda: (target, shared_storage(self._adb, target[0])),
            self._show_usage, "Reading storage usage…",
        )

    @Slot()
    def _read_traffic(self):
        target = self._device_key()
        if not target or target[1] != "system" or not self._traffic.isEnabled():
            return
        self._start_probe(
            lambda: (target, network_counters(self._adb, target[0])),
            self._show_usage, "Reading network counters…",
        )

    @Slot(object, str)
    def _show_usage(self, result, error):
        if error:
            self._status.setText(error)
        elif result[0] == self._device_key():
            self._status.setText(result[1])

    @Slot()
    def _save_screenshot(self):
        target = self._device_key()
        if not target or target[1] != "system" or not self._screenshot.isEnabled():
            return
        name, _ = QFileDialog.getSaveFileName(self, "Save screenshot", "FlashDock-screen.png", "PNG images (*.png)")
        if name and self._device_key() == target:
            self._start_probe(
                lambda: (target, name, capture_screen(self._adb, target[0])),
                self._show_screenshot, "Capturing screen…",
            )

    @Slot(object, str)
    def _show_screenshot(self, result, error):
        if error:
            self._status.setText(error)
            return
        target, name, image = result
        if self._closing or target != self._device_key():
            self._status.setText("Screenshot discarded because the workspace or selected phone changed.")
            return
        output = QSaveFile(name)
        if output.open(QIODevice.OpenModeFlag.WriteOnly) and output.write(image) == len(image) and output.commit():
            self._status.setText("Screenshot saved.")
        else:
            self._status.setText("Could not save the screenshot.")

    @Slot()
    def _refresh_folder(self):
        self._sync_target()
        target = self._target
        folder = self._folder
        if self._probe or self._transfer or not target or target[1] != "system":
            return
        self._entries.clear()
        self._start_probe(
            lambda: (target, folder, shared_entries(self._adb, folder, target[0])),
            self._show_folder, "Reading shared storage…",
        )

    @Slot(object, str)
    def _show_folder(self, result, error):
        if error:
            self._status.setText(error)
            return
        target, folder, entries = result
        if target != self._device_key() or folder != self._folder:
            self._status.setText("The selected phone changed. Refresh the folder.")
            return
        for entry in entries:
            detail = "Folder" if entry.directory else f"{entry.size:,} bytes"
            item = QListWidgetItem(f"{entry.path.name}   ·   {detail}")
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self._entries.addItem(item)
        self._status.setText(f"{len(entries)} items")

    @Slot(QListWidgetItem)
    def _open_folder(self, item):
        entry = item.data(Qt.ItemDataRole.UserRole)
        if entry.directory and not (self._probe or self._transfer):
            self._folder = entry.path
            self._refresh_folder()

    @Slot()
    def _go_up(self):
        if self._folder != SHARED_ROOT:
            self._folder = self._folder.parent
            self._refresh_folder()

    @Slot()
    def _pull_file(self):
        entry = self._entry()
        target = self._target
        if not entry or entry.directory or not target or not self._pull.isEnabled():
            return
        name, _ = QFileDialog.getSaveFileName(self, "Save file from phone", entry.path.name)
        if not name or self._device_key() != target:
            return
        destination = Path(name)
        try:
            with NamedTemporaryFile(prefix=".flashdock-", dir=destination.parent, delete=False) as file:
                partial = Path(file.name)
        except OSError:
            self._status.setText("Could not create a temporary file in the selected destination.")
            return
        self._partial, self._destination = partial, destination
        self._file_size = entry.size
        self._start_transfer(target[0], ["pull", str(entry.path), str(partial)])

    @Slot()
    def _push_file(self):
        target, folder = self._target, self._folder
        if not target or not self._push.isEnabled():
            return
        name, _ = QFileDialog.getOpenFileName(self, "Choose a file to copy to the phone")
        if not name:
            return
        local = Path(name)
        if not local.is_file() or any(ord(char) < 32 or char == "\\" for char in local.name):
            self._status.setText("Choose a regular file with a portable file name.")
            return
        destination = folder / local.name
        if target != self._device_key() or folder != self._folder or not self._can_write():
            return
        self._start_probe(
            lambda: (target, local, destination, shared_destination_exists(self._adb, destination, target[0])),
            self._review_push, "Checking the destination on the phone…",
        )

    @Slot(object, str)
    def _review_push(self, result, error):
        if error:
            self._status.setText(error)
            return
        target, local, destination, exists = result
        if self._closing or target != self._device_key() or not self._can_write():
            self._status.setText("Copy cancelled because the selected phone or write state changed.")
            return
        choice = QMessageBox.question(
            self, "Copy to phone",
            f"Copy {local.name} to {destination} on {target[0]}? "
            + ("This will replace the existing file." if exists else "A file added there before transfer may be replaced."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes or not self._can_write() or target != self._device_key():
            self._status.setText("Copy cancelled.")
            return
        self._start_transfer(target[0], ["push", str(local), str(destination)])

    def _start_transfer(self, serial, arguments):
        self._cancelled = False
        self._transfer_output = ""
        process = self._transfer = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        try:
            adb_environment = self._adb._adb_environment()
        except OSError:
            self._finish_transfer(-1, QProcess.ExitStatus.CrashExit)
            return
        for key, value in adb_environment.items():
            environment.insert(key, value)
        process.setProcessEnvironment(environment)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._show_progress)
        process.finished.connect(self._finish_transfer)
        process.errorOccurred.connect(self._transfer_error)
        self._progress.setRange(0, 100 if self._file_size else 0)
        self._progress.setValue(0)
        self._progress.show()
        self._status.setText("Transferring file…")
        self._update_controls()
        process.start(self._adb.binary_path or "", ["-s", serial, *arguments])

    @Slot()
    def _show_progress(self):
        if not self._transfer:
            return
        output = self._transfer.readAllStandardOutput().data().decode(errors="replace")
        self._transfer_output = (self._transfer_output[-512:] + output)[-2048:]
        matches = re.findall(r"\[\s*(\d{1,3})%\]", self._transfer_output)
        if matches:
            self._progress.setRange(0, 100)
            self._progress.setValue(min(99, int(matches[-1])))

    @Slot()
    def _stop_transfer(self):
        if self._transfer:
            self._cancelled = True
            self._transfer.kill()

    @Slot(QProcess.ProcessError)
    def _transfer_error(self, error):
        if self._transfer and error == QProcess.ProcessError.FailedToStart:
            self._finish_transfer(-1, QProcess.ExitStatus.CrashExit)

    @Slot(int, QProcess.ExitStatus)
    def _finish_transfer(self, code, status):
        if not self._transfer:
            return
        success = (not self._cancelled and code == 0 and status == QProcess.ExitStatus.NormalExit
                   and self._target == self._device_key())
        partial, destination = self._partial, self._destination
        if partial:
            try:
                if success and partial.stat().st_size == self._file_size:
                    os.replace(partial, destination)
                else:
                    success = False
                partial.unlink(missing_ok=True)
            except OSError:
                success = False
        self._status.setText(
            "Transfer complete." if success else
            "Transfer incomplete. The phone may contain a partial file." if partial is None else
            "Transfer incomplete. No downloaded file was committed."
        )
        self._partial = self._destination = self._file_size = None
        self._transfer.deleteLater()
        self._transfer = None
        self._progress.hide()
        self._update_controls()
        if self._closing:
            super().reject()

    @Slot()
    def _clear_apps(self):
        self._apps.clear()
        self._update_controls()

    @Slot()
    def _refresh_apps(self):
        target = self._device_key()
        if not target or target[1] != "system" or not self._read_apps.isEnabled():
            return
        enabling = self._app_action.currentData()
        self._clear_apps()
        self._start_probe(
            lambda: (target, list_apps(self._adb, target[0], enabled=not enabling)),
            self._show_apps, "Reading installed apps…",
        )

    @Slot(object, str)
    def _show_apps(self, result, error):
        if error:
            self._status.setText(error)
        elif result[0] == self._device_key():
            self._apps.addItems(result[1])
            self._status.setText(f"{len(result[1])} matching apps.")

    @Slot()
    def _review_app_changes(self):
        target = self._device_key()
        if not target or target != self._target or not self._review_apps.isEnabled() or not self._can_write():
            return
        enabling = self._app_action.currentData()
        packages = [row.text() for row in self._apps.selectedItems()]
        action = "Enable" if enabling else "Disable"
        review = QMessageBox(self)
        review.setWindowTitle("Review app changes")
        review.setTextFormat(Qt.TextFormat.PlainText)
        review.setText(f"{action} {len(packages)} selected apps on {target[0]}?")
        review.setDetailedText("\n".join(packages))
        review.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        review.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if review.exec() != QMessageBox.StandardButton.Yes:
            return
        self._app_results.clear()
        self._batch_target = target
        self._batch_pending = packages
        self._next_app_change()

    def _next_app_change(self):
        target = self._batch_target
        if self._closing or target != self._device_key() or not self._can_write() or not self._batch_pending:
            for package in self._batch_pending:
                self._app_results.appendPlainText(f"{package}  ·  Skipped")
            self._batch_target = None
            self._batch_pending.clear()
            self._clear_apps()
            self._status.setText("Review the result for each app. Refresh to see its current state.")
            if self._closing:
                super().reject()
            return
        package = self._batch_current = self._batch_pending.pop(0)
        enabling = self._app_action.currentData()
        self._start_probe(
            lambda: set_app_enabled(self._adb, target[0], package, enabled=enabling),
            self._show_app_result,
            f"Updating {package}…",
        )

    @Slot(object, str)
    def _show_app_result(self, applied, error):
        detail = error or ("Updated" if applied else "Android did not confirm the change.")
        self._app_results.appendPlainText(f"{self._batch_current}  ·  {detail}")

    def reject(self):
        if self._transfer or self._probe:
            self._closing = True
            self._stop_transfer()
            if self._probe:
                self._probe.requestInterruption()
            self._close.setEnabled(False)
            self._status.setText("Waiting for the current operation to stop…")
            return
        super().reject()
