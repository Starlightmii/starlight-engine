"""Real Moon — low-precision lunar ephemeris (truncated Meeus series).

Pure math, no network. Gives the Moon's distance (km), apparent angular
diameter, and altitude/azimuth for Jaipur at any moment. Accuracy ~0.3°
in position, ~1% in distance — plenty for a sky that feels true.

The distance drives her apparent size: perigee (supermoon) she's ~14%
bigger than apogee (micromoon).
"""
import datetime
import math

LAT = math.radians(26.9124)      # Jaipur
LON_DEG = 75.7873

# Truncated Meeus (Astronomical Algorithms, ch. 47) — dominant terms only.
# T = Julian centuries from J2000.0
def _jd(dt_utc):
    y = dt_utc.year
    m = dt_utc.month
    d = (dt_utc.day + dt_utc.hour / 24.0 + dt_utc.minute / 1440.0
         + dt_utc.second / 86400.0)
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5


def moon_state(now=None):
    """Return dict: dist_km, angular_diam_deg, alt_deg, az_deg, illum_frac.

    illum_frac matches moon.lunar_phase (synodic) so size and phase agree.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    jd = _jd(now)
    T = (jd - 2451545.0) / 36525.0

    # Moon's mean longitude, mean anomaly, mean elongation, argument of lat
    Lp = (218.3164477 + 481267.88123421 * T) % 360.0
    M  = (357.5291092 + 35999.0502909 * T) % 360.0      # Sun's mean anomaly
    Mp = (134.9633964 + 477198.8675055 * T) % 360.0      # Moon's mean anomaly
    D  = (297.8501921 + 445267.1114034 * T) % 360.0      # mean elongation
    F  = (93.2720950 + 483202.0175233 * T) % 360.0       # argument of latitude

    r = math.radians
    # Distance series (km) — dominant terms
    dist = (385000.56
            - 20905.355 * math.cos(r(Mp))
            - 3699.111 * math.cos(r(2 * D - Mp))
            - 2955.968 * math.cos(r(2 * D))
            - 570.657 * math.cos(r(2 * Mp))
            + 246.158 * math.cos(r(2 * D - 2 * Mp))
            - 204.586 * math.cos(r(2 * D - M - Mp))
            - 170.733 * math.cos(r(2 * D - M))
            - 152.138 * math.cos(r(2 * D - 2 * Mp - M)))

    # Ecliptic longitude/latitude (deg) — dominant terms
    lon = (Lp
           + 6.288774 * math.sin(r(Mp))
           + 1.274027 * math.sin(r(2 * D - Mp))
           + 0.658314 * math.sin(r(2 * D))
           + 0.213618 * math.sin(r(2 * Mp))
           - 0.185116 * math.sin(r(M))
           - 0.114332 * math.sin(r(2 * F)))
    lat = (5.128122 * math.sin(r(F))
           + 0.280602 * math.sin(r(Mp + F))
           + 0.277693 * math.sin(r(Mp - F)))

    # Apparent angular diameter (deg): mean 0.518 at 385000 km
    ang_diam = math.degrees(2 * math.atan(1737.4 / dist))

    # Equatorial coords (obliquity of ecliptic)
    eps = 23.4392911 - 0.0130042 * T
    lon_r, lat_r, eps_r = r(lon), r(lat), r(eps)
    ra = math.atan2(math.sin(lon_r) * math.cos(eps_r)
                    - math.tan(lat_r) * math.sin(eps_r), math.cos(lon_r))
    dec = math.asin(math.sin(lat_r) * math.cos(eps_r)
                    + math.cos(lat_r) * math.sin(eps_r) * math.sin(eps_r))

    # Local sidereal time -> hour angle -> alt/az
    gmst = (280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360.0
    lst = math.radians((gmst + LON_DEG) % 360.0)
    H = lst - ra
    alt = math.asin(math.sin(LAT) * math.sin(dec)
                    + math.cos(LAT) * math.cos(dec) * math.cos(H))
    az = math.atan2(-math.sin(H),
                    math.tan(dec) * math.cos(LAT)
                    - math.sin(LAT) * math.cos(H))

    # Illumination from mean elongation (matches lunar_phase's synodic frac)
    illum = (1.0 - math.cos(r(D))) / 2.0

    return {
        "dist_km": dist,
        "angular_diam_deg": ang_diam,
        "alt_deg": math.degrees(alt),
        "az_deg": math.degrees(az) % 360.0,
        "illum_frac": illum,
    }


def sun_state(now=None):
    """The Sun's true altitude/azimuth for Jaipur. Same series as above.

    Returns dict: alt_deg, az_deg (az from North toward East).
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    jd = _jd(now)
    T = (jd - 2451545.0) / 36525.0
    M = (357.5291092 + 35999.0502909 * T) % 360.0
    Mr = math.radians(M)
    C = ((1.9146 - 0.004817 * T - 0.000014 * T * T) * math.sin(Mr)
         + (0.019993 - 0.000101 * T) * math.sin(2 * Mr)
         + 0.00029 * math.sin(3 * Mr))
    lam = math.radians((M + C + 282.937346) % 360.0)   # true longitude
    obliq = math.radians(23.4392911 - 0.0130042 * T)
    ra = math.atan2(math.cos(obliq) * math.sin(lam), math.cos(lam))
    dec = math.asin(math.sin(obliq) * math.sin(lam))
    gmst_deg = (280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360.0
    lst = math.radians(gmst_deg) + math.radians(LON_DEG)
    H = lst - ra
    e = -math.cos(dec) * math.sin(H)
    n = (math.sin(dec) * math.cos(LAT)
         - math.cos(dec) * math.sin(LAT) * math.cos(H))
    u = (math.sin(dec) * math.sin(LAT)
         + math.cos(dec) * math.cos(LAT) * math.cos(H))
    alt = math.degrees(math.asin(max(-1.0, min(1.0, u))))
    az = math.degrees(math.atan2(e, n)) % 360.0
    return {"alt_deg": alt, "az_deg": az}


def sky_darkness(sun_alt_deg=None, now=None):
    """How dark the sky is: 0.0 = full day, 1.0 = astronomical night.

    Smoothstep ramp between sun +10° (sky fully bright) and -18°
    (end of astronomical twilight). Drives which stars survive: the
    real sky thins brightest-first as dusk deepens.
    """
    if sun_alt_deg is None:
        sun_alt_deg = sun_state(now)["alt_deg"]
    if sun_alt_deg >= 10.0:
        return 0.0
    if sun_alt_deg <= -18.0:
        return 1.0
    f = (10.0 - sun_alt_deg) / 28.0
    return f * f * (3.0 - 2.0 * f)


def size_scale(now=None):
    """Apparent-size multiplier vs the mean moon (1.0 at 385000 km).

    Perigee ~1.14, apogee ~0.86. Clamped so the UI stays sane.
    """
    s = moon_state(now)
    return max(0.80, min(1.20, 385000.0 / s["dist_km"]))
