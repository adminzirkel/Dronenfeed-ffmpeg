"""Phase 1.3: dronebridge selftest and the result sheet."""

import subprocess
import sys
import textwrap
from datetime import datetime

import pytest

from dronesim.config import BridgeConfig
from dronesim.modules import MODULES
from dronesim.selftest import (Check, ModuleResult, SelftestReport, _is_loopback_target, render_report,
                               run_selftest, self_command)

SMALL = ["--width", "320", "--height", "180", "--texture-size", "512", "--threads", "2"]


def _report(results, error=""):
    return SelftestReport(results, datetime(2026, 12, 1, 14, 30), "/x/config.toml", "orbit", "320x180 @ 25 fps", 5.0,
                          {"ffmpeg": None, "ffprobe": None}, error=error)


def test_result_sheet_has_manual_sitaware_columns():
    ok = ModuleResult("rtsp_mp2t", "RTSP", "Video + KLV", address="rtsp://10.0.0.5/drone",
                      checks=[Check("Video", True, "100 Bilder"), Check("KLV", True, "100 Pakete")])
    bad = ModuleResult("cot", "CoT", "Position (CoT)", address="udp://127.0.0.1:6969",
                       checks=[Check("Verbindung", False, "0 Meldungen"), Check("Video", None, "entfällt")])
    text = render_report(_report([ok, bad]))
    assert "**Ergebnis: 1 von 2 Ausgaben technisch in Ordnung.**" in text
    assert "| `rtsp_mp2t` | Video + KLV | **OK** |" in text and "| `cot` | Position (CoT) | **FEHLER** |" in text
    assert "✘ 0 Meldungen" in text and "– entfällt" in text
    header = "| Ausgabe | Inhalt | Adresse für SitaWare HQ | In SitaWare HQ getestet: Bild? | Position auf Karte? | Bemerkung |"
    assert header in text
    assert "| `rtsp_mp2t` | Video + KLV | `rtsp://10.0.0.5/drone` |  |  |  |" in text, "empty columns to fill in"
    assert "IP des SitaWare-Rechners" in text.split("`udp://127.0.0.1:6969`")[1].splitlines()[0]
    assert "Getestet von:" in text


def test_result_ok_rules():
    assert not ModuleResult("a", "", "").ok, "no checks -> not ok"
    assert not ModuleResult("a", "", "", checks=[Check("Video", None, "")]).ok, "only n/a -> not ok"
    assert ModuleResult("a", "", "", checks=[Check("Video", True, ""), Check("KLV", None, "")]).ok
    assert not ModuleResult("a", "", "", checks=[Check("Video", True, "")], error="x").ok


def test_loopback_target_detection():
    assert _is_loopback_target("udp://127.0.0.1:5000")
    assert _is_loopback_target("tcp://127.0.0.1:6969 (sendet dorthin)")
    assert not _is_loopback_target("udp://239.1.1.1:5000")
    assert not _is_loopback_target("tcp://10.0.0.5:8087") and not _is_loopback_target("rtsp://127.0.0.1/drone")


def test_self_command():
    cmd = self_command()
    assert cmd[-2:] == ["-m", "dronesim"] and "pythonw" not in cmd[0].lower()


FAKE_SILENT = textwrap.dedent("""
    import sys, time, threading
    threading.Thread(target=lambda: (sys.stdin.read(), sys.exit(0)), daemon=True).start()
    print("[dronesim] Quelle: Attrappe", file=sys.stderr, flush=True)
    for _ in range(100):
        print('@@STATUS {"frames": 50, "modules": []}', file=sys.stderr, flush=True)
        time.sleep(0.2)
""")


def test_selftest_reports_missing_data():
    """A program that claims to run but sends nothing: every check must fail (no false positives)."""
    cfg = BridgeConfig.default()
    rep = run_selftest(cfg, ["json_udp", "klv_udp", "cot"], seconds=1.5,
                       command=[sys.executable, "-c", FAKE_SILENT])
    assert not rep.error
    assert [r.name for r in rep.results] == ["json_udp", "klv_udp", "cot"]
    assert not rep.ok and not any(r.ok for r in rep.results)
    text = render_report(rep)
    assert "0 von 3" in text and "✘" in text


def test_selftest_program_exits_early():
    cfg = BridgeConfig.default()
    code = "import sys; print('[dronesim] Fehler: kaputt', file=sys.stderr); sys.exit(1)"
    rep = run_selftest(cfg, ["json_udp"], seconds=1, command=[sys.executable, "-c", code], ready_timeout=20)
    assert rep.error.startswith("Programm beendet") and not rep.ok
    assert any("Fehler: kaputt" in line for line in rep.log_tail)
    assert "Selbsttest abgebrochen" in render_report(rep)


