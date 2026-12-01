"""Desktop app logic (with and without a window) and the default-scenario fallback."""

import shutil
import socket
import sys
import textwrap
import time

import pytest

from dronesim import cli
from dronesim.config import BridgeConfig, project_root
from dronesim.gui import (RESOLUTIONS, FeedController, SelftestController, fallback_rtsp_port, format_status,
                          output_rows, parse_resolution, preview_target, resolution_label, scenario_choices)
from dronesim.modules import MODULES

SMALL = ["--texture-size", "512", "--threads", "2", "--width", "320", "--height", "180"]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_choices_and_resolutions():
    names = [n for n, _ in scenario_choices()]
    assert names[0] == "havelberg" and "orbit" in names
    assert resolution_label(1280, 720) == "1280 x 720 (HD)" and resolution_label(800, 600) == "800 x 600"
    assert parse_resolution("960 x 540 (schonend)") == (960, 540) and parse_resolution("800 x 600") == (800, 600)
    assert all(parse_resolution(label) == size for label, size in RESOLUTIONS.items())


def test_output_rows_follow_config():
    cfg = BridgeConfig.default()
    cfg.network.bind = "10.0.0.5"
    cfg.outputs["cot"]["enabled"] = True
    rows = output_rows(cfg)
    assert [r["name"] for r in rows] == list(MODULES)
    by = {r["name"]: r for r in rows}
    assert by["rtsp_mp2t"]["enabled"] and by["cot"]["enabled"] and not by["srt"]["enabled"]
    assert by["rtsp_mp2t"]["addresses"] == ["rtsp://10.0.0.5/drone"]
    assert by["rtsp_h264"]["carries"] == "nur Video"


def test_format_status():
    assert format_status(None, False, True) == "○ aus"
    assert format_status(None, True, False) == "– gestoppt"
    assert format_status(None, True, True) == "… startet"
    assert format_status({"state": "läuft", "clients": 2, "detail": ""}, True, True) == "● läuft (2 verbunden)"
    text = format_status({"state": "bereit", "clients": 0, "detail": "wartet auf Zuschauer"}, True, True)
    assert text == "◌ bereit – wartet auf Zuschauer"
    assert format_status({"state": "Fehler", "detail": "Port belegt"}, True, True).startswith("✘ Fehler – Port belegt")


def test_preview_target_and_fallback_port():
    cfg = BridgeConfig.default()
    assert preview_target(cfg) == ("rtsp://127.0.0.1:554/drone", ["-rtsp_transport", "tcp"])
    cfg.outputs["rtsp_mp2t"]["enabled"] = False
    assert preview_target(cfg) is None
    cfg.outputs["rtmp_video"]["enabled"] = True
    assert preview_target(cfg)[0] == "rtmp://127.0.0.1:1935/live/drone"
    assert fallback_rtsp_port(cfg) == 8554
    cfg.outputs["rtsp_h264"]["enabled"] = True
    assert fallback_rtsp_port(cfg) == 8555


def test_feed_command_and_status_lines(tmp_path):
    ctl = FeedController(command=["py", "-m", "dronesim"])
    cmd = ctl.command(tmp_path / "c.toml")
    assert cmd[:6] == ["py", "-m", "dronesim", "run", "-c", str(tmp_path / "c.toml")]
    assert "--status-lines" in cmd and "--stop-on-stdin-close" in cmd
    assert ctl.handle_line("[dronesim] Lade Geodaten ...") and ctl.phase.startswith("lädt Geodaten")
    status = ('@@STATUS {"frames": 25, "modules": [{"name": "rtsp_mp2t", "state": "läuft", "clients": 2}, '
              '{"name": "rtmp_video", "state": "bereit", "clients": 1}, {"name": "cot", "state": "läuft", "clients": null}]}')
    assert ctl.handle_line(status) is False, "status lines are not shown in the log"
    assert ctl.phase == "läuft" and ctl.frames == 25 and ctl.viewers == 3
    assert ctl.handle_line("RTSP-Server kann 0.0.0.0:554 nicht öffnen. Ports unter 1024 ...")
    assert ctl.port_permission_error
    st = SelftestController(command=["py", "-m", "dronesim"])
    assert st.command(tmp_path / "c.toml", tmp_path / "r.md")[3:] == ["selftest", "-c", str(tmp_path / "c.toml"),
                                                                      "-o", str(tmp_path / "r.md")]


def _config(tmp_path, body):
    path = tmp_path / "config.toml"
    path.write_text(textwrap.dedent(body))
    return path


