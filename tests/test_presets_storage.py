import json

import pytest

from pynth.params import PARAMS, ParamStore
from pynth.presets import PresetStore, flatten, nest
from pynth.storage import load_json, save_json


def test_nest_flatten_roundtrip():
    ps = ParamStore()
    ps.set("filter.cutoff", 1234.0)
    ps.set("osc2.wave", "sine")
    flat = flatten(nest(ps.values, "X"))
    for p in PARAMS:
        assert flat[p.id] == ps.values[p.id], p.id


def test_flatten_old_formats():
    # Pynth 0.1: osc1.level -> mix.osc1, altes Delay (delay_mix + delay_feedback) -> ein Regler
    old = {"osc1": {"level": 0.4}, "fx": {"delay_mix": 0.3, "delay_feedback": 0.5}}
    flat = flatten(old)
    assert flat["mix.osc1"] == 0.4
    assert abs(flat["fx.delay"] - 0.5) < 1e-9           # 0.3 / DELAY_MIX_MAX 0.6
    assert "fx.delay_feedback" not in flat
    # Mistral-Format: "type" statt "wave", "envelope"/"effects", "volume"
    mistral = {"osc1": {"type": "saw"}, "envelope": {"attack": 0.2}, "effects": {"delay": 0.3},
               "master": {"volume": 0.5}}
    flat = flatten(mistral)
    assert flat["osc1.wave"] == "saw"
    assert flat["env.attack"] == 0.2
    assert flat["master.volume"] == 0.5
    assert abs(flat["fx.delay"] - 0.5) < 1e-9


