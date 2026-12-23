"""Work around the model: looking up SolidWorks' API, DXF outlines as sketches,
document units, exporting many files, and running a recorded macro.

The functions take the session as their first argument and become its methods
(session.py). The ideas come from the SolidWorks MCP servers named in
THIRD_PARTY.md; the code is this project's own.
"""

import glob
import inspect
import os

import pythoncom

from . import binding
from .dxf import read_dxf
from .errors import SolidWorksError
from .units import mm_to_m

_UNIT_SYSTEMS = {"cgs": 1, "mks": 2, "ips": 3, "mmgs": 5}  # swUnitSystem_e
_UNIT_SYSTEM = 263                                         # swUserPreferenceIntegerValue_e.swUnitSystem
_NO_OPTION = 0                                             # swUserPreferenceOption_e.swDetailingNoOptionSpecified


def lookup_api(session, query: str, limit: int = 40) -> dict:
    """Search the installed SolidWorks' own type library: interfaces, methods
    with their arguments, properties and constants."""
    words = query.replace(".", " ").lower().split()
    if not words:
        raise SolidWorksError("query is empty: give part of a name, such as 'IFeatureManager Shell'.")
    session._ensure()
    found = []
    for interface, cls in vars(session._mod).items():
        if not isinstance(cls, type) or interface.startswith("_") or not hasattr(cls, "CLSID"):
            continue
        members = {n: "property" for n in (*getattr(cls, "_prop_map_get_", {}), *getattr(cls, "_prop_map_put_", {}))}
        for name, method in vars(cls).items():
            if inspect.isfunction(method) and not name.startswith("_"):
                arguments = [a for a in inspect.signature(method).parameters if a != "self"]
                members[name] = f"({', '.join(arguments)})"
        for name, kind in members.items():
            full = f"{interface}.{name}"
            if all(w in full.lower() for w in words):
                exact = name.lower() == words[-1]
                found.append((not exact, len(full), full if kind == "property" else full + kind, kind == "property"))
    constants = [(name not in query, len(name), f"{name} = {value}") for name, value in _constants(session).items()
                 if all(w in name.lower() for w in words)]
    found.sort()
    constants.sort()
    return {"ok": True, "members": [text + (" (property)" if is_property else "") for _, _, text, is_property in found[:limit]],
            "constants": [c[2] for c in constants[:limit]], "matches": len(found) + len(constants)}


def _constants(session) -> dict:
    """Every enumeration value of swconst.tlb as 'swEnum_e.swName'."""
    cached = getattr(session, "_api_constants", None)
    if cached is not None:
        return cached
    path = os.path.join(session._sw.GetExecutablePath(), "swconst.tlb")
    values = {}
    if os.path.isfile(path):
        library = pythoncom.LoadTypeLib(path)
        for i in range(library.GetTypeInfoCount()):
            info = library.GetTypeInfo(i)
            enumeration = library.GetDocumentation(i)[0]
            for j in range(info.GetTypeAttr().cVars):
                variable = info.GetVarDesc(j)
                values[f"{enumeration}.{info.GetNames(variable.memid)[0]}"] = variable.value
    session._api_constants = values
    return values


def import_dxf_sketch(session, path: str, plane: str = "front", origin_mm: list | None = None,
                      layers: list | None = None, name: str = "DxfSketch") -> dict:
    """Draw a DXF outline as a sketch of the part, to extrude or cut with
    extrude_sketch / cut_sketch. origin_mm: the DXF point laid on the origin."""
    path = os.path.abspath(path)
    if not path.lower().endswith(".dxf") or not os.path.isfile(path):
        raise SolidWorksError(f"No .dxf file at {path}.")
    with open(path, encoding="utf-8", errors="replace") as handle:
        entities, skipped = read_dxf(handle.read(), layers)
    if not entities:
        raise SolidWorksError(f"No lines, arcs, circles or polylines in {path}" + (f" (only {skipped})." if skipped else "."))
    session._require_part()
    model = session._model
    reference, _ = session._plane_at(plane, 0.0)
    before = {f.Name for f in session._history()}
    model.ClearSelection2(True)
    if not reference.Select2(False, 0):
        raise SolidWorksError(f"Could not select the plane '{plane}'.")
    shift = origin_mm or [0.0, 0.0]

    def at(point):
        return mm_to_m(point[0] - shift[0]), mm_to_m(point[1] - shift[1]), 0.0

    sk = binding.wrap(model.SketchManager, session._mod.ISketchManager)
    sk.InsertSketch(True)
    sk.AddToDB = True
    try:
        drawn = []
        for entity in entities:
            if "line" in entity:
                made = sk.CreateLine(*at(entity["start"]), *at(entity["end"]))
            elif "circle" in entity:
                made = sk.CreateCircleByRadius(*at(entity["center"]), mm_to_m(entity["radius"]))
            else:
                made = sk.CreateArc(*at(entity["center"]), *at(entity["start"]), *at(entity["end"]), 1)
            if made is None:
                raise SolidWorksError(f"SolidWorks could not draw {entity}.")
            drawn.append(binding.wrap(made, session._mod.ISketchSegment))
        sk.AddToDB = False
        state = session._fix_sketch(sk, drawn)
        length = sum(s.GetLength() for s in drawn) * 1000
    finally:
        sk.AddToDB = False
        model.ClearSelection2(True)
        sk.InsertSketch(True)
    feature = [f for f in session._history() if f.Name not in before][-1]
    feature.Name = name
    return {"ok": True, "sketch": feature.Name, "segments": len(drawn), "length_mm": round(length, 4),
            "fully_defined": state["fully_defined"], **({"left_out": skipped} if skipped else {})}


