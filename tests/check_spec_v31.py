"""Static checks of the window against hunney_bedjur UI spec v3.1 §10 and §2.1.

Rewritten for P-12 against the spec text, not fitted to the page:
  V5  any border-left over 1 px fails; selection markers are ::before bars
  V9  crimson only in the spec §10 list: band rule, claw, segment, row, rail,
      tab and radio selection, focus, batch count. Listbox options carry the
      same row marker, pending the spec amendment in Q-3
  V3  middle dots and arrows are searched in index.html and in every string
      literal of cadconvert/**/*.py (through ast)
  tokens  compared with the §2.1 block in tests/spec/ui-v3.1-tokens.txt;
      --require-spec fails the run when no spec file is given (CI)

Run:  python tests/check_spec_v31.py tests/spec/ui-v3.1-tokens.txt --require-spec
      python tests/check_spec_v31.py --html other.html     (a page to check)
Exit status 1 on any failure. run_checks() is used by the mutation tests.
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "cadconvert" / "ui" / "static" / "index.html"
PACKAGE = ROOT / "cadconvert"
BANNED_CHARS = {"·": "middle dot", "→": "arrow"}
BANNED_ENTITIES = ("&middot;", "&#183;", "&rarr;", "&#8594;")

# Spec §10 V9, one pattern per place crimson may appear, by category.
CRIMSON_ALLOWED = [
    ("band rule", r"\.band"),
    ("claw", r"\.claw.*"),
    ("segment selection", r"\.seg button\[aria-(checked|pressed)=true\]"),
    ("row selection", r"\.item\[aria-selected=true\]::before"),
    ("rail selection", r"\.rail button\[aria-selected=true\]::before"),
    ("tab selection", r".*\[role=tab\]\[aria-selected=true\].*"),
    ("radio selection", r"\.card\[aria-checked=true\]( \.rd(::after)?)?"),
    ("focus", r".*:focus(-visible)?"),
    ("batch count", r"\.runpanel \.pos"),
    # Q-3: the format menu's listbox options use the row marker. Allowed
    # here pending the spec amendment that names listbox options beside rows.
    ("listbox option selection (Q-3)", r"\.menu \.it\[aria-selected=true\]::before"),
]
# Spacing scale (spec §3: 4 8 12 16 24 32) plus the exceptions the spec itself
# implies: 0, 2 and 3 inside tracks and the band rule, 20 the band and body side
# margin (§4.1), negative values that pull a separator to the panel edge.
SPACING_ALLOWED = {"0", "2", "3", "4", "8", "12", "16", "20", "24", "32", "-4", "-16"}
RADII_ALLOWED = {"var(--r-control)", "var(--r-panel)", "var(--r-bar)", "50%", "10px"}

# §2.1 token name -> CSS custom property on the page
COLOR_NAMES = {
    "ground": "ground", "surface": "surface", "surface_raised": "raised", "surface_hover": "hover",
    "row_hover": "row-hover", "scrim": "scrim", "hairline": "hairline", "control_line": "control-line",
    "crown": "crown", "crown_hover": "crown-hover", "crown_pressed": "crown-pressed", "on_crown": "on-crown",
    "on_crown_muted": "on-crown-muted", "on_crown_line": "on-crown-line", "on_crown_ok": "on-crown-ok",
    "text": "text", "text_muted": "muted", "text_faint": "faint", "text_disabled": "disabled", "focus": "focus",
    "crimson": "crimson", "crimson_line": "crimson-line", "crimson_text": "crimson-text",
    "wait_soft": "wait-soft", "wait_text": "wait-text", "work": "work", "work_soft": "work-soft",
    "work_text": "work-text", "attn": "attn", "attn_soft": "attn-soft", "attn_text": "attn-text",
    "done": "done", "done_soft": "done-soft", "done_text": "done-text", "fault": "fault",
    "fault_bar": "fault-bar", "fault_soft": "fault-soft", "fault_text": "fault-text",
}
GEOMETRY_NAMES = {"RADIUS_CONTROL": "r-control", "RADIUS_PANEL": "r-panel",
                  "HEIGHT_CONTROL": "h-control", "HEIGHT_COMPACT": "h-compact",
                  "HEIGHT_ROW": "h-row", "HEIGHT_BAND": "h-band"}
TYPE_NAMES = ["fs-title", "fs-section", "fs-body", "fs-caption", "fs-path"]   # order of the PT_ tuple
PX_PER_PT = 96 / 72
MOTION_NAMES = {"MOTION_SWITCH_MS": "motion-switch", "MOTION_EXPAND_MS": "motion-expand"}


def _parts(html: str):
    css = re.sub(r"/\*.*?\*/", "", html[html.index("<style>"):html.index("</style>")], flags=re.S)
    root = css[css.index(":root{"):css.index("}", css.index(":root{"))]
    rules = css[css.index("}", css.index(":root{")) + 1:]
    body = html[html.index("<body>"):]
    return css, root, rules, body


def _rules(css_rules: str):
    """(selector list, declarations) for each innermost rule."""
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css_rules):
        sels = [s.strip() for s in m.group(1).split(",")]
        yield sels, m.group(2)


def python_strings(package: Path) -> Dict[str, List[str]]:
    """Every string literal per .py file under `package`, f-string parts included."""
    out: Dict[str, List[str]] = {}
    for p in sorted(package.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), str(p))
        out[str(p.relative_to(package.parent))] = [
            n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    return out


def run_checks(html: str, py_strings: Optional[Dict[str, List[str]]] = None,
               spec: Optional[str] = None, verbose: bool = True) -> List[str]:
    fails: List[str] = []

    def check(ok: bool, msg: str) -> None:
        if verbose:
            print(("PASS " if ok else "FAIL ") + msg)
        if not ok:
            fails.append(msg)

    css, root, rules, body = _parts(html)
    markup = body.split("<script>")[0]

    # P1 / check 1: no hex outside the token block
    check(not re.findall(r"#[0-9A-Fa-f]{6}\b", rules), "no hex colour outside :root tokens")
    check(not re.findall(r"#[0-9A-Fa-f]{6}\b", markup), "no hex colour in markup")

    # V2: Claw Red (--fault) only on the fault tag
    fault_sels = [s for sels, decl in _rules(rules) if re.search(r"var\(--fault\)", decl) for s in sels]
    check(fault_sels == [".f-fault"], f"Claw Red only in the fault tag rule (V2): {fault_sels}")

    # V3: no uppercase, letter-spacing, middle dots or arrows
    check("uppercase" not in css and "letter-spacing" not in css, "no uppercase or letter-spacing (V3)")
    for ch, name in BANNED_CHARS.items():
        check(ch not in html, f"no {name} in index.html (V3)")
    check(not any(e in html for e in BANNED_ENTITIES), "no middle-dot or arrow entities in index.html (V3)")
    if py_strings is not None:
        hits = sorted({f"{f}: {name}" for f, lits in py_strings.items() for s in lits
                       for ch, name in BANNED_CHARS.items() if ch in s})
        check(not hits, f"no middle dots or arrows in Python string literals (V3) {hits or ''}")

    # V4: radii 4, 8, 2 (bars, segments in a track) and full round on switch/radio/dots
    radii = set(re.findall(r"border-radius:([^;}]+)", rules))
    check(radii <= RADII_ALLOWED, f"radius values limited to 4/8/2 and round controls (V4): {sorted(radii)}")
    rv = dict(re.findall(r"--(r-[a-z]+):(\d+px)", root))
    check(rv == {"r-control": "4px", "r-panel": "8px", "r-bar": "2px"}, f"radius tokens 4/8/2: {rv}")

    # V5: no border-left wider than 1 px anywhere; markers are ::before bars
    wide = re.findall(r"border-left(?:-width)?\s*:\s*(\d+(?:\.\d+)?)px", rules)
    check(all(float(w) <= 1 for w in wide), f"no border-left over 1 px (V5): {wide}")

    # V9: crimson only where spec §10 allows it
    bad = []
    for sels, decl in _rules(rules):
        if not re.search(r"var\(--crimson(-line|-text)?\)", decl):
            continue
        for sel in sels:
            if not any(re.fullmatch(pat, sel) for _, pat in CRIMSON_ALLOWED):
                bad.append(sel)
    check(not bad, f"crimson only on band, claw, selection, focus, batch count (V9): {bad}")
    claw = re.search(r'<svg class="claw".*?</svg>', markup, flags=re.S)
    outside = markup.replace(claw.group(0), "") if claw else markup
    check("var(--crimson" not in outside, "crimson in markup only in the claw mark (V9)")

    # spacing scale
    pads = re.findall(r"(?:padding|gap|margin)[a-z-]*:([^;}]+)", rules)
    vals = {v for p in pads for v in re.findall(r"(-?\d+)px", p)}
    check(vals <= SPACING_ALLOWED, f"spacing values from the scale: {sorted(vals, key=int)}")

    # tokens against the spec
    if spec is not None:
        want = {k.lower(): v.upper() for k, v in re.findall(r"COLOR_([A-Z_]+)\s*=\s*\"#([0-9A-Fa-f]{6})\"", spec)}
        have = {k: v.upper() for k, v in re.findall(r"--([a-z-]+):#([0-9A-Fa-f]{6})", root)}
        missing = sorted(set(want) - set(COLOR_NAMES))
        check(not missing, f"every §2.1 colour token is mapped to the page: {missing}")
        diff = [(k, want.get(k), have.get(c)) for k, c in COLOR_NAMES.items() if want.get(k) != have.get(c)]
        check(not diff, f"all {len(COLOR_NAMES)} colour tokens equal spec §2.1 {diff or ''}")
        px = dict(re.findall(r"--([a-z-]+):(\d+)px", root))
        geo = [(n, v, px.get(c)) for n, c in GEOMETRY_NAMES.items()
               for v in re.findall(rf"\b{n}\s*=\s*(\d+)", spec) if v != px.get(c)]
        check(not geo, f"radius and height tokens equal spec §2.1 {geo or ''}")
        pts = re.search(r"PT_TITLE.*?=\s*([\d.]+),\s*([\d.]+),\s*([\d.]+),\s*([\d.]+),\s*([\d.]+)", spec)
        if pts:
            typ = [(c, round(float(v) * PX_PER_PT), px.get(c)) for c, v in zip(TYPE_NAMES, pts.groups())
                   if str(round(float(v) * PX_PER_PT)) != px.get(c)]
            check(not typ, f"type sizes equal spec §2.1 (pt * 96 / 72) {typ or ''}")
        ms = dict(re.findall(r"--(motion-[a-z]+):(\d+)ms", root))
        mot = [(n, v, ms.get(c)) for n, c in MOTION_NAMES.items()
               for v in re.findall(rf"\b{n}\s*=\s*(\d+)", spec) if v != ms.get(c)]
        check(not mot, f"motion tokens equal spec §2.1 {mot or ''}")
    return fails


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("spec", nargs="?", help="spec §2.1 token block, e.g. tests/spec/ui-v3.1-tokens.txt")
    ap.add_argument("--require-spec", action="store_true", help="fail when no spec file is given (CI)")
    ap.add_argument("--html", default=str(PAGE), help="page to check (default: the window)")
    args = ap.parse_args(argv)
    if args.require_spec and not args.spec:
        print("FAIL no spec file given (--require-spec)")
        return 1
    spec = Path(args.spec).read_text(encoding="utf-8") if args.spec else None
    fails = run_checks(Path(args.html).read_text(encoding="utf-8"), python_strings(PACKAGE), spec)
    print(f"\n{len(fails)} failure(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
