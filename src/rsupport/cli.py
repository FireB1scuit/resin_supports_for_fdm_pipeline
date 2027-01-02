"""Headless entry point.

The browser app is the point of the project, but every stage is reachable from
here too — which is what makes the pipeline testable, scriptable over a folder
of models, and debuggable without a UI in the way.

    rsupport info      mini.stl
    rsupport orient    mini.stl -o oriented.stl
    rsupport supports  mini.stl -o ready.3mf --nozzle 0.2 --style tree
    rsupport cut       mini.stl --at 12 0 40 -o arm.stl --join magnet
    rsupport pose      mini.stl --at 12 0 40 --raise 30 -o waving.stl
    rsupport fit-test  -o fit.stl
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

from . import export as export_mod
from . import mesh_io, presets
from .types import SupportParams


def _add_param_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("support parameters", "override the preset")
    g.add_argument("--preset", default=presets.DEFAULT_PRESET, choices=sorted(presets.PRESETS))
    g.add_argument("--nozzle", type=float, help="nozzle diameter in mm; rederives every dimension")
    g.add_argument("--layer-height", type=float, dest="layer_height")
    g.add_argument(
        "--style",
        dest="support_style",
        choices=["resin", "tree"],
        help="a scaffold of thin shafts (resin, the default), or branches that join into trunks",
    )
    g.add_argument(
        "--trunk", type=float, dest="trunk_diameter", help="trees only: widest a trunk may grow (mm)"
    )
    g.add_argument("--tip", type=float, dest="tip_diameter", help="contact tip diameter (mm)")
    g.add_argument("--shaft", type=float, dest="shaft_lower_diameter", help="shaft diameter (mm)")
    g.add_argument("--spacing", type=float, dest="support_spacing", help="support spacing (mm)")
    g.add_argument("--overhang", type=float, dest="overhang_angle_deg", help="overhang angle (deg)")
    g.add_argument("--tip-style", dest="tip_style", choices=["conical", "spherical"])
    g.add_argument(
        "--lift",
        type=float,
        dest="lift_height",
        help="how far the model floats above the plate (mm); 0 sets it down flat",
    )
    g.add_argument(
        "--base-width", type=float, dest="foot_diameter", help="adhesion base diameter (mm)"
    )
    g.add_argument(
        "--base-height", type=float, dest="foot_height", help="adhesion base height (mm)"
    )
    g.add_argument(
        "--cone-width",
        type=float,
        dest="join_cone_diameter",
        help="join cone diameter where it meets the base (mm); independent of --base-width",
    )
    g.add_argument(
        "--cone-height",
        type=float,
        dest="join_cone_height",
        help="join cone height, from the top of the base to the shaft (mm); "
        "independent of --base-height",
    )
    g.add_argument(
        "--lean",
        type=float,
        dest="strut_lean_deg",
        help="how far a strut may lean off vertical (deg); the shallow angle the "
        "routing search tries first",
    )
    g.add_argument(
        "--lean-max",
        type=float,
        dest="strut_lean_max_deg",
        help="steepest lean the routing search may escalate to when --lean cannot "
        "find a route (deg); unset takes the printable limit",
    )
    g.add_argument(
        "--strut-min-length",
        type=float,
        dest="shaft_min_length",
        help="shortest a routed shaft's own length may be (mm); 0 (default) is no floor",
    )
    g.add_argument(
        "--strut-max-length",
        type=float,
        dest="shaft_max_length",
        help="longest a routed shaft's own length may be (mm); unset is no ceiling",
    )
    g.add_argument(
        "--parenting",
        type=float,
        help="0 = one shaft per contact, 1 = many tips share a shaft",
    )
    g.add_argument("--no-braces", action="store_true", help="disable diagonal cross-links")
    g.add_argument(
        "--link-thickness",
        type=float,
        dest="brace_diameter",
        help="cross-link diameter (mm)",
    )
    g.add_argument(
        "--link-span",
        type=float,
        dest="brace_max_span",
        help="furthest apart two shafts may be and still be linked (mm)",
    )
    g.add_argument(
        "--link-start",
        type=float,
        dest="brace_start_height",
        help="height above the plate below which no cross-link is laid (mm)",
    )
    g.add_argument(
        "--link-spacing",
        type=float,
        dest="brace_interval",
        help="height from one cross-link to the next up the same pair of shafts (mm)",
    )
    g.add_argument(
        "--link-headroom",
        type=float,
        dest="brace_headroom",
        help="clear air left below the shaft tops, where the arms fan out to the "
        "model; links stop this far short of it (mm)",
    )
    g.add_argument(
        "--link-angle",
        type=float,
        dest="brace_angle_deg",
        help="angle a cross-link is laid at, above horizontal (deg); clamped into "
        "the printable band, and by default the shallowest angle in it",
    )
    g.add_argument(
        "--allow-model-landings",
        action="store_true",
        help="let a shaft stand on the model where the plate cannot be routed to "
        "(partial: the shaft stops where it is rather than starting from the model)",
    )


def _params_from_args(args) -> SupportParams:
    if args.nozzle is not None:
        params = presets.from_nozzle(args.nozzle)
    else:
        params = presets.get(args.preset)

    overrides = {
        k: getattr(args, k, None)
        for k in (
            "layer_height",
            "support_style",
            "trunk_diameter",
            "tip_diameter",
            "shaft_lower_diameter",
            "support_spacing",
            "overhang_angle_deg",
            "tip_style",
            "strut_lean_deg",
            "strut_lean_max_deg",
            "shaft_min_length",
            "shaft_max_length",
            "parenting",
            "lift_height",
            "foot_diameter",
            "foot_height",
            "join_cone_diameter",
            "join_cone_height",
            "brace_diameter",
            "brace_max_span",
            "brace_interval",
            "brace_start_height",
            "brace_headroom",
            "brace_angle_deg",
        )
    }
    overrides = {k: v for k, v in overrides.items() if v is not None}
    if getattr(args, "no_braces", False):
        overrides["brace_enabled"] = False
    if getattr(args, "allow_model_landings", False):
        overrides["plate_only"] = False
    return params.with_(**overrides)


def cmd_info(args) -> int:
    mesh = mesh_io.load(args.input)
    info = mesh_io.summary(mesh)
    print(f"{Path(args.input).name}")
    print(f"  faces      {info['faces']:,}")
    print(f"  vertices   {info['vertices']:,}")
    print("  size       {:.1f} x {:.1f} x {:.1f} mm".format(*info["size"]))
    print(f"  watertight {info['watertight']}")
    return 0


def cmd_orient(args) -> int:
    from . import orient as orient_mod

    params = _params_from_args(args)
    mesh = mesh_io.load(args.input)

    t0 = time.perf_counter()
    results = orient_mod.orientations(mesh, params, top_k=3)
    dt = time.perf_counter() - t0

    print(f"evaluated in {dt:.2f}s — top {len(results)}:")
    for i, o in enumerate(results):
        terms = "  ".join(f"{k}={v:.3f}" for k, v in sorted(o.terms.items()))
        print(f"  [{i}] {o.label:<14} score={o.score:.4f}   {terms}")

    chosen = results[args.pick]
    out = orient_mod.apply(mesh, chosen)
    if args.output:
        mesh_io.save(out, args.output)
        print(f"wrote {args.output}")
    return 0


def cmd_supports(args) -> int:
    from . import sampling, supports

    params = _params_from_args(args)
    mesh = mesh_io.load(args.input)
    print(f"loaded {len(mesh.faces):,} faces")

    # The model arrives already posed the way it should print. All we do is set
    # it on the bed. Auto-orientation is available behind --auto-orient, but it
    # is a taste judgement and the file's own pose is the better default.
    if args.auto_orient:
        from . import orient as orient_mod

        t0 = time.perf_counter()
        results = orient_mod.orientations(mesh, params, top_k=3)
        chosen = results[min(args.pick, len(results) - 1)]
        mesh = orient_mod.apply(mesh, chosen)
        print(f"oriented '{chosen.label}' (score {chosen.score:.4f}) in {time.perf_counter()-t0:.2f}s")
        mesh = mesh_io.set_lift(mesh, params.lift_height)
    else:
        mesh = mesh_io.drop_to_bed(mesh, lift=params.lift_height)

    if params.lift_height > 0:
        print(f"floating the model {params.lift_height:g} mm above the plate")

    t0 = time.perf_counter()
    points = sampling.place_points(mesh, params)
    n_forced = sum(1 for p in points if p.forced)
    print(f"placed {len(points)} support points ({n_forced} forced) in {time.perf_counter()-t0:.2f}s")

    t0 = time.perf_counter()
    build = supports.build_supports(mesh, points, params)
    print(
        f"built {len(build.mesh.faces):,} support faces, {build.n_braces} links, "
        f"{len(build.dropped)} dropped in {time.perf_counter()-t0:.2f}s"
    )
    for w in build.warnings[:10]:
        print(f"  ! {w}")

    written = export_mod.export(mesh, build.mesh, args.output, params, mode=args.mode)
    for path in written:
        print(f"wrote {path}")
    return 0


def _limb(args, mesh):
    """The cross-section at ``--at``, square to the limb there or to ``--normal``."""
    from . import sections

    at = np.asarray(args.at, dtype=float)
    if getattr(args, "normal", None):
        found = sections.section_at(mesh, at, args.normal)
    else:
        # A typed point is never exactly on the skin, and that is where a limb is picked.
        c = mesh.triangles_center
        found = sections.limb_at(mesh, c[np.linalg.norm(c - at, axis=1).argmin()])
    if found is None:
        raise ValueError(f"nothing to take hold of at {args.at}")
    print("section at ({:.2f}, {:.2f}, {:.2f})".format(*found.centre)
          + " facing ({:.2f}, {:.2f}, {:.2f})".format(*found.normal) + f", {found.area:.1f} mm2")
    return found


def _cut_params(args, params: SupportParams):
    from . import cutting

    gap = args.gap if args.gap is not None else cutting.joint_defaults(params, 1.0)["clearance"]
    return cutting.CutParams(
        shape="organic" if getattr(args, "organic", False) else "flat",
        connector=args.join, count=getattr(args, "count", 1), clearance=gap,
        diameter=args.diameter, depth=args.depth, keyed=args.keyed,
    )


def cmd_cut(args) -> int:
    from . import cutting

    params = _params_from_args(args)
    mesh = mesh_io.load(args.input)
    where = _limb(args, mesh)
    done = cutting.cut(mesh, where.centre, where.normal, _cut_params(args, params), params)
    for w in done.warnings:
        print(f"  ! {w}")
    out = Path(args.output)
    parts = [*zip(("part A", "part B"), done.pieces)]
    if done.dowels is not None:
        parts.append(("dowels", done.dowels))
    for name, piece in parts:
        path = out.with_name(f"{out.stem} {name}{out.suffix}")
        mesh_io.save(piece, path)
        print(f"wrote {path}")
    return 0


def cmd_fit_test(args) -> int:
    from . import cutting

    params = _params_from_args(args)
    block, gaps = cutting.fit_test(_cut_params(args, params), params)
    mesh_io.save(block, args.output)
    print("one dot to six: gaps of " + ", ".join(f"{g:.2f}" for g in gaps) + " mm")
    print(f"wrote {args.output}")
    return 0


def cmd_pose(args) -> int:
    from . import posing

    mesh = mesh_io.load(args.input)
    rig = posing.rig_limb(mesh, _limb(args, mesh), soft=args.soft, flip=args.other_side)
    posed, warnings = posing.deform(
        rig, lift=args.raise_, swing=args.swing, twist=args.twist, stretch=args.stretch)
    for w in warnings:
        print(f"  ! {w}")
    mesh_io.save(posed, args.output)
    print(f"wrote {args.output}")
    return 0


def cmd_serve(args) -> int:
    from .web import serve

    serve(host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rsupport",
        description="Auto-orient an STL and give it resin-style supports that print on FDM.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    pi = sub.add_parser("info", help="print mesh facts")
    pi.add_argument("input")
    pi.set_defaults(func=cmd_info)

    po = sub.add_parser("orient", help="find and apply the best print orientation")
    po.add_argument("input")
    po.add_argument("-o", "--output")
    po.add_argument("--pick", type=int, default=0, help="use the Nth best orientation")
    _add_param_args(po)
    po.set_defaults(func=cmd_orient)

    ps = sub.add_parser("supports", help="place supports on a pre-posed model and export")
    ps.add_argument("input")
    ps.add_argument("-o", "--output", required=True)
    ps.add_argument("--mode", default="auto", choices=["auto", "combined", "separate", "3mf"])
    ps.add_argument(
        "--auto-orient",
        action="store_true",
        help="re-pose the model first (off by default: the file's own pose is used)",
    )
    ps.add_argument("--pick", type=int, default=0, help="with --auto-orient, use the Nth candidate")
    _add_param_args(ps)
    ps.set_defaults(func=cmd_supports)

    def sizes(p):
        p.add_argument("--preset", default=presets.DEFAULT_PRESET, choices=sorted(presets.PRESETS))
        p.add_argument("--nozzle", type=float, help="nozzle diameter in mm; sizes the joint")
        p.add_argument("--diameter", type=float, help="pin, dowel or magnet diameter (mm)")
        p.add_argument("--depth", type=float, help="how far the joint goes into each part (mm)")
        p.add_argument("--gap", type=float, help="clearance round it (mm); print a fit test to find yours")
        p.add_argument("--keyed", action="store_true", help="six-sided pins, which cannot turn")

    at = dict(type=float, nargs=3, required=True, metavar=("X", "Y", "Z"))
    pc = sub.add_parser("cut", help="cut a model in two across a limb, with a joint to put it back")
    pc.add_argument("input")
    pc.add_argument("-o", "--output", required=True, help="each part adds its own name to this one")
    pc.add_argument("--at", help="a point on the limb, in the file's own coordinates", **at)
    pc.add_argument("--normal", type=float, nargs=3, metavar=("X", "Y", "Z"),
                    help="which way the cut faces; left out, it is square across the limb")
    pc.add_argument("--organic", action="store_true", help="a wavy cut, which only goes back one way")
    pc.add_argument("--join", default="pin", choices=["none", "pin", "dowel", "magnet"])
    pc.add_argument("--count", type=int, default=1, help="how many joints")
    sizes(pc)
    pc.set_defaults(func=cmd_cut)

    pf = sub.add_parser("fit-test", help="a small block that finds the gap your printer needs")
    pf.add_argument("-o", "--output", required=True)
    pf.add_argument("--join", default="pin", choices=["pin", "dowel", "magnet"])
    sizes(pf)
    pf.set_defaults(func=cmd_fit_test)

    pp = sub.add_parser("pose", help="bend, twist or stretch a limb")
    pp.add_argument("input")
    pp.add_argument("-o", "--output", required=True)
    pp.add_argument("--at", help="a point on the joint, in the file's own coordinates", **at)
    pp.add_argument("--raise", type=float, default=0.0, dest="raise_", metavar="DEG")
    pp.add_argument("--swing", type=float, default=0.0, metavar="DEG")
    pp.add_argument("--twist", type=float, default=0.0, metavar="DEG")
    pp.add_argument("--stretch", type=float, default=0.0, metavar="MM")
    pp.add_argument("--soft", type=float, help="length the bend is spread over (mm)")
    pp.add_argument("--other-side", action="store_true", help="move the bigger side instead")
    pp.set_defaults(func=cmd_pose)

    pw = sub.add_parser("serve", help="run the browser app")
    pw.add_argument("--host", default="127.0.0.1")
    pw.add_argument("--port", type=int, default=8000)
    pw.add_argument("--no-browser", action="store_true")
    pw.set_defaults(func=cmd_serve)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
