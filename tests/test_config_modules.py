"""Phase 1.1: configuration file, output module interface, module hub, run command."""

import json
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from dronesim.config import BridgeConfig, ConfigError, default_config_path, project_root
from dronesim.klv import decode_uas_local_set
from dronesim.modules import MODULES, ModuleHub, build_modules
from dronesim.modules.base import STATE_ERROR, STATE_RUNNING, ModuleContext, OutputModule, ProcessFeeder
from dronesim.mpegts import TsDemuxer

from cfgutil import isolated

SMALL = ["--width", "320", "--height", "180", "--texture-size", "512", "--threads", "2"]


def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# -- configuration ---------------------------------------------------------------------


def test_shipped_config_matches_defaults():
    shipped = BridgeConfig.load(project_root() / "config.toml")
    default = BridgeConfig.default()
    assert shipped.source == default.source and shipped.video == default.video
    for name in shipped.outputs:
        assert shipped.outputs[name] == default.outputs[name], name
    assert set(shipped.outputs) == set(MODULES)
    assert shipped.enabled_outputs() == ["rtsp_mp2t", "rtsp_h264", "rtmp_video"]


def test_config_errors():
    with pytest.raises(ConfigError, match="Abschnitt"):
        BridgeConfig.from_dict({"nonsense": {}})
    with pytest.raises(ConfigError, match="unbekannte Ausgabe"):
        BridgeConfig.from_dict({"outputs": {"telepathy": {"enabled": True}}})
    with pytest.raises(ConfigError, match="unbekannte Einträge"):
        BridgeConfig.from_dict({"outputs": {"rtsp_mp2t": {"prot": 1}}})
    with pytest.raises(ConfigError, match="enabled"):
        BridgeConfig.from_dict({"outputs": {"rtsp_mp2t": {"enabled": "ja"}}})
    with pytest.raises(ConfigError, match="nicht gefunden"):
        BridgeConfig.load("/does/not/exist.toml")


def test_save_and_reload(tmp_path):
    cfg = BridgeConfig.default()
    cfg.source.scenario = "orbit"
    cfg.video.width = 960
    cfg.network.bind = "127.0.0.1"
    cfg.outputs["udp_ts_klv"].update(enabled=True, target="239.1.1.1:5000")
    path = cfg.save(tmp_path / "c.toml")
    again = BridgeConfig.load(path)
    assert again.source.scenario == "orbit" and again.video.width == 960 and again.network.bind == "127.0.0.1"
    assert again.outputs == cfg.outputs
    assert again.enabled_outputs() == ["rtsp_mp2t", "rtsp_h264", "rtmp_video", "udp_ts_klv"]


def test_default_config_path_env(monkeypatch, tmp_path):
    monkeypatch.setenv("DRONEBRIDGE_CONFIG", str(tmp_path / "x.toml"))
    assert default_config_path() == tmp_path / "x.toml"
    assert BridgeConfig.load().path == tmp_path / "x.toml"  # missing default file -> defaults


# -- hub and modules ----------------------------------------------------------------------


class _Fake(OutputModule):
    name = "fake"
    title = "Fake"
    carries = "Video"
    wants_ts = True
    wants_samples = True

    def __init__(self, options, ctx, explode=False):
        super().__init__(options, ctx)
        self.explode = explode
        self.ts = 0
        self.samples = 0

    def write_ts(self, data):
        if self.explode:
            raise OSError("kaputt")
        self.ts += len(data)

    def send_sample(self, state, klv):
        self.samples += 1


def test_hub_isolates_failing_module():
    ctx = ModuleContext(log=lambda m: None)
    good, bad = _Fake({}, ctx), _Fake({}, ctx, explode=True)
    hub = ModuleHub([bad, good], log=lambda m: None)
    hub.start_all()
    for _ in range(3):
        hub.write(b"\x47" * 188)
        hub.send(None, b"")
    assert good.ts == 3 * 188 and good.samples == 3 and good.state == STATE_RUNNING
    assert bad.state == STATE_ERROR and "kaputt" in bad.detail
    assert [s.state for s in hub.statuses()] == [STATE_ERROR, STATE_RUNNING]


