"""Real stars — the actual night sky over Jaipur at this moment.

Computes altitude/azimuth for the brightest naked-eye stars from their
J2000 RA/Dec, using local sidereal time. No network, no dependencies —
just spherical astronomy. The moon's backdrop is the true sky.

Coordinates: azimuth from North, positive toward East (E=90, S=180, W=270).
"""
import datetime
import math

# Jaipur, Rajasthan
LAT = math.radians(26.9124)
LON_DEG = 75.7873

# Brightest stars: (name, RA hours J2000, Dec deg J2000, visual mag)
CATALOG = (
    ("Sirius",     6.752, -16.72, -1.46),
    ("Canopus",    6.399, -52.70, -0.74),
    ("Arcturus",  14.261,  19.18, -0.05),
    ("Vega",      18.616,  38.78,  0.03),
    ("Capella",    5.278,  45.99,  0.08),
    ("Rigel",      5.242,  -8.20,  0.13),
    ("Procyon",    7.655,   5.22,  0.34),
    ("Betelgeuse", 5.919,   7.41,  0.42),
    ("Achernar",   1.629, -57.24,  0.46),
    ("Altair",    19.846,   8.87,  0.77),
    ("Aldebaran",  4.599,  16.51,  0.85),
    ("Antares",   16.490, -26.43,  0.96),
    ("Spica",     13.420, -11.16,  0.97),
    ("Pollux",     7.755,  28.03,  1.14),
    ("Fomalhaut", 22.961, -29.62,  1.16),
    ("Deneb",     20.690,  45.28,  1.25),
    ("Regulus",   10.139,  11.97,  1.35),
    ("Castor",     7.577,  31.89,  1.58),
    ("Bellatrix",  5.418,   6.35,  1.64),
    ("Alnilam",    5.604,  -1.20,  1.69),
    ("Dubhe",     11.062,  61.75,  1.79),
    ("Alioth",    12.900,  55.96,  1.77),
    ("Alnitak",    5.679,  -1.94,  1.77),
    ("Polaris",    2.530,  89.26,  1.98),
    ("Mizar",     13.399,  54.93,  2.04),
    ("Mintaka",    5.533,  -0.30,  2.23),
)

# Asterisms: pairs of star names to connect with faint lines.
# Only draws when BOTH stars are above the horizon.
ASTERISMS = (
    # The Summer Triangle — dominant in the northern summer sky
    ("Vega", "Deneb"),
    ("Deneb", "Altair"),
    ("Altair", "Vega"),
    # Orion's Belt
    ("Alnitak", "Alnilam"),
    ("Alnilam", "Mintaka"),
    # The Great Square of Pegasus (partial — Fomalhaut anchors the south)
    # Orion's shoulders to belt
    ("Betelgeuse", "Bellatrix"),
)


def _gmst_hours(dt_utc):
    """Greenwich mean sidereal time in hours for a UTC datetime."""
    # Julian date
    y, m = dt_utc.year, dt_utc.month
    d = (dt_utc.day + dt_utc.hour / 24.0 + dt_utc.minute / 1440.0
         + dt_utc.second / 86400.0)
    if m <= 2:
        y -= 1
        m += 12
    A = int(y / 100)
    B = 2 - A + int(A / 4)
    jd = int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + B - 1524.5
    T = (jd - 2451545.0) / 36525.0
    gmst = 280.46061837 + 360.98564736629 * (jd - 2451545.0) \
        + 0.000387933 * T * T - T * T * T / 38710000.0
    return (gmst % 360.0) / 15.0


def visible_stars(now=None, min_alt_deg=2.0):
    """Return [(name, az_deg, alt_deg, mag)] for stars above the horizon.

    az from North toward East; alt above horizon. Sorted brightest first.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    lst_hours = (_gmst_hours(now) + LON_DEG / 15.0) % 24.0
    out = []
    for name, ra_h, dec_deg, mag in CATALOG:
        dec = math.radians(dec_deg)
        H = math.radians((lst_hours - ra_h) * 15.0)      # hour angle
        # horizon-frame unit vector (east, north, up)
        e = -math.cos(dec) * math.sin(H)
        n = math.sin(dec) * math.cos(LAT) - math.cos(dec) * math.sin(LAT) * math.cos(H)
        u = math.sin(dec) * math.sin(LAT) + math.cos(dec) * math.cos(LAT) * math.cos(H)
        alt = math.degrees(math.asin(max(-1.0, min(1.0, u))))
        if alt < min_alt_deg:
            continue
        az = math.degrees(math.atan2(e, n)) % 360.0
        out.append((name, az, alt, mag))
    out.sort(key=lambda s: s[3])
    return out


def asterism_segments(now=None, min_alt_deg=2.0):
    """Return [(az1, alt1, az2, alt2)] for asterism lines with BOTH stars up.

    Uses the same horizon math as visible_stars so the lines land exactly
    on the plotted star positions.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    lst_hours = (_gmst_hours(now) + LON_DEG / 15.0) % 24.0
    pos = {}
    for name, ra_h, dec_deg, mag in CATALOG:
        dec = math.radians(dec_deg)
        H = math.radians((lst_hours - ra_h) * 15.0)
        e = -math.cos(dec) * math.sin(H)
        n = math.sin(dec) * math.cos(LAT) - math.cos(dec) * math.sin(LAT) * math.cos(H)
        u = math.sin(dec) * math.sin(LAT) + math.cos(dec) * math.cos(LAT) * math.cos(H)
        alt = math.degrees(math.asin(max(-1.0, min(1.0, u))))
        az = math.degrees(math.atan2(e, n)) % 360.0
        pos[name] = (az, alt)
    segs = []
    for a, b in ASTERISMS:
        if a not in pos or b not in pos:
            continue
        az1, alt1 = pos[a]
        az2, alt2 = pos[b]
        if alt1 < min_alt_deg or alt2 < min_alt_deg:
            continue
        # skip lines that would wrap across the az=0/360 seam
        if abs(az1 - az2) > 180.0:
            continue
        segs.append((az1, alt1, az2, alt2))
    return segs
