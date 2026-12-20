"""Diagnose: Unterspannung/Drosselung aus get_throttled richtig lesen."""
from pynth.diag import power_flags


def test_power_flags_jetzt_und_seit_dem_booten():
    assert power_flags(0x0) == {"undervolt": False, "throttled": False,
                                "undervolt_ever": False, "throttled_ever": False}
    # typisch Powerbank: Unterspannung jetzt und seit dem Booten, dabei gedrosselt
    assert power_flags(0x50005) == {"undervolt": True, "throttled": True,
                                    "undervolt_ever": True, "throttled_ever": True}
    # war kurz zu schwach, jetzt wieder ok
    f = power_flags(0x50000)
    assert not f["undervolt"] and not f["throttled"] and f["undervolt_ever"] and f["throttled_ever"]
    # nur Temperatur-Soft-Limit
    assert power_flags(0x8)["throttled"] and not power_flags(0x8)["undervolt"]


def test_strom_ohne_vcgencmd_ueber_den_spannungsfuehler(tmp_path, monkeypatch):
    """Ohne Recht auf /dev/vcio: Unterspannung jetzt aus hwmon rpi_volt, und gemerkt seit dem Start."""
    from pynth import diag
    (tmp_path / "hwmon0").mkdir()
    (tmp_path / "hwmon0" / "name").write_text("cpu_thermal\n")
    d = tmp_path / "hwmon1"
    d.mkdir()
    (d / "name").write_text("rpi_volt\n")
    alarm = d / "in0_lcrit_alarm"
    alarm.write_text("0\n")
    monkeypatch.setattr(diag, "HWMON", tmp_path)
    monkeypatch.setattr(diag, "THROTTLED", tmp_path / "fehlt")
    monkeypatch.setattr(diag, "_vcgencmd_throttled", lambda: None)
    dg = diag.Diag(FakeEngine())
    assert power_flags(dg._power_state(0.0)) == {"undervolt": False, "throttled": False,
                                                  "undervolt_ever": False, "throttled_ever": False}
    alarm.write_text("1\n")
    f = power_flags(dg._power_state(20.0))
    assert f["undervolt"] and f["undervolt_ever"]
    alarm.write_text("0\n")
    f = power_flags(dg._power_state(40.0))
    assert not f["undervolt"] and f["undervolt_ever"]       # gemerkt


def test_strom_ohne_fuehler_bleibt_nicht_messbar(tmp_path, monkeypatch):
    from pynth import diag
    monkeypatch.setattr(diag, "HWMON", tmp_path)
    monkeypatch.setattr(diag, "THROTTLED", tmp_path / "fehlt")
    monkeypatch.setattr(diag, "_vcgencmd_throttled", lambda: None)
    assert diag.Diag(FakeEngine())._power_state(0.0) is None


class FakeEngine:
    stats = {"load": 0.0, "load_max": 0.0, "underruns": 0}
