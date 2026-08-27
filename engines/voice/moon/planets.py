"""Real planets — the wanderers at their true positions over Jaipur.

Keplerian orbital elements (J2000 + linear rates, NASA/JPL approximate
table) -> heliocentric ecliptic -> geocentric -> equatorial -> alt/az.
Accuracy ~1° over a few decades — plenty to place them in the right sky.

Planets sit near the ecliptic, don't twinkle much, and outshine most
stars, so they render as steady bright points.
"""
import datetime
import math

LAT = math.radians(26.9124)      # Jaipur
LON_DEG = 75.7873
OBLIQ = math.radians(23.4392911)

# (name, a[AU], e, i[deg], L[deg], w_bar[deg], Omega[deg], magnitude)
# J2000 elements; rates per Julian century applied at eval time.
_PLANETS = (
    # name      a          e         i        L         w_bar     Omega    mag
    ("Mercury", 0.38709927, 0.20563593, 7.00497902, 252.25032350, 77.45779628, 48.33076593, -0.4),
    ("Venus",   0.72333566, 0.00677672, 3.39467605, 181.97909950, 131.60246718, 76.67984255, -4.2),
    ("Mars",    1.52371034, 0.09339410, 1.84969142, -4.55343205, -23.94362959, 49.55953891, 0.9),
    ("Jupiter", 5.20288700, 0.04838624, 1.30439695, 34.39644051, 14.72847983, 100.47390909, -2.3),
    ("Saturn",  9.53667594, 0.05386179, 2.48599187, 49.95424423, 92.59887831, 113.66242448, 0.6),
)

# Earth's elements for the heliocentric->geocentric step
_EARTH = (1.00000261, 0.01671123, -0.00001531, 100.46457166, 102.93768193, 0.0)

# Mean motions (deg/day) — from the orbital periods
_N = {
    "Mercury": 4.09233445, "Venus": 1.60213034, "Mars": 0.52402068,
    "Jupiter": 0.08308529, "Saturn": 0.03344414, "Earth": 0.98560912,
}


def _jd(dt_utc):
    y, m = dt_utc.year, dt_utc.month
    d = (dt_utc.day + dt_utc.hour / 24.0 + dt_utc.minute / 1440.0
         + dt_utc.second / 86400.0)
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5


def _heliocentric(a, e, i_deg, L_deg, w_bar_deg, Om_deg, name, jd):
    """Return heliocentric ecliptic (x, y, z) in AU for a body at jd."""
    d = jd - 2451545.0
    n = _N[name]
    L = math.radians((L_deg + n * d) % 360.0)          # mean longitude
    w_bar = math.radians(w_bar_deg)
    Om = math.radians(Om_deg)
    i = math.radians(i_deg)
    w = w_bar - Om                                     # argument of perihelion
    M = (L - w_bar) % (2 * math.pi)                    # mean anomaly
    # Kepler's equation (few Newton iterations)
    E = M
    for _ in range(6):
        E = E - (E - e * math.sin(E) - M) / (1 - e * math.cos(E))
    # true anomaly + radius
    nu = 2 * math.atan2(math.sqrt(1 + e) * math.sin(E / 2),
                        math.sqrt(1 - e) * math.cos(E / 2))
    r = a * (1 - e * math.cos(E))
    # heliocentric coords in orbital plane -> ecliptic
    x_op = r * math.cos(nu)
    y_op = r * math.sin(nu)
    cw, sw, cO, sO, ci, si = (math.cos(w), math.sin(w), math.cos(Om),
                              math.sin(Om), math.cos(i), math.sin(i))
    x = (cw * cO - sw * sO * ci) * x_op + (-sw * cO - cw * sO * ci) * y_op
    y = (cw * sO + sw * cO * ci) * x_op + (-sw * sO + cw * cO * ci) * y_op
    z = (sw * si) * x_op + (cw * si) * y_op
    return x, y, z


def _equatorial(xe, ye, ze):
    """Ecliptic rect -> equatorial rect (apply obliquity)."""
    x = xe
    y = ye * math.cos(OBLIQ) - ze * math.sin(OBLIQ)
    z = ye * math.sin(OBLIQ) + ze * math.cos(OBLIQ)
    return x, y, z


def _altaz(ra, dec, jd):
    gmst = (280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360.0
    lst = math.radians((gmst + LON_DEG) % 360.0)
    H = lst - ra
    alt = math.asin(math.sin(LAT) * math.sin(dec)
                    + math.cos(LAT) * math.cos(dec) * math.cos(H))
    az = math.atan2(-math.sin(H),
                    math.tan(dec) * math.cos(LAT)
                    - math.sin(LAT) * math.cos(H))
    return math.degrees(alt), math.degrees(az) % 360.0


def visible_planets(now=None, min_alt_deg=3.0):
    """Return [(name, az, alt, mag)] for planets above the horizon.

    Sorted brightest first (lowest magnitude).
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    jd = _jd(now)
    ex, ey, ez = _heliocentric(*_EARTH, "Earth", jd)
    out = []
    for name, a, e, i, L, w_bar, Om, mag in _PLANETS:
        px, py, pz = _heliocentric(a, e, i, L, w_bar, Om, name, jd)
        # geocentric ecliptic
        gx, gy, gz = px - ex, py - ey, pz - ez
        # equatorial
        qx, qy, qz = _equatorial(gx, gy, gz)
        ra = math.atan2(qy, qx)
        dec = math.asin(qz / math.sqrt(qx * qx + qy * qy + qz * qz))
        alt, az = _altaz(ra, dec, jd)
        if alt >= min_alt_deg:
            out.append((name, az, alt, mag))
    out.sort(key=lambda p: p[3])
    return out