def test_selftest_cli_errors(tmp_path, capsys):
    from dronesim.cli import main

    assert main(["selftest", "--only", "telepathy"]) == 2
    assert "Unbekannte Ausgabe" in capsys.readouterr().err
    cfg = tmp_path / "c.toml"
    cfg.write_text("[outputs.rtsp_mp2t]\nenabled = false\n")
    assert main(["selftest", "-c", str(cfg)]) == 1
    assert "Keine Ausgabe aktiviert" in capsys.readouterr().err


@pytest.mark.ffmpeg
def test_selftest_all_modules_green(tmp_path):
    """Acceptance criterion of phase 1: the self test runs green under Linux and writes the result sheet."""
    out = tmp_path / "selftest-ergebnis.md"
    proc = subprocess.run([sys.executable, "-m", "dronesim", "selftest", "--all", "-s", "orbit", "--seconds", "3",
                           "-o", str(out), *SMALL], capture_output=True, text=True, timeout=240)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = out.read_text(encoding="utf-8")
    assert f"**Ergebnis: {len(MODULES)} von {len(MODULES)} Ausgaben technisch in Ordnung.**" in text
    for name in MODULES:
        assert f"| `{name}` |" in text
    assert "synchron (ST 1402)" in text and "KLV-PTS = Video-PTS" in text
    assert "FEHLER" not in text
    assert f"Ergebnisblatt: {out}" in proc.stdout


def test_pts_check_ignores_capture_edges_but_catches_mismatch(tmp_path):
    from dronesim.mpegts import _pes, build_klv_pes, encode_timestamp, packetize, psi_section
    from dronesim.mpegts import metadata_descriptor, metadata_std_descriptor
    from dronesim.selftest import analyze_ts

    def ts(klv_pts, video_pts):
        pat = psi_section(0x00, 1, (1).to_bytes(2, "big") + (0xF000 | 0x1000).to_bytes(2, "big"))
        desc = metadata_descriptor() + metadata_std_descriptor()
        es = bytes([0x1B, 0xE1, 0x00, 0xF0, 0x00, 0x15, 0xE1, 0x01, 0xF0 | (len(desc) >> 8), len(desc) & 0xFF]) + desc
        pmt = psi_section(0x02, 1, bytes([0xE1, 0x00, 0xF0, 0x00]) + es)
        out, _ = packetize(0, b"\x00" + pat, 0)
        out += packetize(0x1000, b"\x00" + pmt, 0)[0]
        cv = ck = 0
        from dronesim.klv import encode_uas_local_set

        klv = encode_uas_local_set({"precision_time_stamp": 1, "sensor_latitude": 52.5, "sensor_longitude": 12.0})
        for k in klv_pts:
            more, ck = packetize(0x101, build_klv_pes(klv, k), ck)
            out += more
        for v in video_pts:
            more, cv = packetize(0x100, _pes(0xE0, encode_timestamp(v), 0x80, b"\x00\x00\x01\x09\xf0"), cv)
            out += more
        return out

    frames = [90_000 + 3600 * i for i in range(10)]
    edge = analyze_ts(ts(frames + [frames[-1] + 3600], frames), None, tmp_path, "a")
    check = next(c for c in edge if c.label == "PTS gleich")
    assert check.ok and "1 am Rand" in check.detail
    wrong = analyze_ts(ts(frames[:5] + [frames[5] + 1] + frames[6:], frames), None, tmp_path, "b")
    check = next(c for c in wrong if c.label == "PTS gleich")
    assert check.ok is False and check.detail.startswith("9 von 10")


def test_selftest_json_output(tmp_path):
    import json

    cfg = tmp_path / "c.toml"
    cfg.write_text(textwrap.dedent("""
        [source]
        scenario = "orbit"
        [outputs.rtsp_mp2t]
        enabled = false
        [outputs.json_udp]
        enabled = true
    """))
    out = tmp_path / "r.json"
    proc = subprocess.run([sys.executable, "-m", "dronesim", "selftest", "-c", str(cfg), "--seconds", "1.5",
                           "-o", str(tmp_path / "r.md"), "--json", str(out)], capture_output=True, text=True,
                          timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["ok"] and data["result_file"].endswith("r.md")
    (r,) = data["results"]
    assert r["name"] == "json_udp" and r["ok"] and any(c["label"] == "Position" and c["ok"] for c in r["checks"])
