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
