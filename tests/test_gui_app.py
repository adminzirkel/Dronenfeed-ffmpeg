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
                          output_rows, parse_resolution, preview_target, resolution_label, scenario_choices,
                          needs_target, rtsp_port_changes, short_detail, status_view)

from cfgutil import isolated
from dronesim.modules import MODULES

SMALL = ["--texture-size", "512", "--threads", "2", "--width", "320", "--height", "180"]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_choices_and_resolutions():
    names = [n for n, _ in scenario_choices()]
    assert names[0] == "orbit" and names[-1] == "havelberg"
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


def test_status_view():
    assert status_view(None, False, True) == ("aus", "off")
    assert status_view(None, True, False) == ("gestoppt", "off")
    assert status_view(None, True, True) == ("startet …", "warn")
    assert status_view({"state": "läuft", "clients": 2, "detail": ""}, True, True) == ("läuft · 2 verbunden", "ok")
    assert status_view({"state": "bereit", "clients": 0, "detail": "wartet auf Zuschauer"}, True, True) == \
        ("bereit · wartet auf Zuschauer", "accent")
    assert status_view({"state": "Fehler", "detail": "Port belegt"}, True, True) == ("Fehler · Port belegt", "error")
    assert format_status({"state": "läuft"}, True, True) == "läuft"


def test_short_detail():
    assert short_detail("49 Bilder dekodiert (1012 KiB empfangen)") == "49 Bilder"
    assert short_detail("48 von 48 KLV-PTS = Video-PTS") == "48/48 gleich"
    assert short_detail("52.47230, 13.40041, 150 m") == "52.4723, 13.4004, 150 m"
    assert short_detail("ffprobe (RTSP/TCP): h264, klv") == "h264, klv"
    assert len(short_detail("x" * 80)) == 26


def test_help_texts_cover_all_outputs_and_options():
    from dronesim.gui_help import CHIP_COLORS, CHOICES, OPTION_INFO, OUTPUT_HELP, topics

    assert set(OUTPUT_HELP) == set(MODULES)
    for name, cls in MODULES.items():
        h = OUTPUT_HELP[name]
        assert h["short"] and h["what"] and h["sitaware"] and set(h["chips"]) <= set(CHIP_COLORS)
        for key, default in cls.DEFAULTS.items():
            if key != "enabled":
                assert key in OPTION_INFO, (name, key)
            if (name, key) in CHOICES:
                assert default in [v for v, _ in CHOICES[(name, key)]], (name, key)
    ids = [t[0] for t in topics()]
    assert ids[0] == "start" and all(f"out:{n}" in ids for n in MODULES)
    assert {"selbsttest", "netzwerk", "probleme", "bedienung"} <= set(ids)


def test_option_helpers():
    from dronesim.gui_help import convert_option, option_relevant, validate_options

    assert convert_option(554, " 8554 ") == 8554 and convert_option(1.0, "2,5") == 2.5
    assert convert_option(True, False) is False and convert_option("x", "  a ") == "a"
    with pytest.raises(ValueError, match="ganze Zahl"):
        convert_option(554, "abc")
    assert validate_options("rtsp_mp2t", {"port": 0, "path": "/drone"}) == {"port": "erlaubt: 1 bis 65535"}
    assert "target" in validate_options("udp_ts_klv", {"target": "nur-text", "ttl": 1, "pkt_size": 1316})
    assert validate_options("udp_ts_klv", {"target": "192.168.1.20:5000", "ttl": 1, "pkt_size": 1316}) == {}
    assert "url" in validate_options("rtmp_video", {"mode": "push", "url": "", "port": 1935})
    cot = {"transport": "tcp_listen", "target": "", "port": 8087, "rate_hz": 1.0, "stale_s": 10.0}
    assert validate_options("cot", cot) == {}
    assert "target" in validate_options("cot", {**cot, "transport": "udp"})
    assert not option_relevant("cot", "target", cot) and option_relevant("cot", "port", cot)
    assert option_relevant("cot", "target", {"transport": "udp"}) and not option_relevant("cot", "port", {"transport": "udp"})
    assert option_relevant("srt", "target", {"mode": "caller"}) and not option_relevant("srt", "port", {"mode": "caller"})
    assert option_relevant("rtmp_video", "url", {"mode": "push"}) and not option_relevant("rtmp_video", "url", {"mode": "listen"})
    assert option_relevant("rtsp_mp2t", "port", {})


