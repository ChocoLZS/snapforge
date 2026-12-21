"""GUI 后台启动与 CLI 分发。"""

import os
import subprocess
import sys

from snapforge import cli


def test_gui_detaches_and_waits_for_ready(monkeypatch):
    def launch(cmd, **kwargs):
        assert cmd == [sys.executable, "-m", "snapforge", "--foreground",
                       "--tray", "--settings", "--log", "DEBUG"]
        assert kwargs["start_new_session"]
        assert all(kwargs[key] == subprocess.DEVNULL for key in ("stdin", "stdout", "stderr"))
        fd, = kwargs["pass_fds"]
        assert kwargs["env"]["SNAPFORGE_READY_FD"] == str(fd)
        os.write(fd, b"1")

    monkeypatch.setattr(subprocess, "Popen", launch)
    assert cli.main(["--tray", "--settings", "--log", "DEBUG"]) == 0


def test_early_exit_reports_failure(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: None)
    assert cli.main(["--show"]) != 0
    assert "--foreground" in capsys.readouterr().err


def test_foreground_and_commands_stay_synchronous(monkeypatch):
    monkeypatch.setattr(cli, "_launch_background", lambda args: 99)
    monkeypatch.setattr(cli, "_start_gui", lambda args: 7)
    monkeypatch.setattr(cli, "_cmd_capture", lambda args: 8)
    assert cli.main([]) == 99
    assert cli.main(["--foreground"]) == 7
    assert cli.main(["capture"]) == 8


def test_timeout_stops_child(monkeypatch, capsys):
    from unittest.mock import Mock

    proc = Mock()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(cli.socket.socket, "recv", Mock(side_effect=TimeoutError))
    assert cli.main([]) == 1
    proc.kill.assert_called_once()
    proc.wait.assert_called_once()
    assert "超时" in capsys.readouterr().err


def test_foreground_exit_after_cancel(tmp_path):
    # 用独立进程测试真实 SIGINT，避免影响 pytest 的信号处理和 Qt 事件循环。
    script = """
import os
import signal
import sys
from PySide6.QtCore import QTimer
from snapforge import app, cli

original = app.create_app

def create(argv):
    qt, controller = original(argv)
    qt.setQuitOnLastWindowClosed(False)
    def cancel_then_exit():
        # 离屏测试不读取桌面，只跳过冻结屏幕和显示遮罩。
        app.CaptureOverlay.start = lambda self, *a, **kw: None
        controller._start_overlay("region", 0)
        controller.overlay.cancel()
        assert controller.overlay is None
        print("cancelled", flush=True)
        if sys.argv[1] == "tray":
            menu = controller._build_tray_menu()
            next(a for a in menu.actions() if a.text() == "退出").trigger()
        else:
            os.kill(os.getpid(), signal.SIGINT)
    QTimer.singleShot(0, cancel_then_exit)
    QTimer.singleShot(3000, lambda: qt.exit(99))
    return qt, controller

app.create_app = create
sys.exit(cli.main(["--foreground", "--tray"]))
"""
    for mode in ("tray", "interrupt"):
        result = subprocess.run(
            [sys.executable, "-c", script, mode], capture_output=True, text=True, timeout=10,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "DISPLAY": ":9999",
                 "SNAPFORGE_LOG": "INFO", "SNAPFORGE_HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
        )
        assert "cancelled" in result.stdout, result.stderr
        assert result.returncode == 0, result.stderr
        assert "SnapForge 退出" in result.stderr
        assert "KeyboardInterrupt" not in result.stderr


def test_background_tray_quit_does_not_announce_residency(tmp_path):
    """后台子进程已发出就绪通知后，从托盘退出应结束进程且不提示常驻。"""
    import socket

    script = """
from unittest.mock import Mock
from PySide6.QtCore import QTimer
from snapforge import app, cli

original = app.create_app
tray = Mock()

def create(argv):
    qt, controller = original(argv)
    qt.setQuitOnLastWindowClosed(False)
    controller.settings.general.first_run_done = True
    controller.tray = tray
    controller._tray_notice_shown = False
    menu = controller._build_tray_menu()
    def exit_from_menu():
        next(a for a in menu.actions() if a.text() == "退出").trigger()
    QTimer.singleShot(100, exit_from_menu)
    QTimer.singleShot(3000, lambda: qt.exit(99))
    return qt, controller

app.create_app = create
status = cli.main(["--foreground"])
tray.hide.assert_called_once()
tray.showMessage.assert_not_called()
raise SystemExit(status)
"""
    parent, child = socket.socketpair()
    with parent, child:
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=10,
            start_new_session=True, pass_fds=(child.fileno(),),
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "DISPLAY": ":9999",
                 "SNAPFORGE_READY_FD": str(child.fileno()), "SNAPFORGE_HOME": str(tmp_path),
                 "TMPDIR": str(tmp_path)},
        )
        child.close()
        assert result.returncode == 0, result.stderr
        assert parent.recv(1) == b"1"


def test_quit_continues_after_save_error_and_ignores_reentry(qapp):
    from unittest.mock import Mock
    from snapforge.app import SnapForgeApp

    app = Mock(_quitting=False, editor_windows=[], gif_editors=[])
    app.library.close.side_effect = lambda: SnapForgeApp.quit(app)
    app.settings.save_to_disk.side_effect = OSError("disk full")
    SnapForgeApp.quit(app)
    app.tray.hide.assert_called_once()
    app.history.close.assert_called_once()
    app._ipc.stop.assert_called_once()
    app.application.quit.assert_called_once()