def set_document_units(session, system: str) -> dict:
    """The units the document shows: mmgs, cgs, mks or ips. Sizes do not change."""
    if system not in _UNIT_SYSTEMS:
        raise SolidWorksError(f"system is one of {', '.join(_UNIT_SYSTEMS)} (got '{system}').")
    model = session._require_model()
    extension = binding.wrap(model.Extension, session._mod.IModelDocExtension)
    extension.SetUserPreferenceInteger(_UNIT_SYSTEM, _NO_OPTION, _UNIT_SYSTEMS[system])
    if extension.GetUserPreferenceInteger(_UNIT_SYSTEM, _NO_OPTION) != _UNIT_SYSTEMS[system]:
        raise SolidWorksError(f"SolidWorks did not take the units {system}.")
    return {"ok": True, "units": system}


def export_files(session, files: list | str, folder: str, file_format: str = "step") -> dict:
    """Export many saved parts and assemblies: a list of paths, or a pattern
    such as 'C:/robot/*.sldprt'. Each file that was closed is closed again."""
    paths = sorted(glob.glob(files)) if isinstance(files, str) else list(files)
    paths = [os.path.abspath(p) for p in paths if not os.path.basename(p).startswith("~$")]
    wrong = [p for p in paths if not p.lower().endswith((".sldprt", ".sldasm")) or not os.path.isfile(p)]
    if wrong or not paths:
        raise SolidWorksError(f"These are no saved parts or assemblies: {wrong}." if wrong else f"No file matches {files}.")
    session._ensure()
    folder = os.path.abspath(folder)
    os.makedirs(folder, exist_ok=True)
    current, rows = session._model, []
    already = {os.path.normcase(d.GetPathName() or "") for d in session._open_documents()}
    try:
        for path in paths:
            stem = os.path.splitext(os.path.basename(path))[0]
            target = os.path.join(folder, f"{stem}.{file_format.lower().lstrip('.')}")
            row = {"file": path}
            try:
                (session.open_assembly if path.lower().endswith(".sldasm") else session.open_part)(path)
                row.update(path=target, bytes=session.export(target)["bytes"])
            except SolidWorksError as error:
                row["error"] = str(error)
            finally:
                opened = session._model
                if opened is not None and opened is not current and os.path.normcase(path) not in already:
                    session._sw.CloseDoc(opened.GetTitle())
            rows.append(row)
    finally:
        session._model = current
    failed = [r["file"] for r in rows if "error" in r]
    return {"ok": not failed, "folder": folder, "exported": len(rows) - len(failed), "files": rows,
            **({"error": f"{len(failed)} files were not exported: see files."} if failed else {})}


def run_macro(session, path: str, module: str, procedure: str = "main") -> dict:
    """Run a macro file recorded or written in SolidWorks (.swp, .dll)."""
    path = os.path.abspath(path)
    if not path.lower().endswith((".swp", ".dll")) or not os.path.isfile(path):
        raise SolidWorksError(f"No .swp or .dll macro at {path}.")
    session._ensure()
    result = session._sw.RunMacro2(path, module, procedure, 1, 0)  # 1: unload it afterwards
    ran, error = result if isinstance(result, tuple) else (result, 0)
    if not ran:
        raise SolidWorksError(f"SolidWorks did not run {module}.{procedure} (error {error}). The module is the name shown "
                              "in the macro editor, often the file's name followed by 1.")
    return {"ok": True, "macro": path, "ran": f"{module}.{procedure}"}


TOOLS = (lookup_api, import_dxf_sketch, set_document_units, export_files, run_macro)
READ_ONLY = {"lookup_api", "export_files"}