def test_preview_target_and_fallback_port():
    cfg = BridgeConfig.default()
    assert preview_target(cfg) == ("rtsp://127.0.0.1:554/drone", ["-rtsp_transport", "tcp"])
    cfg.outputs["rtsp_mp2t"]["enabled"] = False
    assert preview_target(cfg)[0] == "rtsp://127.0.0.1:554/drone-h264"
    cfg.outputs["rtsp_h264"]["enabled"] = False
    cfg.outputs["rtmp_video"]["enabled"] = False
    assert preview_target(cfg) is None
    cfg.outputs["rtmp_video"]["enabled"] = True
    assert preview_target(cfg)[0] == "rtmp://127.0.0.1:1935/live/drone"
    assert fallback_rtsp_port(cfg) == 8554
    cfg.outputs["srt"]["port"] = 8554
    assert fallback_rtsp_port(cfg) == 8555
    assert rtsp_port_changes(cfg, 554, 8555) == {"outputs.rtsp_mp2t": {"port": 8555},
                                                 "outputs.rtsp_h264": {"port": 8555}}
    assert not needs_target(cfg, "rtsp_mp2t") and needs_target(cfg, "udp_ts_klv")
    cfg.outputs["udp_ts_klv"]["target"] = "192.168.1.20:12345"
    assert not needs_target(cfg, "udp_ts_klv")
    assert needs_target(cfg, "cot")  # CoT over UDP to 127.0.0.1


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
    path.write_text(isolated(body))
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
def test_window_builds_and_works(tmp_path):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    from dronesim.gui import VIEWS, App

    path = tmp_path / "config.toml"
    shutil.copy(project_root() / "config.toml", path)
    cfg = BridgeConfig.load(path)
    app = App(root, FeedController(command=[sys.executable, "-m", "dronesim"]), cfg)
    root.update()
    try:
        # outputs view: one card per module, state from config
        assert list(app.cards) == list(MODULES)
        assert app.cards["rtsp_mp2t"]["toggle"].get() and not app.cards["cot"]["toggle"].get()
        assert app.cards["rtsp_mp2t"]["address"].get().endswith("/drone")
        assert app.cards["cot"]["pill"].text == "aus" and app.cards["rtsp_mp2t"]["pill"].text == "gestoppt"
        assert app.head_pill.text == "GESTOPPT" and app.run_btn["text"] == "Start"
        app.cards["cot"]["toggle"].invoke()
        assert BridgeConfig.load(path).outputs["cot"]["enabled"]
        root.update()
        assert app.dialog is not None and app.dialog.name == "cot", "switching on asks for the SitaWare IP"
        app.dialog.close()
        app.cards["rtsp_mp2t"]["toggle"].invoke()
        app.cards["rtsp_mp2t"]["toggle"].invoke()
        assert app.dialog is None, "RTSP needs no target"
        assert "# Cursor on Target" in path.read_text(encoding="utf-8"), "comments must survive"

        # navigation and help
        for view, _, _ in VIEWS:
            app.show(view)
            root.update()
            assert app.view == view
        app.open_help("out:cot")
        assert app.view == "help" and app.topic_tree.selection() == ("out:cot",)
        assert "Cursor on Target" in app.help_text.get("1.0", "3.0")

        # settings dialog: validation, mode-dependent fields, saving
        app.open_options("cot")
        dlg = app.dialog
        root.update()
        assert "port" not in dlg.visible_keys() and "target" in dlg.visible_keys()  # UDP: target, no port
        dlg.fields["target"]["set"]("kaputt")
        assert dlg.save() is False and "IP:Port" in dlg.fields["target"]["error"]["text"]
        dlg.fields["transport"]["set"]("tcp_listen")
        dlg.update_visibility()
        assert "port" in dlg.visible_keys() and "target" not in dlg.visible_keys()
        dlg.fields["transport"]["set"]("udp")
        dlg.fields["target"]["set"]("192.168.7.7:6969")
        dlg.fields["geoid_undulation_m"]["set"]("39,5")
        assert dlg.save() is True and app.dialog is None
        saved = BridgeConfig.load(path).outputs["cot"]
        assert saved["target"] == "192.168.7.7:6969" and saved["geoid_undulation_m"] == 39.5
        assert app.cards["cot"]["address"].get() == "udp://192.168.7.7:6969"

        # running state from status lines (pretend the child runs)
        app.ctl.handle_line('@@STATUS {"frames": 5, "modules": [{"name": "rtsp_mp2t", "state": "läuft", '
                            '"clients": 1, "detail": "", "addresses": ["rtsp://10.9.9.9/drone"]}]}')
        app.ctl.proc = type("P", (), {"poll": lambda self: None, "returncode": None})()
        app.refresh()
        assert app.head_pill.text.startswith("LÄUFT") and app.run_btn["text"] == "Stopp"
        assert app.cards["rtsp_mp2t"]["pill"].text == "läuft · 1 verbunden"
        assert app.cards["rtsp_mp2t"]["address"].get() == "rtsp://10.9.9.9/drone"
        assert not app.cards["cot"]["toggle"].enabled, "no switching while running"
        app.ctl.proc = None

        # self test results shown in the table and on the cards
        app.st.results = {"ok": False, "results": [
            {"name": "rtsp_mp2t", "ok": True, "error": "", "test_address": "rtsp://127.0.0.1:1/drone",
             "checks": [{"label": "Video", "ok": True, "detail": "50 Bilder dekodiert (1 KiB empfangen)"}]},
            {"name": "cot", "ok": False, "error": "", "test_address": "udp://127.0.0.1:2",
             "checks": [{"label": "Verbindung", "ok": False, "detail": "0 CoT-Meldungen"}]}]}
        app._fill_results()
        assert app.tree.get_children() == ("rtsp_mp2t", "cot")
        assert app.tree.item("rtsp_mp2t")["values"][2] == "✔ 50 Bilder"
        assert app.cards["cot"]["test"].get() == "Selbsttest: ✘ Fehler"
        app.tree.selection_set("cot")
        app._show_test_detail()
        assert "0 CoT-Meldungen" in app.test_detail.get()

        # day/night: the window is rebuilt, the view and settings stay
        app.show("source")
        app.toggle_theme()
        root.update()
        assert BridgeConfig.load(path).app.theme == "hell" and app.view == "source"
        assert app.p["bg"] != "#14181d" and list(app.cards) == list(MODULES)
        app.hide_intro()
        assert not BridgeConfig.load(path).app.show_intro
    finally:
        root.destroy()
