import sys

sys.dont_write_bytecode = True

SOURCE_TEXT = "IPC-2221 (conservative stand-in for IPC-2152 charts)"


def min_width_mm(current_a, copper_um, rise_c=10.0, internal=False):
    """Minimum trace width in mm for current_a using IPC-2221.

    A[mil^2] = (I / (k * dT^0.44)) ^ (1 / 0.725); k = 0.048 outer, 0.024 inner.
    """
    k = 0.024 if internal else 0.048
    area_mil2 = (current_a / (k * rise_c ** 0.44)) ** (1.0 / 0.725)
    thickness_mil = copper_um / 25.4
    return area_mil2 / thickness_mil * 0.0254
