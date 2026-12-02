import hashlib
import os
import subprocess
import sys
from pathlib import PurePosixPath
from textwrap import dedent
from unittest.mock import Mock, patch
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QFileDialog

from flashdock.config import Config
from flashdock.core.adb_workspace import (
    SHARED_ROOT, SharedEntry, list_apps, network_counters, pair_wireless, set_app_enabled, shared_destination_exists,
    shared_entries, shared_storage,
)
from flashdock.core.device import DeviceInfo
from flashdock.core.firmware_review import review_firmware
from flashdock.tools.adb import ADB
from flashdock.ui.widgets.adb_workspace_dialog import AdbWorkspaceDialog


def test_pair_code_sent_only_to_stdin():
    adb = Mock(spec=ADB, binary_path="adb")
    adb._adb_environment.return_value = {}
    response = subprocess.CompletedProcess([], 0, "Enter pairing code: Successfully paired", "")
    with patch("flashdock.core.adb_workspace.subprocess.run", return_value=response) as run:
        assert pair_wireless(adb, "192.168.0.2:36010", "123456")
        assert run.call_args.args[0] == ["adb", "pair", "192.168.0.2:36010"]
        assert run.call_args.kwargs["input"] == "123456\n"
        with pytest.raises(ValueError, match="IP address"):
            pair_wireless(adb, "-a:36010", "123456")
        run.assert_called_once()


def test_shared_storage_listing_preserves_names_and_filters_paths():
    adb = Mock(spec=ADB)
    adb.shell.return_value = Mock(success=True, stdout=(
        "regular file|12|/sdcard/Movie & trailer.mp4\0"
        "directory|0|/sdcard/Download\0"
        "symbolic link|0|/sdcard/link\0"
        "regular file|12|/sdcard/Download/child\0"
        "regular empty file|0|/sdcard/Empty.txt\0"
    ))
    entries = shared_entries(adb, SHARED_ROOT, "TEST")
    assert [item.path.name for item in entries] == ["Download", "Empty.txt", "Movie & trailer.mp4"]
    assert adb.shell.call_args.kwargs["serial"] == "TEST"
    with pytest.raises(ValueError, match="shared storage"):
        shared_entries(adb, PurePosixPath("/sdcard/../data"), "TEST")

    adb.shell.return_value = Mock(success=True, stdout="Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/fuse 8388608 1048576 7340032 13% /storage/emulated\n")
    assert shared_storage(adb, "TEST") == "7.0 GiB free of 8.0 GiB"


def test_workspace_cancels_transfer_if_selected_phone_changes(qtbot, tmp_path, monkeypatch):
    adb = Mock(spec=ADB, binary_path="adb")
    device = DeviceInfo(serial="FIRST", model="Test phone", mode="system")
    monkeypatch.setattr(AdbWorkspaceDialog, "_refresh_tools", lambda self: None)
    dialog = AdbWorkspaceDialog(adb, Mock(), Mock(), lambda: device, lambda: False,
                                config=Config(path=tmp_path / "config.json"))
    qtbot.addWidget(dialog)
    assert not dialog._push.isEnabled()
    entry = SharedEntry(SHARED_ROOT / "report.txt", False, 3)
    dialog._show_folder((("FIRST", "system"), SHARED_ROOT, [entry]), "")
    dialog._entries.setCurrentRow(0)
    assert dialog._pull.isEnabled()

    destination = tmp_path / "result.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(destination), ""))
    process = Mock()
    monkeypatch.setattr(dialog, "_start_transfer", lambda *args: setattr(dialog, "_transfer", process))
    dialog._pull_file()
    dialog._partial.write_bytes(b"abc")
    partial = dialog._partial
    device = DeviceInfo(serial="OTHER", mode="system")
    dialog._sync_target()
    process.kill.assert_called_once()
    dialog._finish_transfer(0, QProcess.ExitStatus.NormalExit)
    assert not destination.exists() and not partial.exists()


def test_copy_checks_the_reviewed_destination():
    adb = Mock(spec=ADB)
    destination = SHARED_ROOT / "O'Reilly.txt"
    adb.shell.return_value = Mock(success=True, stdout="file\n")
    assert shared_destination_exists(adb, destination, "TEST")
    assert adb.shell.call_args.kwargs["serial"] == "TEST"
    assert "'/sdcard/O'\"'\"'Reilly.txt'" in adb.shell.call_args.args[0]
    adb.shell.return_value = Mock(success=True, stdout="unsupported\n")
    with pytest.raises(ValueError, match="folder or link"):
        shared_destination_exists(adb, destination, "TEST")


