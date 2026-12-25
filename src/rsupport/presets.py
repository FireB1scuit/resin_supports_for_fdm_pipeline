"""Parameter presets.

Every support dimension is derived from the nozzle diameter, so switching
nozzles rescales the whole support system coherently instead of leaving a
0.3 mm tip spec on a printer that cannot extrude below 0.4 mm.

The anchor values come from the Resin2FDM documentation, which is the closest
thing to a published spec for "resin-style supports that survive on FDM":

    shaft     1.2 - 2.0 mm   (try 1.5 if they snap)
    column    1.0 - 1.4 mm   on *average* over its height works for most people
    tip       0.3 - 0.6 mm   (as small as the printer can reliably print)
    links     diagonal, so isolated shafts hold each other up
    supports sliced at ~2x the model's layer height
"""

from __future__ import annotations

from .types import SupportParams

# Multipliers relating each feature to the nozzle diameter. Chosen so a 0.2 mm
# nozzle lands on the documented defaults (tip 0.3, shaft 1.2).
_TIP_RATIO = 1.5  # tip must be at least ~1.5 extrusion widths to be printable
_SHAFT_RATIO = 6.0
_LINK_RATIO = 4.0

# Below this the tip stops being a tip and starts being a scar.
_TIP_MIN = 0.25
_TIP_MAX = 0.6
_SHAFT_MIN = 1.0
_SHAFT_MAX = 2.0


def from_nozzle(
    nozzle_diameter: float = 0.2,
    layer_height: float | None = None,
    shaft_diameter: float | None = None,
    **overrides,
) -> SupportParams:
    """Build a full parameter set for a given nozzle.

    Args:
        nozzle_diameter: mm. 0.2 and 0.25 are the good ones for miniatures;
            0.4 works but is less forgiving.
        layer_height: mm for the model itself. Defaults to 40% of the nozzle,
            clamped to the 0.08-0.12 range the docs recommend for minis.
        shaft_diameter: mm at the foot of a shaft, instead of the one the
            nozzle suggests. Everything sized off the shaft — its taper, the
            arms, the tip length — follows, which overriding
            ``shaft_lower_diameter`` alone would not do.
        **overrides: any SupportParams field, applied last.
    """
    n = float(nozzle_diameter)
    if n <= 0:
        raise ValueError("nozzle_diameter must be positive")

    if layer_height is None:
        layer_height = min(0.12, max(0.08, round(n * 0.4, 3)))

    tip = _clamp(n * _TIP_RATIO, _TIP_MIN, _TIP_MAX)
    nominal = _clamp(n * _SHAFT_RATIO, _SHAFT_MIN, _SHAFT_MAX)
    shaft = nominal if shaft_diameter is None else float(shaft_diameter)
    link = _clamp(n * _LINK_RATIO, n * 2.0, shaft * 0.8)

    params = SupportParams(
        nozzle_diameter=n,
        layer_height=layer_height,
        support_layer_height=round(layer_height * 2, 3),
        tip_diameter=round(tip, 3),
        tip_length=round(max(1.0, shaft), 3),
        tip_penetration=round(max(0.05, layer_height * 1.25), 3),
        brace_diameter=round(link, 3),
        # foot_diameter / foot_height / join_cone_diameter / join_cone_height
        # are deliberately left at their defaults. Every other dimension here
        # scales with the nozzle because it is a feature the nozzle has to
        # draw; the base and its join cone are the one part that answers to
        # the build plate instead, and a plate needs the same square
        # millimetres of contact whatever is extruding onto it.
        # A tip cannot bridge, so points must sit closer together than the
        # printer's reliable bridging distance. That is the nozzle's doing, so
        # it answers to the nozzle's own shaft and not to a chosen one.
        max_unsupported_span=round(max(4.0, nominal * 4.0), 3),
        # --- routing and collision ---
        # Clearance has to clear the printer's own imprecision, so it scales
        # with the nozzle rather than being a fixed gap.
        xy_clearance=round(max(0.3, n * 2.0), 3),
        # Sampling finer than a couple of support layers buys nothing: the
        # slicer cannot follow the model that closely anyway.
        collision_pitch=round(max(0.4, layer_height * 6.0), 3),
        # The avoidance field has to bracket the widest thing it may be asked
        # about. Nothing in the scaffold gets this fat; a tree's trunk may.
        max_strut_diameter=round(shaft * 2.5, 3),
        trunk_diameter=round(shaft * 2.5, 3),
        # --- scaffold ---
        # Resin shafts run roughly 0.6 mm at the top to 1.2 mm at the bottom.
        # The ratio carries over; the absolute sizes come from the nozzle.
        shaft_upper_diameter=round(max(n * 3.0, shaft * 0.55), 3),
        shaft_lower_diameter=round(shaft, 3),
        arm_diameter=round(max(n * 2.5, shaft * 0.5), 3),
    )
    return params.with_(**overrides)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


#: Named presets surfaced in the UI.
PRESETS: dict[str, SupportParams] = {
    # The default. Its shaft is fatter than the 1.2 mm the nozzle alone suggests,
    # because the figure that matters is the average over a shaft's height and
    # ours taper: 1.2 mm at the foot averages 0.93, under the 1.0 - 1.4 mm that
    # the Resin2FDM walkthrough (tested on 0.2 and 0.25 mm nozzles, Bambu A1 and
    # Neptune 3 Pro) says to aim a finished column at. 1.5 averages 1.16 and is
    # also what its FAQ says to try when supports snap. The tip stays at 0.3: the
    # same FAQ calls thick supports with thin tips "a very common and effective
    # combination", and it is the tip that leaves the scar.
    #   https://www.clonecore.net/docs/r2fdm/walkthrough
    #   https://www.clonecore.net/docs/r2fdm/faq-glossary
    "mini_0.2": from_nozzle(0.2, shaft_diameter=1.5),
    "mini_0.25": from_nozzle(0.25),
    "mini_0.4": from_nozzle(0.4),
    # Fatter and further apart: fewer scars to clean, less reliable on fine detail.
    "mini_0.2_sparse": from_nozzle(0.2, support_spacing=4.5, tip_diameter=0.4),
    # Everything held, for models that keep failing.
    "mini_0.2_dense": from_nozzle(0.2, support_spacing=2.0, overhang_angle_deg=55.0),
    # Verified combo: eSun PLA on a Bambu A1 mini with the 0.2 mm nozzle
    # upgrade, following the Resin2FDM 1.4 tutorial
    # (https://www.youtube.com/watch?v=R7pBUk8AvJ8). That guide's numbers —
    # 0.2 mm nozzle, ~0.08 mm model layers, 1.2-2.0 mm final support width,
    # 0.3-0.6 mm tips releasing cleanly off a matte/satin PLA like eSun's —
    # are exactly what `from_nozzle(0.2)` already derives, so this is that
    # derivation, 1.2 mm shaft included, under a name that pins the printer/filament pairing it was
    # actually tuned and printed on, rather than duplicating its geometry.
    "esun_pla_02_A1m": from_nozzle(0.2),
}

DEFAULT_PRESET = "mini_0.2"


def get(name: str = DEFAULT_PRESET) -> SupportParams:
    try:
        return PRESETS[name]
    except KeyError:
        raise KeyError(f"unknown preset {name!r}; have {sorted(PRESETS)}") from None
