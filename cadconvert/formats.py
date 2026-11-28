"""Format registry: what SOLIDWORKS can open and what it can save.

Sources: SOLIDWORKS Help "Importing and Exporting SOLIDWORKS Documents" (2021)
data-translation table, "File Types" (2025), and the ISldWorks::LoadFile4
remarks (2023). Availability of some translators depends on the SOLIDWORKS
release and licence (CATIA V5 needs the CATIA translator; JT and some
third-party native formats need 3D Interconnect). A format that the installed
release cannot handle fails per file with SOLIDWORKS's own error code; it does
not stop the batch.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Optional, Tuple

PART = "part"
ASSEMBLY = "assembly"
DRAWING = "drawing"
ALL_KINDS = frozenset({PART, ASSEMBLY, DRAWING})
MODEL_KINDS = frozenset({PART, ASSEMBLY})

# STEP application protocols SOLIDWORKS Save As writes. AP242 is written only by
# MBD's Publish STEP 242 command; writing 242 to swStepAP crashed the export
# (CC-19). The only source for this list: config, cli, sw_session and the page
# (through /api/meta) all read it from here (CC-31).
STEP_APS = (203, 214)
STEP_AP_DEFAULT = 214

# swDocumentTypes_e (stable since SW 2001; also resolved from swconst.tlb)
DOC_TYPE_BY_KIND = {PART: 1, ASSEMBLY: 2, DRAWING: 3}
KIND_BY_DOC_TYPE = {v: k for k, v in DOC_TYPE_BY_KIND.items()}

# How a source file is brought into SOLIDWORKS
OPEN_NATIVE = "native"    # ISldWorks::OpenDoc6
OPEN_IMPORT = "import"    # ISldWorks::LoadFile4, ArgString "r"
OPEN_MESH = "mesh"        # LoadFile4 after setting the mesh import body type
OPEN_DXF = "dxf"          # LoadFile4 with ImportDxfDwgData defaults -> drawing


@dataclass(frozen=True)
class InputFormat:
    key: str
    label: str
    extensions: Tuple[str, ...]
    method: str
    kinds: FrozenSet[str]                 # what the opened document can be
    native_kind: Optional[str] = None     # fixed kind for native files
    note: str = ""


@dataclass(frozen=True)
class OutputFormat:
    key: str
    label: str
    extension: str
    kinds: FrozenSet[str]                 # document kinds that can save to it
    family: str
    needs_visible_window: bool = False    # raster output renders the view
    note: str = ""
    # Behaviour the session keys on, so no call site compares format keys (CC-44)
    uses_step_ap: bool = False            # the STEP application protocol preference applies
    sheet_option: bool = False            # the DXF/DWG multi-sheet preference applies
    all_sheets: bool = False              # a drawing saves every sheet into one file (PDF)


INPUT_FORMATS: List[InputFormat] = [
    # --- SOLIDWORKS native -------------------------------------------------
    InputFormat("sldprt", "SOLIDWORKS Part", (".sldprt",), OPEN_NATIVE,
                frozenset({PART}), PART),
    InputFormat("sldasm", "SOLIDWORKS Assembly", (".sldasm",), OPEN_NATIVE,
                frozenset({ASSEMBLY}), ASSEMBLY),
    InputFormat("slddrw", "SOLIDWORKS Drawing", (".slddrw",), OPEN_NATIVE,
                frozenset({DRAWING}), DRAWING),
    InputFormat("prtdot", "SOLIDWORKS Part Template", (".prtdot",), OPEN_NATIVE,
                frozenset({PART}), PART),
    InputFormat("asmdot", "SOLIDWORKS Assembly Template", (".asmdot",), OPEN_NATIVE,
                frozenset({ASSEMBLY}), ASSEMBLY),
    InputFormat("drwdot", "SOLIDWORKS Drawing Template", (".drwdot",), OPEN_NATIVE,
                frozenset({DRAWING}), DRAWING),
    # --- Neutral 3D --------------------------------------------------------
    InputFormat("step", "STEP (AP203/214/242)", (".step", ".stp"), OPEN_IMPORT, MODEL_KINDS),
    InputFormat("iges", "IGES", (".igs", ".iges"), OPEN_IMPORT, MODEL_KINDS),
    InputFormat("parasolid", "Parasolid",
                (".x_t", ".x_b", ".xmt_txt", ".xmt_bin"), OPEN_IMPORT, MODEL_KINDS),
    InputFormat("acis", "ACIS", (".sat", ".sab", ".asat", ".asab"), OPEN_IMPORT, MODEL_KINDS),
    InputFormat("vda", "VDAFS", (".vda",), OPEN_IMPORT, frozenset({PART})),
    InputFormat("ifc", "IFC", (".ifc",), OPEN_IMPORT, MODEL_KINDS),
    InputFormat("jt", "JT", (".jt",), OPEN_IMPORT, MODEL_KINDS,
                note="Needs 3D Interconnect enabled."),
    InputFormat("rhino", "Rhino", (".3dm",), OPEN_IMPORT, frozenset({PART})),
    InputFormat("dxf3d", "DXF 3D", (".dxf",), OPEN_IMPORT, frozenset({PART}),
                note="Shares .dxf with 2D DXF. Choose one per run."),
    # --- Third-party native ------------------------------------------------
    InputFormat("inventor", "Autodesk Inventor", (".ipt", ".iam"), OPEN_IMPORT, MODEL_KINDS),
    InputFormat("catia", "CATIA V5", (".catpart", ".catproduct"), OPEN_IMPORT, MODEL_KINDS,
                note="Needs the CATIA V5 translator licence or 3D Interconnect."),
    InputFormat("creo", "PTC Creo / Pro/ENGINEER", (".prt", ".asm"), OPEN_IMPORT, MODEL_KINDS,
                note=".prt is shared with NX; .asm with Solid Edge. SOLIDWORKS detects the source."),
    InputFormat("nx", "Siemens NX / Unigraphics", (".prt",), OPEN_IMPORT, MODEL_KINDS),
    InputFormat("solidedge", "Solid Edge", (".par", ".psm", ".asm"), OPEN_IMPORT, MODEL_KINDS),
    InputFormat("cadkey", "CADKEY", (".ckd",), OPEN_IMPORT, MODEL_KINDS),
    # --- Mesh ----------------------------------------------------------------
    InputFormat("stl", "STL", (".stl",), OPEN_MESH, frozenset({PART})),
    InputFormat("obj", "OBJ", (".obj",), OPEN_MESH, frozenset({PART})),
    InputFormat("off", "OFF", (".off",), OPEN_MESH, frozenset({PART})),
    InputFormat("ply", "PLY", (".ply", ".ply2"), OPEN_MESH, frozenset({PART})),
    InputFormat("3mf", "3D Manufacturing Format", (".3mf",), OPEN_MESH, frozenset({PART})),
    InputFormat("vrml", "VRML", (".wrl",), OPEN_MESH, MODEL_KINDS),
    # --- 2D --------------------------------------------------------------------
    InputFormat("dxf", "DXF (2D, to drawing)", (".dxf",), OPEN_DXF, frozenset({DRAWING}),
                note="Imported with SOLIDWORKS's default sheet, scale and units."),
    InputFormat("dwg", "DWG (2D, to drawing)", (".dwg",), OPEN_DXF, frozenset({DRAWING}),
                note="Imported with SOLIDWORKS's default sheet, scale and units."),
]

OUTPUT_FORMATS: List[OutputFormat] = [
    # --- SOLIDWORKS native -------------------------------------------------
    OutputFormat("sldprt", "SOLIDWORKS Part", ".sldprt", MODEL_KINDS, "native",
                 note="From an assembly: saved as a single multibody part."),
    OutputFormat("sldasm", "SOLIDWORKS Assembly", ".sldasm", frozenset({ASSEMBLY}), "native"),
    OutputFormat("slddrw", "SOLIDWORKS Drawing", ".slddrw", frozenset({DRAWING}), "native"),
    # --- Neutral 3D --------------------------------------------------------
    OutputFormat("step", "STEP", ".step", MODEL_KINDS, "neutral",
                 note="Application protocol set in Settings (AP203 or AP214).", uses_step_ap=True),
    OutputFormat("stp", "STEP (.stp)", ".stp", MODEL_KINDS, "neutral", uses_step_ap=True),
    OutputFormat("iges", "IGES", ".igs", MODEL_KINDS, "neutral"),
    OutputFormat("x_t", "Parasolid text", ".x_t", MODEL_KINDS, "neutral"),
    OutputFormat("x_b", "Parasolid binary", ".x_b", MODEL_KINDS, "neutral"),
    OutputFormat("sat", "ACIS", ".sat", MODEL_KINDS, "neutral"),
    OutputFormat("vda", "VDAFS", ".vda", frozenset({PART}), "neutral"),
    OutputFormat("ifc", "IFC", ".ifc", MODEL_KINDS, "neutral"),
    OutputFormat("3dxml", "3D XML", ".3dxml", MODEL_KINDS, "neutral"),
    # --- Mesh / visual -----------------------------------------------------
    OutputFormat("stl", "STL", ".stl", MODEL_KINDS, "mesh"),
    OutputFormat("3mf", "3D Manufacturing Format", ".3mf", MODEL_KINDS, "mesh"),
    OutputFormat("wrl", "VRML", ".wrl", MODEL_KINDS, "mesh"),
    OutputFormat("glb", "glTF binary", ".glb", MODEL_KINDS, "mesh",
                 note="Extended-reality export; recent releases only."),
    OutputFormat("gltf", "glTF", ".gltf", MODEL_KINDS, "mesh",
                 note="Extended-reality export; recent releases only."),
    OutputFormat("cgr", "CATIA Graphics", ".cgr", MODEL_KINDS, "visual"),
    OutputFormat("hcg", "Highly Compressed Graphics", ".hcg", MODEL_KINDS, "visual"),
    OutputFormat("hsf", "HOOPS", ".hsf", MODEL_KINDS, "visual"),
    OutputFormat("eprt", "eDrawings Part", ".eprt", frozenset({PART}), "visual"),
    OutputFormat("easm", "eDrawings Assembly", ".easm", frozenset({ASSEMBLY}), "visual"),
    OutputFormat("edrw", "eDrawings Drawing", ".edrw", frozenset({DRAWING}), "visual"),
    # --- Documents and 2D --------------------------------------------------
    OutputFormat("pdf", "PDF", ".pdf", ALL_KINDS, "document",
                 note="Drawings: every sheet in one PDF. Parts and assemblies: 3D PDF.",
                 all_sheets=True),
    OutputFormat("dxf", "DXF", ".dxf", frozenset({DRAWING}), "2d",
                 note="Sheet handling set in Settings (active / one file / separate files).",
                 sheet_option=True),
    OutputFormat("dwg", "DWG", ".dwg", frozenset({DRAWING}), "2d",
                 note="Sheet handling set in Settings (active / one file / separate files).",
                 sheet_option=True),
    OutputFormat("ai", "Adobe Illustrator", ".ai", MODEL_KINDS, "2d"),
    # --- Raster ----------------------------------------------------------------
    OutputFormat("jpg", "JPEG", ".jpg", ALL_KINDS, "image", True),
    OutputFormat("png", "PNG", ".png", ALL_KINDS, "image", True,
                 note="Recent releases only."),
    OutputFormat("tif", "TIFF", ".tif", ALL_KINDS, "image", True),
    OutputFormat("psd", "Adobe Photoshop", ".psd", ALL_KINDS, "image", True),
]

INPUTS: Dict[str, InputFormat] = {f.key: f for f in INPUT_FORMATS}

# Targets tried in this order when the chosen one cannot be saved from the
# chosen source (the window keeps the pair valid, ui/server._fix_target).
FALLBACK_TARGETS = ("step", "sldprt", "pdf")
OUTPUTS: Dict[str, OutputFormat] = {f.key: f for f in OUTPUT_FORMATS}

# Friendly aliases accepted on the command line
INPUT_ALIASES = {
    "stp": "step", "igs": "iges", "x_t": "parasolid", "x_b": "parasolid",
    "sat": "acis", "ipt": "inventor", "iam": "inventor", "catpart": "catia",
    "catproduct": "catia", "par": "solidedge", "psm": "solidedge",
    "3dm": "rhino", "wrl": "vrml", "ply2": "ply", "part": "sldprt",
    "assembly": "sldasm", "drawing": "slddrw",
}
OUTPUT_ALIASES = {"igs": "iges", "parasolid": "x_t", "acis": "sat", "tiff": "tif",
                  "jpeg": "jpg", "vrml": "wrl", "part": "sldprt",
                  "assembly": "sldasm", "drawing": "slddrw"}


def resolve_input(name: str) -> InputFormat:
    k = name.strip().lower().lstrip(".")
    k = INPUT_ALIASES.get(k, k)
    if k not in INPUTS:
        raise KeyError(f"Unknown source format '{name}'. Run with --list-formats.")
    return INPUTS[k]


def resolve_output(name: str) -> OutputFormat:
    k = name.strip().lower().lstrip(".")
    k = OUTPUT_ALIASES.get(k, k)
    if k not in OUTPUTS:
        raise KeyError(f"Unknown target format '{name}'. Run with --list-formats.")
    return OUTPUTS[k]


def compatible_outputs(src: InputFormat) -> List[OutputFormat]:
    """Targets that at least one document kind of `src` can save to."""
    return [o for o in OUTPUT_FORMATS if o.kinds & src.kinds]


def check_pair(src: InputFormat, dst: OutputFormat) -> Tuple[bool, str]:
    """(ok, reason). ok=False means no document kind of src can save to dst.

    A partial match (e.g. STEP -> .sldasm, valid only when the STEP file holds
    an assembly) is allowed; files that resolve to the wrong kind fail
    individually with a stated reason.
    """
    common = src.kinds & dst.kinds
    if not common:
        need = "/".join(sorted(dst.kinds))
        have = "/".join(sorted(src.kinds))
        return False, (f"{dst.label} can only be saved from a {need}; "
                       f"{src.label} opens as a {have}.")
    if common != src.kinds:
        return True, (f"Only {'/'.join(sorted(common))} files can be saved as "
                      f"{dst.label}; others will be reported as failed.")
    return True, ""


def same_format(src: InputFormat, dst: OutputFormat) -> bool:
    return dst.extension in src.extensions


def format_table() -> str:
    lines = ["SOURCE FORMATS (--from)", ""]
    for f in INPUT_FORMATS:
        exts = " ".join(f.extensions)
        lines.append(f"  {f.key:<11} {f.label:<32} {exts:<34} -> {'/'.join(sorted(f.kinds))}")
        if f.note:
            lines.append(f"  {'':<11} {f.note}")
    lines += ["", "TARGET FORMATS (--to)", ""]
    for o in OUTPUT_FORMATS:
        lines.append(f"  {o.key:<11} {o.label:<32} {o.extension:<8} from {'/'.join(sorted(o.kinds))}")
        if o.note:
            lines.append(f"  {'':<11} {o.note}")
    return "\n".join(lines)


def extensions_for(inputs: Iterable[InputFormat]) -> Tuple[str, ...]:
    seen: List[str] = []
    for f in inputs:
        for e in f.extensions:
            if e not in seen:
                seen.append(e)
    return tuple(seen)