def test_network_counters_show_only_interface_names_and_byte_counts():
    adb = Mock(spec=ADB, binary_path="adb")
    adb._adb_environment.return_value = {}
    response = subprocess.CompletedProcess([], 0, """
        [{"ifname":"wlan0","address":"12:34:56:78:9a:bc",
          "stats644":{"rx":{"bytes":1048576},"tx":{"bytes":2097152}}}]
    """)
    with patch("flashdock.core.adb_workspace.subprocess.run", return_value=response) as run:
        output = network_counters(adb, "TEST")
        assert "wlan0  Received 1.00 MiB  ·  Sent 2.00 MiB" in output
        assert "12:34" not in output
        assert run.call_args.args[0][1:3] == ["-s", "TEST"]


def test_packages_are_validated_and_targeted():
    adb = Mock(spec=ADB)
    adb.shell.return_value = Mock(success=True, stdout="package:com.example.app\npackage:bad;input\n")
    assert list_apps(adb, "TEST", enabled=True) == ["com.example.app"]
    adb.shell.assert_called_once_with("pm list packages -3 -e --user 0", serial="TEST", timeout=15)
    with pytest.raises(ValueError):
        set_app_enabled(adb, "TEST", "bad;input", enabled=True)
    adb.shell.return_value = Mock(success=True, stdout="Package com.example.app new state: disabled-user")
    assert set_app_enabled(adb, "TEST", "com.example.app", enabled=False)
    adb.shell.assert_called_with("pm disable-user --user 0 com.example.app", serial="TEST", timeout=15)


def test_batch_skips_remaining_apps_when_target_changes(qtbot, tmp_path, monkeypatch):
    adb = Mock(spec=ADB, binary_path="adb")
    device = DeviceInfo(serial="FIRST", mode="system")
    monkeypatch.setattr(AdbWorkspaceDialog, "_refresh_tools", lambda self: None)
    dialog = AdbWorkspaceDialog(adb, Mock(), Mock(), lambda: device, lambda: True,
                                config=Config(path=tmp_path / "config.json"))
    qtbot.addWidget(dialog)
    dialog._batch_target = ("FIRST", "system")
    dialog._batch_pending = ["com.example.first", "com.example.second"]

    def update(*args, **kwargs):
        # Simulate a target change after the first dispatched operation.
        nonlocal device
        device = DeviceInfo(serial="OTHER", mode="system")
        return Mock(success=True, stdout="Package com.example.first new state: enabled")

    adb.shell.side_effect = update
    dialog._next_app_change()
    qtbot.waitUntil(lambda: dialog._batch_target is None)
    adb.shell.assert_called_once_with("pm enable --user 0 com.example.first", serial="FIRST", timeout=15)
    assert "com.example.first  ·  Updated" in dialog._app_results.toPlainText()
    assert "com.example.second  ·  Skipped" in dialog._app_results.toPlainText()


def test_firmware_review_hashes_and_checks_declared_target(tmp_path):
    path = tmp_path / "stock.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("META-INF/com/android/metadata", "pre-device=first|second\n")
        archive.writestr("payload.bin", b"test payload")

    result = review_firmware(path, "second")
    assert hashlib.sha256(path.read_bytes()).hexdigest() in result
    assert "payload.bin" in result
    assert "second (listed in the OTA metadata)" in result
    assert "other (missing from the OTA target list)" in review_firmware(path, "other")
    assert "cancelled" in review_firmware(path, interrupted=lambda: True)
    path.write_bytes(b"truncated ZIP")
    with pytest.raises(ValueError, match="Could not read"):
        review_firmware(path)


def test_workspace_worker_survives_refresh_and_dialog_cleanup(tmp_path):
    # Exercise the standalone event loop as well as the dialog-owned worker's native lifetime.
    check = dedent("""
        import sys
        from pathlib import Path
        from unittest.mock import Mock, patch

        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QWidget

        from flashdock.config import Config
        from flashdock.ui.widgets.adb_workspace_dialog import AdbWorkspaceDialog

        app = QApplication([])
        parent = QWidget()
        config = Config(path=Path(sys.argv[1]))
        refreshed = []

        def open_workspace():
            dialog = AdbWorkspaceDialog(Mock(binary_path=None), Mock(), Mock(),
                                        lambda: None, lambda: False, config=config, parent=parent)
            def finish():
                if dialog._probe is not None:
                    QTimer.singleShot(20, finish)
                    return
                if not refreshed:
                    refreshed.append(True)
                    dialog._refresh_tools()
                    QTimer.singleShot(20, finish)
                    return
                assert dialog._report.text() == "ADB  Missing"
                dialog.reject()
            QTimer.singleShot(20, finish)
            dialog.exec()
            dialog.deleteLater()
            QTimer.singleShot(10, app.quit)

        with patch("flashdock.ui.widgets.adb_workspace_dialog.tool_report", return_value="ADB  Missing"):
            QTimer.singleShot(0, open_workspace)
            app.exec()
        assert refreshed
    """)
    run = subprocess.run(
        [sys.executable, "-c", check, str(tmp_path / "config.json")],
        capture_output=True, text=True, timeout=15,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    assert run.returncode == 0, run.stderr
