import re

_F = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(Hz|kHz|MHz|GHz)\s*$")


def parse_freq_hz(s):
    if isinstance(s, (int, float)):
        return float(s)
    m = _F.match(str(s))
    if not m:
        raise ValueError(f"bad frequency {s!r}; use a string like '200MHz'")
    return float(m.group(1)) * {"Hz": 1, "kHz": 1e3, "MHz": 1e6, "GHz": 1e9}[m.group(2)]


def fmt_mhz(hz):
    return f"{hz / 1e6:g}MHz"


def log4ceil(n):
    lv, c = 0, 1
    while c < n:
        c *= 4
        lv += 1
    return lv


def is_pow2(n):
    return n > 0 and (n & (n - 1)) == 0


def log2i(n):
    return n.bit_length() - 1