@pytest.mark.ffmpeg
def test_controller_runs_feed_reports_clients_and_stops_cleanly(tmp_path):
    port = free_port()
    path = _config(tmp_path, f"""
        [source]
        scenario = "orbit"
        [outputs.rtsp_mp2t]
        enabled = true
        port = {port}
    """)
    ctl = FeedController(extra_args=SMALL)
    ctl.start(path)
    lines = []
    try:
        deadline = time.time() + 40
        while ctl.phase != "läuft" and time.time() < deadline:
            time.sleep(0.1)
        assert ctl.phase == "läuft", "feed did not start"
        assert ctl.statuses["rtsp_mp2t"]["state"] == "bereit"
        url = f"rtsp://127.0.0.1:{port}/drone"
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            def rtsp(method, cseq, extra=""):
                s.sendall(f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\n{extra}\r\n".encode())
                data = b""
                while b"\r\n\r\n" not in data:
                    data += s.recv(4096)
                return data.decode(errors="replace")

            session = rtsp("SETUP", 1, "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n").split("Session: ")[1].split(";")[0]
            rtsp("PLAY", 2, f"Session: {session}\r\n")
            deadline = time.time() + 8  # status lines come every 2 s
            while ctl.viewers != 1 and time.time() < deadline:
                time.sleep(0.1)
            assert ctl.viewers == 1 and ctl.statuses["rtsp_mp2t"]["state"] == "läuft"
    finally:
        code = ctl.stop(timeout=15)
        while not ctl.lines.empty():
            lines.append(ctl.lines.get())
    assert code == 0, "\n".join(lines)
    assert any("Fertig" in line for line in lines), "stdin close must end the feed gracefully"
    assert not any(line.startswith("@@STATUS") for line in lines)
    assert not ctl.running


@pytest.mark.ffmpeg
def test_selftest_controller(tmp_path):
    path = _config(tmp_path, """
        [source]
        scenario = "orbit"
        [outputs.rtsp_mp2t]
        enabled = false
        [outputs.cot]
        enabled = true
        rate_hz = 4.0
        [outputs.json_udp]
        enabled = true
    """)
    st = SelftestController(extra_args=["--seconds", "2"])
    st.start(path, tmp_path / "selftest-ergebnis.md")
    deadline = time.time() + 90
    while st.running and time.time() < deadline:
        time.sleep(0.2)
    assert st.returncode == 0
    assert st.verdict() == "2 von 2 Ausgaben technisch in Ordnung"
    assert st.result_path == tmp_path / "selftest-ergebnis.md" and st.result_path.is_file()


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
def test_window_builds_and_saves_choices(tmp_path):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    from dronesim.gui import App

    path = tmp_path / "config.toml"
    shutil.copy(project_root() / "config.toml", path)
    cfg = BridgeConfig.load(path)
    app = App(root, FeedController(command=[sys.executable, "-m", "dronesim"]), cfg)
    root.update()
    try:
        assert list(app.rows) == list(MODULES)
        assert app.rows["rtsp_mp2t"]["var"].get() and not app.rows["cot"]["var"].get()
        assert app.rows["rtsp_mp2t"]["address"].get().endswith("/drone")
        assert app.rows["cot"]["status"].get() == "○ aus" and app.rows["rtsp_mp2t"]["status"].get() == "– gestoppt"
        assert app.status.get().startswith("○") and str(app.result_btn["state"]) == "disabled"

        app.rows["cot"]["check"].invoke()  # tick CoT
        app.resolution.set("960 x 540 (schonend)")
        app.scenario.set(app._label_for("orbit"))
        assert app._save_source()
        text = path.read_text(encoding="utf-8")
        again = BridgeConfig.load(path)
        assert again.outputs["cot"]["enabled"] and again.source.scenario == "orbit" and again.video.width == 960
        assert "# Cursor on Target" in text and "# Ausgabe-Module" in text, "comments must survive"

        app.ctl.handle_line('@@STATUS {"frames": 5, "modules": [{"name": "cot", "state": "läuft", "clients": null, '
                            '"detail": "", "addresses": ["udp://10.9.9.9:6969"]}]}')
        app.ctl.proc = type("P", (), {"poll": lambda self: None, "returncode": None})()  # pretend running
        app.poll()
        assert app.rows["cot"]["status"].get() == "● läuft" and app.rows["cot"]["address"].get() == "udp://10.9.9.9:6969"
        assert str(app.rows["cot"]["check"]["state"]) == "disabled", "no changes while running"
        app.ctl.proc = None
    finally:
        root.destroy()
