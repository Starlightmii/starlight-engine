from brain import repair_admission as A
import pytest

@pytest.mark.parametrize("sample,reason",[
    (None,"memory_sample_unavailable"),
    ({"available_mib":900,"full_psi_avg10":0.0},"low_available_ram"),
    ({"available_mib":4096,"full_psi_avg10":7.0},"memory_stall_pressure"),
    ({"available_mib":1536,"full_psi_avg10":4.9},None),
    ({"available_mib":4096,"full_psi_avg10":float("nan")},"memory_sample_unavailable"),
    ({"available_mib":True,"full_psi_avg10":0.0},"memory_sample_unavailable"),
])
def test_admission(sample,reason):
    assert A.admission(sample)==reason
