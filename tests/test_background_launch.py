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