def test_module_addresses():
    cfg = BridgeConfig.default()
    cfg.network.bind = "10.1.2.3"
    cfg.outputs["rtsp_mp2t"]["port"] = 8554
    mods = {m.name: m for m in build_modules(cfg, ModuleContext(bind="10.1.2.3"), list(MODULES))}
    assert mods["rtsp_mp2t"].addresses() == ["rtsp://10.1.2.3:8554/drone"]
    assert mods["udp_ts_klv"].addresses() == ["udp://127.0.0.1:12345"]
    assert mods["rtsp_h264"].addresses() == ["rtsp://10.1.2.3/drone-h264"]
    assert mods["srt"].addresses() == ["srt://10.1.2.3:9000"]
    assert "listener" in mods["srt"].url()


# -- ProcessFeeder -------------------------------------------------------------------------


def _wait(cond, timeout=10.0):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        time.sleep(0.05)
    return cond()


def test_process_feeder_delivers_data(tmp_path):
    out = tmp_path / "out.bin"
    code = f"import sys; open({str(out)!r}, 'ab').write(sys.stdin.buffer.read())"
    f = ProcessFeeder([sys.executable, "-c", code], name="t", log=lambda m: None, respawn=False)
    f.start()
    assert _wait(lambda: f.alive)
    for i in range(50):
        f.feed(bytes([i]) * 1000)
    assert _wait(lambda: f.written_bytes == 50_000)
    f._proc.stdin.close()  # let the child finish writing its file
    f._proc.wait(timeout=10)
    f.stop()
    assert out.read_bytes() == b"".join(bytes([i]) * 1000 for i in range(50))


def test_process_feeder_never_blocks_and_drops_oldest():
    # child never reads stdin (like a listener waiting for its client)
    f = ProcessFeeder([sys.executable, "-c", "import time; time.sleep(30)"], name="t", log=lambda m: None,
                      max_bytes=200_000, respawn=False)
    f.start()
    assert _wait(lambda: f.alive)
    t = time.perf_counter()
    for _ in range(400):
        f.feed(b"x" * 10_000)  # 4 MB
    assert time.perf_counter() - t < 1.0, "feed() must not block"
    assert f._queued <= 200_000 and f.dropped_bytes > 3_000_000
    f.stop(timeout=5)
    assert not f.alive


def test_process_feeder_respawns(tmp_path):
    marker = tmp_path / "runs.txt"
    code = f"open({str(marker)!r}, 'a').write('x')"
    f = ProcessFeeder([sys.executable, "-c", code], name="t", log=lambda m: None, respawn_delay=0.1)
    f.start()
    assert _wait(lambda: marker.exists() and len(marker.read_text()) >= 3)
    f.stop()
    assert f.restarts >= 2


# -- run command end to end ---------------------------------------------------------------


