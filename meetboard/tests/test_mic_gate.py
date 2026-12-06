import music


def test_gate_defaults_on():
    d = music.mic_defaults()
    assert d['gate'] is True
    assert d['gate_threshold_db'] == -50.0
    assert d['gate_hold_ms'] == 500.0
    assert d['gate_depth_db'] == 60.0


def test_gate_settings_clamped():
    m = music.mic_merge({}, {'gate': False, 'gate_threshold_db': -200, 'gate_hold_ms': 99999, 'gate_depth_db': 5})
    assert m['gate'] is False
    assert m['gate_threshold_db'] == -80.0
    assert m['gate_hold_ms'] == 2000.0
    assert m['gate_depth_db'] == 10.0


def test_old_saved_settings_get_gate():
    m = music.mic_merge({'on': True, 'gain_db': 6}, {})
    assert m['gate'] is True and m['gain_db'] == 6.0
