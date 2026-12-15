from types import SimpleNamespace
from desktop import network_speed as speed


def test_detects_live_speed_requests_but_not_scripts_math_or_hypotheticals():
    assert speed.direct_request("Please calculate my internet speed now")
    assert speed.direct_request("calcute my current internet speed")
    assert speed.direct_request("What's my internet speed?")
    assert not speed.direct_request("Write a Python script to check my internet speed")
    assert not speed.direct_request("Calculate my internet speed if I downloaded 10 megabytes")
    assert not speed.direct_request("Check my internet speed, but don't run any test")
    assert not speed.direct_request("Check my internet speed and my upload, using a script")


def test_validates_exact_bytes_and_uses_body_time():
    obs=speed.parse_stats("200 8000000 0.100 0.900",8_000_000)
    assert obs["download_mbps"]==80
    assert obs["https_first_byte_ms"]==100
    assert speed.parse_stats("301 8000000 0.100 0.900",8_000_000) is None
    assert speed.parse_stats("200 7000000 0.100 0.900",8_000_000) is None
    assert speed.parse_stats("200 8000000 0.100 nan",8_000_000) is None


def test_measurement_is_one_fixed_bounded_endpoint_no_browser(monkeypatch):
    monkeypatch.setattr(speed.shutil,"which",lambda _:"/usr/bin/curl")
    calls=[]
    def request(args,**kwargs):
        calls.append(args)
        count=int(args[-1].rsplit("=",1)[1])
        return SimpleNamespace(returncode=0,stdout=f"200 {count} 0.1 0.9")
    monkeypatch.setattr(speed.subprocess,"run",request)
    result=speed.measure()
    assert result["download_mbps"]==80 and result["bytes_tested"]==10_000_000
    assert len(calls)==2
    assert all(a[0]=="/usr/bin/curl" and a[-1].startswith(speed.ENDPOINT+"?bytes=")
               and "--location" not in a and "/dev/null" in a for a in calls)
