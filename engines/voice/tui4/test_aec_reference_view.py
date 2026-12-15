from .pages.dash import _aec_label,_aec_barge

def test_filter_mode_is_not_mistaken_for_reference_availability():
    assert _aec_label({"enabled":True,"mode":"simple","reference_state":"waiting_reference"})=="no ref"
    assert _aec_label({"enabled":True,"mode":"simple","reference_state":"stale_reference"})=="no ref"
    assert _aec_label({"enabled":True,"mode":"pipewire-webrtc","reference_state":"native_route"})=="pipewire-webrtc"
    assert _aec_label({"enabled":False,"mode":"simple"})=="off"
    assert "no ref" in _aec_barge({"aec":{"mode":"simple","reference_state":"waiting_reference"}})


def test_unmatched_reference_is_not_reported_as_echo_suppression():
    assert _aec_label({"enabled":True,"mode":"simple","reference_state":"reference_unmatched"})=="no match"