@pytest.mark.ffmpeg
def test_run_with_several_modules(tmp_path):
    rtsp, udp, js, kl = free_port(), free_port(socket.SOCK_DGRAM), free_port(socket.SOCK_DGRAM), free_port(socket.SOCK_DGRAM)
    cfg = tmp_path / "c.toml"
    cfg.write_text(isolated(f"""
        [source]
        scenario = "orbit"
        [network]
        bind = "127.0.0.1"
        [outputs.rtsp_mp2t]
        enabled = true
        port = {rtsp}
        [outputs.udp_ts_klv]
        enabled = true
        target = "127.0.0.1:{udp}"
        [outputs.json_udp]
        enabled = true
        target = "127.0.0.1:{js}"
        [outputs.klv_udp]
        enabled = true
        target = "127.0.0.1:{kl}"
    """))  # isolated: only these four outputs
    socks = {}
    for name, port in (("udp", udp), ("json", js), ("klv", kl)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", port))
        s.settimeout(0.2)
        socks[name] = s
    proc = subprocess.Popen([sys.executable, "-m", "dronesim", "run", "-c", str(cfg), "--duration", "5",
                             "--status-lines", *SMALL], stderr=subprocess.PIPE, text=True)
    received = {k: [] for k in socks}

    def receive(name):
        end = time.time() + 12
        while time.time() < end:
            try:
                received[name].append(socks[name].recv(65536))
            except socket.timeout:
                if proc.poll() is not None:
                    return

    threads = [threading.Thread(target=receive, args=(n,)) for n in socks]
    for t in threads:
        t.start()
    assert _wait(lambda: _port_open(rtsp), 15)
    probe = subprocess.run(["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-show_entries",
                            "stream=codec_name", "-of", "csv=p=0", f"rtsp://127.0.0.1:{rtsp}/drone"],
                           capture_output=True, text=True, timeout=20)
    for t in threads:
        t.join()
    err = proc.communicate(timeout=30)[1]
    for s in socks.values():
        s.close()
    assert proc.returncode == 0, err
    assert "h264" in probe.stdout and "klv" in probe.stdout

    demux = TsDemuxer()
    pes = demux.feed(b"".join(received["udp"])) + demux.flush()
    klv = [p for p in pes if demux.streams[p.pid].is_klv]
    video_pts = {p.pts for p in pes if demux.streams[p.pid].is_video}
    assert len(klv) > 50 and all(p.pts in video_pts for p in klv)

    docs = [json.loads(d) for d in received["json"]]
    assert len(docs) > 50 and docs[0]["type"] == "dronesim.telemetry"
    assert len(received["klv"]) > 50
    decode_uas_local_set(received["klv"][0])

    statuses = [json.loads(line[len("@@STATUS "):]) for line in err.splitlines() if line.startswith("@@STATUS ")]
    assert statuses, err
    names = {m["name"]: m for m in statuses[-2]["modules"]}
    assert set(names) == {"rtsp_mp2t", "udp_ts_klv", "json_udp", "klv_udp"}
    assert names["udp_ts_klv"]["state"] == "läuft"
    assert names["rtsp_mp2t"]["addresses"] == [f"rtsp://127.0.0.1:{rtsp}/drone"]


def _port_open(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
        return True
    except OSError:
        return False


def test_outputs_command(capsys):
    from dronesim.cli import main

    assert main(["outputs", "-c", str(project_root() / "config.toml")]) == 0
    out = capsys.readouterr().out
    assert "[x] rtsp_mp2t" in out and "[ ] udp_ts_klv" in out


def test_run_without_enabled_outputs(tmp_path, capsys):
    from dronesim.cli import main

    cfg = tmp_path / "c.toml"
    cfg.write_text(isolated("[outputs.rtsp_mp2t]\nenabled = false\n"))
    assert main(["run", "-c", str(cfg), "-s", "orbit", "--frames", "1"]) == 1
    assert "Keine Ausgabe aktiviert" in capsys.readouterr().err


def test_run_rejects_unknown_source(tmp_path, capsys):
    from dronesim.cli import main

    cfg = tmp_path / "c.toml"
    cfg.write_text('[source]\ntype = "dji_cloud"\n')
    assert main(["run", "-c", str(cfg)]) == 2
    assert "Phase 3" in capsys.readouterr().err


def test_entry_point_names():
    text = (Path(project_root()) / "pyproject.toml").read_text()
    assert 'dronebridge = "dronesim.cli:main"' in text and 'dronebridge-gui = "dronesim.gui:main"' in text


# -- saving single values (used by the app) ----------------------------------------------


def test_update_toml_text_keeps_comments_and_layout():
    from dronesim.config import update_toml_text

    text = textwrap.dedent("""\
        # head comment
        [video]
        width = 1280   # Breite
        hud = true

        [outputs.cot]
        enabled = false           # an/aus
        callsign = "A # B"        # Name mit #
    """)
    new = update_toml_text(text, {"video": {"width": 960, "msaa": 0}, "outputs.cot": {"enabled": True},
                                  "outputs.srt": {"enabled": True}})
    assert new.startswith("# head comment\n[video]\nwidth = 960    # Breite\nhud = true\nmsaa = 0\n\n[outputs.cot]")
    assert "enabled = true            # an/aus" in new and 'callsign = "A # B"        # Name mit #' in new
    assert new.rstrip().endswith("[outputs.srt]\nenabled = true")


def test_update_file_validates_and_applies(tmp_path):
    import shutil

    path = tmp_path / "config.toml"
    shutil.copy(project_root() / "config.toml", path)
    cfg = BridgeConfig.load(path)
    cfg.update_file({"outputs.cot": {"enabled": True}, "source": {"scenario": "orbit"}})
    assert cfg.outputs["cot"]["enabled"] and cfg.source.scenario == "orbit"
    again = BridgeConfig.load(path)
    assert again.outputs == cfg.outputs and again.source.scenario == "orbit"
    assert path.read_text(encoding="utf-8").count("#") > 40, "comments kept"
    before = path.read_text(encoding="utf-8")
    with pytest.raises(ConfigError):
        cfg.update_file({"video": {"fps": 0}})
    assert path.read_text(encoding="utf-8") == before and cfg.video.fps == 25.0, "invalid values change nothing"
    fresh = BridgeConfig.default()
    fresh.path = tmp_path / "neu.toml"
    fresh.update_file({"outputs.srt": {"enabled": True}})
    assert BridgeConfig.load(tmp_path / "neu.toml").enabled_outputs() == ["rtsp_mp2t", "rtsp_h264", "rtmp_video", "srt"]
