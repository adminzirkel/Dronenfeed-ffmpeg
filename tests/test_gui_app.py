"""Desktop app logic (without a window) and the default-scenario fallback."""

import socket
import sys
import time

import pytest

from dronesim import cli
from dronesim.gui import RESOLUTIONS, FeedController, GuiSettings, child_python, scenario_choices, stream_url


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_settings_roundtrip(tmp_path):
    path = tmp_path / "gui.json"
    assert GuiSettings.load(path) == GuiSettings()  # defaults when missing
    s = GuiSettings(scenario="orbit", resolution="960 x 540 (schonend)", port=8554, hud=False, autostart=False)
    s.save(path)
    assert GuiSettings.load(path) == s
    path.write_text('{"resolution": "nonsense", "unknown": 1, "port": 1554}')
    loaded = GuiSettings.load(path)
    assert loaded.resolution == GuiSettings.resolution and loaded.port == 1554


def test_defaults_and_choices():
    assert GuiSettings().scenario == "havelberg" and GuiSettings().port == 554
    names = [n for n, _ in scenario_choices()]
    assert names[0] == "havelberg" and "orbit" in names
    assert stream_url(554, "10.0.0.5") == "rtsp://10.0.0.5/drone"
    assert stream_url(8554, "10.0.0.5") == "rtsp://10.0.0.5:8554/drone"
    assert child_python()


def test_command_line():
    cmd = FeedController(python="py").command(GuiSettings(scenario="orbit", resolution="960 x 540 (schonend)",
                                                          port=8554, hud=False))
    assert cmd[:4] == ["py", "-m", "dronesim", "stream"]
    assert ["-s", "orbit"] == cmd[4:6] and "rtsp://0.0.0.0:8554/drone" in cmd
    assert "--stop-on-stdin-close" in cmd and "--no-hud" in cmd
    assert cmd[cmd.index("--width") + 1] == "960" and cmd[cmd.index("--height") + 1] == "540"


def _rtsp(sock, method, url, cseq, extra=""):
    sock.sendall(f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\n{extra}\r\n".encode())
    data = b""
    while b"\r\n\r\n" not in data:
        data += sock.recv(4096)
    return data.decode(errors="replace")


@pytest.mark.ffmpeg
def test_controller_runs_feed_counts_viewers_and_stops_cleanly():
    port = free_port()
    ctl = FeedController(extra_args=["--texture-size", "512", "--threads", "2", "--width", "320", "--height", "180"])
    settings = GuiSettings(scenario="orbit", resolution=list(RESOLUTIONS)[2], port=port)
    ctl.start(settings)
    lines = []
    try:
        deadline = time.time() + 30
        while ctl.phase != "läuft" and time.time() < deadline:
            time.sleep(0.1)
        assert ctl.phase == "läuft", "feed did not start"
        url = f"rtsp://127.0.0.1:{port}/drone"
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            reply = _rtsp(s, "SETUP", url + "/trackID=0", 1, "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n")
            session = reply.split("Session: ")[1].split(";")[0]
            _rtsp(s, "PLAY", url, 2, f"Session: {session}\r\n")
            deadline = time.time() + 5
            while ctl.viewers != 1 and time.time() < deadline:
                time.sleep(0.05)
            assert ctl.viewers == 1
            s.sendall(f"TEARDOWN {url} RTSP/1.0\r\nCSeq: 3\r\nSession: {session}\r\n\r\n".encode())
            deadline = time.time() + 5
            while ctl.viewers != 0 and time.time() < deadline:
                time.sleep(0.05)
            assert ctl.viewers == 0
    finally:
        code = ctl.stop(timeout=15)
        while not ctl.lines.empty():
            lines.append(ctl.lines.get())
    assert code == 0, "\n".join(lines)
    assert any("Fertig" in line for line in lines), "stdin close must end the feed gracefully"
    assert not ctl.running


def test_default_scenario_falls_back_when_3d_scene_unavailable(tmp_path, monkeypatch, capsys):
    def no_scene(args, scenario):
        if scenario.scene.type == "geo":
            raise OSError("kein Internet")
        return None

    monkeypatch.setattr(cli, "load_scene", no_scene)
    png = tmp_path / "s.png"
    common = ["--width", "160", "--height", "90", "--texture-size", "256", "-o", str(png)]
    assert cli.main(["snapshot", *common]) == 0  # default havelberg -> fallback orbit
    err = capsys.readouterr().err
    assert "nicht verfügbar" in err and "'orbit'" in err
    assert png.stat().st_size > 1000
    assert cli.main(["snapshot", "-s", "havelberg", *common]) == 1  # explicit choice: no silent fallback


def test_cli_defaults():
    args = cli.build_parser().parse_args(["stream"])
    assert args.scenario is None and cli.DEFAULT_SCENARIO == "havelberg"
    assert cli.DEFAULT_OUTPUT == "rtsp://0.0.0.0/drone"


@pytest.mark.skipif(sys.platform == "win32", reason="Tk smoke test uses X11")
def test_window_builds_if_tk_is_available(monkeypatch, tmp_path):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    from dronesim.gui import App

    monkeypatch.setattr("dronesim.gui.config_path", lambda: tmp_path / "gui.json")
    app = App(root, FeedController(python=sys.executable), GuiSettings())
    root.update()
    assert app.url.get().endswith("/drone") and app.status.get().startswith("○")
    root.destroy()