def test_builtin_presets_load(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    store = PresetStore(tmp_path / "presets", builtin=root / "presets")
    names = store.list()
    assert names[0] == "Init" and len(names) == 14
    ps = ParamStore()
    for n in names:
        ps.load_flat(store.load(n), n)                   # alle Start-Presets laden ohne Fehler


def test_builtin_presets_nur_gueltige_werte():
    """Tippfehler in einem Start-Preset fielen sonst still auf den Default zurueck."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    params = {p.id: p for p in PARAMS}
    for f in sorted((root / "presets").glob("*.json")):
        flat = flatten(json.loads(f.read_text()))
        for pid, v in flat.items():
            assert pid in params, f"{f.name}: {pid}"
            assert params[pid].clamp(v) == v, f"{f.name}: {pid}={v}"


def test_user_preset_shadows_and_delete_hides(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    store = PresetStore(tmp_path / "presets", builtin=root / "presets")
    store.save("Lead", {"filter.cutoff": 321.0})
    assert store.load("Lead")["filter.cutoff"] == 321.0
    assert store.delete("Lead")                           # eigene Kopie weg -> Original wieder da
    assert store.load("Lead")["filter.cutoff"] != 321.0
    assert store.delete("Lead")                           # Start-Preset nur ausgeblendet
    assert "Lead" not in store.list()
    assert (root / "presets" / "lead.json").exists()
    store.save("Pad!", {})
    store.save("Pad?", {})
    assert {"Pad!", "Pad?"} <= set(store.list())          # gleicher Dateiname ueberschreibt nicht


def test_save_json_atomic_and_bak(tmp_path):
    f = tmp_path / "x.json"
    save_json(f, {"a": 1})
    save_json(f, {"a": 2})
    assert json.loads(f.read_text()) == {"a": 2}
    assert json.loads((tmp_path / "x.json.bak").read_text()) == {"a": 1}
    assert not (tmp_path / "x.json.tmp").exists()


def test_load_json_falls_back_to_bak(tmp_path):
    f = tmp_path / "x.json"
    save_json(f, {"a": 1})
    save_json(f, {"a": 2})
    f.write_text("{kaputt")                               # z.B. Stromausfall
    assert load_json(f) == {"a": 1}
    assert (tmp_path / "x.json.broken").exists()
    assert json.loads(f.read_text()) == {"a": 1}          # wiederhergestellt


def test_load_json_missing_returns_default(tmp_path):
    assert load_json(tmp_path / "nix.json", {"d": 1}) == {"d": 1}


def test_old_german_choice_values_migrate():
    """#75: gespeichert wird sprachneutral; alte state.json mit aus/an wird beim Laden umgestellt."""
    ps = ParamStore()
    ps.load_flat(flatten({"looper": {"click": "an", "quantize": "aus"}}))
    assert ps.values["looper.click"] == "on" and ps.values["looper.quantize"] == "off"
    assert ps.set("looper.click", "aus") and ps.values["looper.click"] == "off"


def test_choice_values_language_neutral():
    """Gespeicherte Auswahlwerte sind keine deutschen Woerter; Anzeige steht in Param.labels."""
    for p in PARAMS:
        if p.choices:
            assert not set(p.choices) & {"aus", "an"}, p.id
            assert not p.labels or len(p.labels) == len(p.choices), p.id
            assert p.default in p.choices, p.id


def _store(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    return PresetStore(tmp_path / "presets", builtin=root / "presets")


def test_save_vorhandener_name_fragt_nach(tmp_path):
    # #31: Speichern unter fremdem, vorhandenem Namen ueberschreibt nur mit overwrite
    store, ps = _store(tmp_path), ParamStore()
    ps.preset_name = "Init"
    assert store.save_current(ps, "Lead") == {"ok": False, "exists": "Lead"}
    assert ps.preset_name == "Init" and not list((tmp_path / "presets").glob("*.json"))
    assert store.save_current(ps, "Init")["ok"]                  # aktuelles Preset: ohne Rueckfrage
    assert store.save_current(ps, "Lead", overwrite=True)["ok"] and ps.preset_name == "Lead"


def test_rename(tmp_path):
    store, ps = _store(tmp_path), ParamStore()
    ps.set("filter.cutoff", 777.0)
    store.save_current(ps, "Mein")
    assert store.rename(ps, "Mein", "  Dein ") == {"ok": True, "name": "Dein"}
    assert "Mein" not in store.list() and ps.preset_name == "Dein"
    assert store.load("Dein")["filter.cutoff"] == 777.0
    assert [f.name for f in (tmp_path / "presets").glob("*.json")] == ["dein.json"]
    # Start-Preset: eigene Kopie unter neuem Namen, alter Name ausgeblendet
    store.rename(ps, "Lead", "Lead 2")
    assert "Lead" not in store.list() and "Lead 2" in store.list()
    # Ziel vorhanden: erst nach Rueckfrage
    assert store.rename(ps, "Dein", "Pluck") == {"ok": False, "exists": "Pluck"}
    assert store.rename(ps, "Dein", "Pluck", overwrite=True)["ok"]
    assert store.load("Pluck")["filter.cutoff"] == 777.0 and "Dein" not in store.list()
    with pytest.raises(KeyError):
        store.rename(ps, "Gibtsnicht", "X")
    with pytest.raises(ValueError):
        store.rename(ps, "Pluck", "   ")


def test_preset_laden_laesst_master_lautstaerke_stehen(tmp_path):
    """Master-Lautstaerke gehoert nicht zum Klang: Preset-Wechsel aendert sie nicht,
    auch wenn eine aeltere Preset-Datei sie noch enthaelt; Speichern schreibt sie nicht."""
    store = PresetStore(tmp_path / "presets")
    alt = {"name": "Alt", "osc1": {"wave": "sine"}, "master": {"volume": 0.2},
           "looper": {"bpm": 90}}
    (tmp_path / "presets" / "alt.json").write_text(json.dumps(alt))
    ps = ParamStore()
    ps.set("master.volume", 0.9)
    ps.load_flat(store.load("Alt"), "Alt")
    assert ps.values["master.volume"] == 0.9
    assert ps.values["looper.bpm"] == 120                # auch andere Spielhilfen bleiben
    assert ps.values["osc1.wave"] == "sine"
    f = store.save("Neu", ps.values)
    assert "master" not in json.loads(f.read_text())


def test_state_json_stellt_master_lautstaerke_wieder_her():
    """Nach dem Neustart (state.json) kommt die Lautstaerke dagegen zurueck."""
    ps = ParamStore()
    ps.load_flat(flatten({"master": {"volume": 0.3}}))
    assert ps.values["master.volume"] == 0.3
