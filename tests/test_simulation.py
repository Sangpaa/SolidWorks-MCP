"""Exercise real pywin32 argument construction without loading SolidWorks."""

import csv
import json
from pathlib import Path
from types import SimpleNamespace

import itertools

import pytest
import pythoncom

from solidworks_mcp import simulation as sim
from solidworks_mcp.errors import SolidWorksError
from solidworks_mcp.session import SolidWorksSession


def test_real_in_process_idispatch_and_byref_buffers():
    """Check pywin32's actual Invoke marshaling with a local COM test object."""
    from win32com.client import Dispatch as client_dispatch
    from win32com.server.util import wrap

    class LocalObject:
        _public_attrs_ = ["Size"]
        _public_methods_ = ["GetLocation", "ArrayResult", "Failure"]
        Size = 1

        def GetLocation(self, x, y, z):
            return None, 2.25, -1.5, 0.0

        def ArrayResult(self, faces, error):
            return [len(faces), self.Size], 0

        def Failure(self, error):
            return None, 12

    raw = wrap(LocalObject())
    sim._put(raw, "Size", 4)
    assert sim._get(raw, "Size") == 4
    outputs = [sim._out(pythoncom.VT_R8) for _ in range(3)]
    sim._call(raw, "GetLocation", *outputs)
    assert [v.value for v in outputs] == [2.25, -1.5, 0.0]
    assert sim._checked(raw, "ArrayResult", [client_dispatch(raw), client_dispatch(raw)]) == (2, 4)
    with pytest.raises(SolidWorksError, match="Failure.*12"):
        sim._checked(raw, "Failure")


class Dispatch:
    """Small IDispatch test double. Separate named property gets, puts and calls."""

    def __init__(self, **members):
        self.members = members
        self.calls = []
        self.names = []

    def GetIDsOfNames(self, name):
        self.names.append(name)
        return len(self.names) + 50

    def Invoke(self, dispid, lcid, flags, result, *args):
        name = self.names[dispid - 51]
        assert lcid == 0
        self.calls.append((name, args))
        if flags == pythoncom.DISPATCH_PROPERTYPUT:
            assert not result
            self.members[name], = args
        elif flags == pythoncom.DISPATCH_PROPERTYGET:
            assert not args and result
            return self.members[name]
        else:
            assert result and flags == pythoncom.DISPATCH_METHOD
            return self.members[name](*args)

    def InvokeTypes(self, dispid, lcid, flags, result_type, arg_types, *args):
        """The two component getters return the seven [out] arguments as a tuple."""
        name = self.names[dispid - 51]
        assert name in ("GetForceOrTranslationValues", "GetMomentOrRotationValues")
        assert lcid == 0 and flags == pythoncom.DISPATCH_METHOD
        assert result_type == (pythoncom.VT_VOID, 0)
        i4 = (pythoncom.VT_BYREF | pythoncom.VT_I4, 2)
        r8 = (pythoncom.VT_BYREF | pythoncom.VT_R8, 2)
        assert arg_types == (i4, i4, r8, i4, r8, i4, r8)
        assert args == (0, 0, 0.0, 0, 0.0, 0, 0.0)
        self.calls.append((name, args))
        return self.members[name](*args)


def _type_mismatch(*args):
    raise pythoncom.com_error(-2147352571, "DISP_E_TYPEMISMATCH", None, 0)


def _assert_null_dispatch(arg):
    assert arg.varianttype == pythoncom.VT_DISPATCH and arg.value is None


def _assert_faces(arg, expected):
    assert arg.varianttype == pythoncom.VT_ARRAY | pythoncom.VT_VARIANT
    assert all(face.varianttype == pythoncom.VT_DISPATCH for face in arg.value)
    assert [face.value for face in arg.value] == expected


def _return(value, code=0):
    def call(*args):
        assert args[-1].varianttype == pythoncom.VT_BYREF | pythoncom.VT_I4
        args[-1].value = code
        return value
    return call


def _fill(*values):
    def read(*args):
        assert len(values) == len(args)
        for arg, value in zip(args, values):
            arg.value = value
    return read


def _request(tmp_path):
    return dict(study_name="Beam", output_dir=str(tmp_path), material="6061-T6 (SS)",
                fixed_faces=["-x"], mesh_sizes_mm=[4.0, 2.0], yield_limit_mpa=240.0,
                loads=[dict(faces=["+x"], point_mm=[80, 10, 5], force_n=[0, 0, -100], torque_nm=[1, 0, 0])])


@pytest.mark.parametrize("fields", [
    {"study_name": "../bad"}, {"study_name": "CON"}, {"study_name": "A:B"},
    {"fixed_faces": []}, {"loads": []}, {"loads": [{}]}, {"material": "  "},
    {"mesh_sizes_mm": []}, {"mesh_sizes_mm": [2, 4]}, {"mesh_sizes_mm": [2, 2]},
    {"mesh_sizes_mm": [float("nan")]}, {"mesh_sizes_mm": [-1]},
    {"tolerance_ratio": 1}, {"tolerance_ratio": 0}, {"yield_limit_mpa": 0},
    {"loads": [dict(faces=["+z"], point_mm=[1, 2, 3], force_n=[0, 0, 0])]},
    {"loads": [dict(faces=["+z"], force_n=[0, 0, 1])]},
    {"loads": [dict(faces=["+z"], point_mm=[0, 0, 0], force_n=[1, 0, True])]},
    {"loads": [dict(faces=["+z"], point_mm=[0, 0, 0], torque_nm=[1, 2])]},
    {"loads": [dict(faces=["+z"], point_mm=[0, 0, 0], torque_nm=[1, 0, float("inf")])]},
    {"loads": [dict(faces=["+z"], point_mm=[0, 0, 0], force_n=[1, 2, 3], torque_nmm=[2, 0, 0])]},
])
def test_invalid_input_fails_before_com_or_file_creation(fields, tmp_path):
    with pytest.raises(SolidWorksError):
        sim.run_static_study(None, **{**_request(tmp_path), **fields})
    assert not list(tmp_path.iterdir())


def test_folder_reuse_refused(tmp_path):
    (tmp_path / "Beam").mkdir()
    with pytest.raises(SolidWorksError, match="already exists"):
        sim.run_static_study(None, **_request(tmp_path))


def test_addin_already_loaded_or_loaded_once(tmp_path):
    dll = tmp_path / "Simulation" / "cosworks.dll"
    dll.parent.mkdir()
    dll.touch()
    cw = Dispatch(VersionNumber="29.4.1")
    calls = []
    sw = SimpleNamespace(GetExecutablePath=lambda: str(tmp_path),
                         LoadAddIn=lambda path: calls.append(path) or 0,
                         GetAddInObject=lambda progid: Dispatch(CosmosWorks=cw) if calls else None)
    assert sim._connect(sw)[0] is cw
    assert sim.status(SimpleNamespace(_ensure=lambda: sw))["solver_verified"] is False
    assert calls == [str(dll)]


def test_missing_or_unlicensed_addin_keeps_diagnostic(tmp_path):
    sw = SimpleNamespace(GetExecutablePath=lambda: str(tmp_path), GetAddInObject=lambda _: None)
    with pytest.raises(SolidWorksError, match="cosworks.dll"):
        sim._connect(sw)
    dll = tmp_path / "Simulation" / "cosworks.dll"
    dll.parent.mkdir()
    dll.touch()
    sw.LoadAddIn = lambda _: 13
    with pytest.raises(SolidWorksError, match="load_code.*13.*license"):
        sim._connect(sw)

    def fail(_):
        raise pythoncom.com_error(-2147352567, "failed", (0, "SW", "라이선스 오류 678", None, 0, 0), None)

    sw.LoadAddIn = fail
    with pytest.raises(SolidWorksError, match="라이선스 오류 678"):
        sim._connect(sw)


def test_trimmed_faces_split_levels_and_indices():
    session = SolidWorksSession()
    faces = [(1, 0), (1, 1), (3, 1)]
    session._planar_faces_facing = lambda fs, direction: [(fs[0], fs[0][0])] if direction[2] > 0 else []
    session._off_face_mm = lambda face, point: abs(face[0] - point[2]) + abs(face[1] - point[0])
    assert sim._face_indices(session, faces, ["+z", "#0"]) == [2, 0]
    assert sim._face_indices(session, faces, [[1, 0, 1]]) == [1]
    assert sim._face_indices(session, faces, [dict(face="+z", point_mm=[0, 0, 1])]) == [0]
    for selectors in (["+z:inner"], ["-z"], [[0, 0, 5]], ["#3"], ["#2", "+z"], [{}],
                      [dict(face="+z:outer", point_mm=[0, 0, 1])]):
        with pytest.raises(SolidWorksError):
            sim._face_indices(session, faces, selectors)


def test_invalid_extrema_or_api_errors_are_never_a_result():
    for arr in (None, [], [1, 0, 2], [0, 1, 2, 3], [1, 4, 2, 3], [1, 0, 2, 0], [1, 1, 2, float("nan")]):
        with pytest.raises(SolidWorksError):
            sim._extrema(arr, "stress", 4)
    with pytest.raises(SolidWorksError, match="GetMinMaxStress.*99"):
        sim._results(Dispatch(GetMinMaxStress=_return([1, 0, 2, 3], 99)), None, 275e6)


def _study():
    def read_property(units, key, dependent):
        assert units == 0 and dependent.varianttype == pythoncom.VT_BYREF | pythoncom.VT_BOOL
        dependent.value = False
        return {"EX": 69e9, "NUXY": 0.33, "SIGYLD": 275e6}[key]

    material = Dispatch(MaterialName="6061-T6 (SS)", GetPropertyByName2=read_property)
    body = Dispatch(SetLibraryMaterial=lambda *args: True, GetSolidBodyMaterial=lambda: material)
    component = Dispatch(SolidBodyCount=1, GetSolidBodyAt=_return(body))
    solid = Dispatch(ComponentCount=1, GetComponentAt=_return(component))
    remote = Dispatch(AllowDistributedCoupling=1, RemoteLoadBeginEdit=lambda: None,
                      RemoteLoadEndEdit=lambda: 0, SetForceOrTranslationValuesEx=lambda *a: None,
                      SetMomentOrRotationValuesEx=lambda *a: None, LocationUnit=0, ForceOrTranslationUnit=0,
                      MomentOrRotationUnit=0, GetLocationValues=_fill(80, 10, 5),
                      GetForceOrTranslationValues=_type_mismatch,
                      GetMomentOrRotationValues=_type_mismatch)
    loads = Dispatch(Count=2, AddRestraint=_return(Dispatch()), AddRemoteLoad=_return(remote))
    mesh = Dispatch(MeshState=1, NodeCount=799, ElementCount=400)

    def create_mesh(units, size, tolerance):
        assert units == 0
        assert tolerance == pytest.approx(size * 0.05)
        # CreateMesh accepts mm, but the properties are returned in metres.
        mesh.members.update(ElementSize=size / 1000, Tolerance=tolerance / 1000)
        return 0

    plot = Dispatch(ActivatePlot=lambda: 0)
    results = Dispatch(GetMinMaxStress=_return([5, 0.3, 42, 37.2]), GetMinMaxDisplacement=_return([5, 0, 21, .12]),
                       GetReactionForcesAndMoments=_return([
                           10, 3, -4, 40, 40.31, 1, 2, 3, 3.74,
                           11, -3, 4, 60, 60.21, 4, 5, 6, 8.77]),
                       CreatePlot=_return(plot))
    study = Dispatch(Mesh=mesh, AnalysisType=0, SolidManager=solid, LoadsAndRestraintsManager=loads,
                     StaticStudyOptions=Dispatch(), CreateMesh=create_mesh, RunAnalysis=lambda: 0, Results=results)
    manager = Dispatch(StudyCount=0)

    def new_study(name, analysis, suboption, error):
        assert analysis == suboption == 0
        manager.members["StudyCount"] += 1
        study.members["Name"] = name
        error.value = 0
        return study

    manager.members.update(CreateNewStudy3=new_study)
    cw = Dispatch(ActiveDoc=Dispatch(StudyManager=manager), VersionNumber="29.4.1")
    return SimpleNamespace(**locals())


class TestSession:
    __test__ = False

    def __init__(self, path, fake):
        self.path = path
        self.path.write_bytes(b"original")
        self._model = self.original = SimpleNamespace(GetPathName=lambda: str(path), SaveAs3=self.copy)
        self._sw = SimpleNamespace(GetExecutablePath=lambda: str(path.parent),
                                   GetAddInObject=lambda _: Dispatch(CosmosWorks=fake.cw))
        self.closed = []
        self.saved = []
        self._mod = SimpleNamespace(IFace2=None)
        self._face_index = SolidWorksSession._face_index
        self._parse_face_selector = SolidWorksSession()._parse_face_selector

    def copy(self, path, version, options):
        assert version == 0 and options == 3
        Path(path).write_bytes(b"copy")
        return 0

    def open_part(self, path):
        self._model = SimpleNamespace(GetPathName=lambda: path, ClearSelection2=lambda x: None, SaveAs3=self.copy)

    def _require_part(self):
        return self._model

    def _require_model(self):
        return self._model

    def _guard_document_limit(self, path):
        pass

    def _open_documents(self):
        return [self.original]

    def _part_bodies(self):
        return [SimpleNamespace(Name=name) for name in self.body_names]

    def _solid_body(self):
        return self._part_bodies()[0]

    _bodies_by_name = SolidWorksSession._bodies_by_name

    body_names = ("solid",)

    def _body_faces(self, body):
        return ["left", "right"]

    def _face_entry(self, index, face):
        return {"index": index, "face": face}

    def _planar_faces_facing(self, faces, target):
        return [(faces[0], 0)] if (faces[0] == "right") == (target[0] > 0) else []

    def _close_window_of(self, path):
        self.closed.append(path)

    def save_part(self, path):
        self.saved.append(path)

    def screenshot(self, path):
        Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + Path(path).name.encode())


def tmp_path_of(session):
    return session.path.parent


@pytest.fixture
def case(tmp_path, monkeypatch):
    fake = _study()
    session = TestSession(tmp_path / "source.SLDPRT", fake)
    session.original.ClearSelection2 = lambda x: None
    monkeypatch.setattr(sim.binding, "wrap", lambda obj, cls: obj)
    monkeypatch.setattr(sim, "_work_folder", lambda name: tmp_path / "work" / name)
    monkeypatch.setattr(sim, "_workspace_path", lambda original, digest: tmp_path / "ws" / f"{digest[:12]}.SLDPRT")
    monkeypatch.setattr(sim, "_workspace", [None])
    library = tmp_path / "alloy.sldmat"
    library.touch()
    return session, fake, {**_request(tmp_path), "database": str(library)}


def test_two_body_part_gets_body_materials_and_per_body_safety(case, monkeypatch):
    session, fake, request = case
    session.body_names = ("frame", "bar")
    faces_of, facing = session._body_faces, session._planar_faces_facing
    session._body_faces = lambda body: ["bar face"] if body.Name == "bar" else faces_of(body)
    session._planar_faces_facing = lambda faces, t: [] if faces == ["bar face"] else facing(faces, t)
    names = iter(["frame", "bar"] * 4)
    fake.component.members.update(SolidBodyCount=2, GetSolidBodyAt=lambda i, error: (
        setattr(error, "value", 0) or Dispatch(SolidBodyName=f"Solid Body ({next(names)})", **fake.body.members)))
    monkeypatch.setattr(sim, "_dispatch_array", lambda items: list(items))
    monkeypatch.setattr(sim.contacts, "face_record", lambda session, face: None)
    fake.results.members["GetStressForEntities2"] = lambda *a: (setattr(a[-1], "value", 0) or (
        [3, 300.0, 4, 120.0] if a[-3] == ["bar face"] else [1, 30.0, 2, 37.2]))
    with pytest.raises(SolidWorksError, match="Give body_materials"):
        sim.run_static_study(session, **{**request, "study_name": "Two0"})
    with pytest.raises(SolidWorksError, match="'rod'"):
        sim.run_static_study(session, **{**request, "study_name": "Two1", "body_materials": {"rod": "x"}})
    result = sim.run_static_study(session, **{**request, "study_name": "Two", "yield_limit_mpa": None,
                                              "body_materials": {"bar": "6061-T6 (SS)"}})
    run = result["studies"][0]
    assert [b["body"] for b in run["bodies"]] == ["frame", "bar"]
    assert [b["max_von_mises_mpa"] for b in run["bodies"]] == [37.2, 300.0]
    assert run["governing_body"] == "bar" and run["min_factor_of_safety"] == pytest.approx(275 / 300)
    assert run["contact"].startswith("global default")


def test_node_value_layout():
    assert sim._node_values([7.0, 1.5, 9.0, 2.5]) == [1.5, 2.5]
    with pytest.raises(SolidWorksError, match="layout"):
        sim._node_values([1.5, 2.5, 3.5])


def test_full_two_mesh_workflow_and_component_units(case):
    session, fake, request = case
    result = sim.run_static_study(session, **request)
    assert result["ok"] and result["simulation"]["version"] == "29.4.1"
    assert [r["study"] for r in result["studies"]] == ["Beam_M01", "Beam_M02"]
    assert [r["mesh"]["size_mm"] for r in result["studies"]] == [4.0, 2.0]
    assert [r["mesh"]["tolerance_mm"] for r in result["studies"]] == pytest.approx([0.2, 0.1])
    work = tmp_path_of(session) / "work" / "Beam"
    assert len(session.saved) == 2 and session.closed == [result["workspace"]["path"]]
    assert result["workspace"]["reused"] is False and sim._workspace[0]["path"] == result["workspace"]["path"]
    assert result["solved_in"] == str(work) and not work.exists()
    assert Path(result["analysis_part"]).is_file() and Path(result["summary_json"]).parent.name == "Beam"
    assert session._model is session.original and session.path.read_bytes() == b"original"
    assert json.loads(Path(result["summary_json"]).read_text(encoding="utf-8")) == result
    with Path(result["summary_csv"]).open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert rows[0]["max_von_mises_mpa_delta_pct"] == ""
    assert float(rows[1]["max_von_mises_mpa_delta_pct"]) == 0
    assert result["studies"][0]["min_factor_of_safety"] == pytest.approx(240 / 37.2)
    assert result["studies"][0]["fos_basis"] == "user_yield"
    assert "yield / Simulation max von Mises" in result["studies"][0]["fos_method"]
    assert result["studies"][0]["library_properties"]["yield_pa"] == 275e6
    assert result["studies"][0]["yield_limit_mpa"] == 240.0
    library = sim._results(fake.results, None, 275e6)
    assert library["min_factor_of_safety"] == pytest.approx(275 / 37.2)
    assert library["fos_basis"] == "library_yield" and library["yield_limit_mpa"] is None
    assert ("SetMomentOrRotationValuesEx", (1, 1, 1, 0, 0, 0, 0)) in fake.remote.calls
    assert ("SetForceOrTranslationValuesEx", (1, 0, 0, 0, 0, 1, -100)) in fake.remote.calls
    assert fake.remote.members["ConnectionType"] == 1 and fake.remote.members["MomentUnit"] == 0
    assert ("SetLibraryMaterial", (request["database"], request["material"])) in fake.body.calls
    assert len([1 for name, _ in fake.study.calls if name == "RunAnalysis"]) == 2
    for name, a in fake.loads.calls:
        if name == "AddRestraint":
            assert a[0] == 0
            _assert_faces(a[1], ["left"])
            _assert_null_dispatch(a[2])
        elif name == "AddRemoteLoad":
            assert a[0] == 0 and a[2:-1] == (0, 80, 10, 5)
            _assert_faces(a[1], ["right"])
    args = {name: a[:-1] for name, a in fake.results.calls}
    for method, prefix, unit in (("GetMinMaxStress", (9, 0, 1), 3),
                                 ("GetMinMaxDisplacement", (3, 1), 0),
                                 ("GetReactionForcesAndMoments", (1,), 0)):
        assert args[method][:-2] == prefix and args[method][-1] == unit
        _assert_null_dispatch(args[method][-2])
    assert [a[:-1] for name, a in fake.results.calls if name == "CreatePlot"] == [
        (2, 9, 3, False), (1, 3, 0, False)]
    assert result["studies"][0]["plots"] == {}, "plots='last' draws the finest mesh only"
    assert len(result["studies"][1]["plots"]) == 2
    assert all(Path(p).is_file() for p in result["studies"][1]["plots"].values())
    for row in result["studies"]:
        assert row["applied_force_n"] == [0, 0, -100]
        readback = row["selection"]["loads"][0]["readback"]
        assert readback["point_mm"] == [80, 10, 5]
        for key in ("force_n", "torque_nm"):
            assert readback[key]["requested"] == request["loads"][0][key]
            assert readback[key]["readback"] is None
            assert "DISP_E_TYPEMISMATCH" in readback[key]["readback_error"]
    # by default only the first mesh pays for the reaction check
    assert [row["reaction_force_n"] for row in result["studies"]] == [[0, 0, 100], None]


def test_typed_component_readback_when_supported(case):
    session, fake, request = case
    fake.remote.members.update(GetForceOrTranslationValues=lambda *a: (1, 0, 9, 0, 8, 1, -100),
                               GetMomentOrRotationValues=lambda *a: (1, 1, 1, 0, 0, 0, 0))
    result = sim.run_static_study(session, **request)
    for row in result["studies"]:
        readback = row["selection"]["loads"][0]["readback"]
        assert readback["force_n"] == [0, 0, -100]
        assert readback["torque_nm"] == [1, 0, 0]


@pytest.mark.parametrize("force, reaction, accepted", [
    ([0, 0, -100], [1.09, 0, 99], True),
    ([0, 0, -100], [1.11, 0, 100], False),
    ([0, 0, 0], [0, 0.02, 0], True),
    ([0, 0, 0], [0, 0.11, 0], False),
])
def test_reaction_tolerance_with_unavailable_getters(case, force, reaction, accepted):
    session, fake, request = case
    request["loads"][0]["force_n"] = force
    fake.results.members["GetReactionForcesAndMoments"] = _return([2, *reaction, 0, 0, 0, 0, 0])
    request["check_reaction"] = "all"
    if accepted:
        result = sim.run_static_study(session, **request)
        assert all(row["reaction_force_n"] == reaction for row in result["studies"])
    else:
        with pytest.raises(SolidWorksError, match="Fixture reaction.*does not balance"):
            sim.run_static_study(session, **request)
        assert not session.saved and session._model is session.original


@pytest.mark.parametrize("target,method,value,match", [
    ("mesh", "ElementCount", 0, "No current mesh"),
    ("mesh", "NodeCount", 0, "No current mesh"),
    ("mesh", "MeshState", 2, "No current mesh"),
    ("study", "CreateMesh", lambda *a: 3, "CreateMesh.*3"),
    ("study", "AnalysisType", 1, "static study"),
    ("manager", "CreateNewStudy3", _return(None, 2), "CreateNewStudy3.*2"),
    ("solid", "ComponentCount", 0, "one Simulation component"),
    ("component", "SolidBodyCount", 2, "2 solid bodies. Give body_materials"),
    ("body", "SetLibraryMaterial", lambda *a: False, "SetLibraryMaterial.*False"),
    ("body", "SetLibraryMaterial", lambda *a: 1, "SetLibraryMaterial"),
    ("material", "MaterialName", "wrong", "wrong"),
    ("material", "GetPropertyByName2", lambda *args: 0, "EX"),
    ("material", "GetPropertyByName2", lambda *args: 10, "Poisson"),
    ("loads", "AddRestraint", _return(None, 6), "AddRestraint.*6"),
    ("loads", "AddRemoteLoad", _return(None, 7), "AddRemoteLoad.*7"),
    ("loads", "Count", 1, "fixture/load count"),
    ("remote", "AllowDistributedCoupling", 0, "distributed coupling"),
    ("remote", "GetLocationValues", _fill(0, 0, 0), "point read back"),
    ("remote", "RemoteLoadEndEdit", lambda: 11, "RemoteLoadEndEdit.*11"),
    ("remote", "MomentOrRotationUnit", 2, "MomentOrRotationUnit"),
    ("remote", "GetMomentOrRotationValues", lambda *a: (0, 0, 0, 0, 0, 0, 0), "read back"),
    ("remote", "GetForceOrTranslationValues", lambda *a: (1, 0, 0, 0, 0, 1, 100), "read back"),
])
def test_solver_never_runs_after_preflight_failure(case, target, method, value, match):
    session, fake, request = case
    getattr(fake, target).members[method] = value
    with pytest.raises(SolidWorksError, match=match):
        sim.run_static_study(session, **request)
    assert not any(name == "RunAnalysis" for name, args in fake.study.calls)
    assert session._model is session.original and session.closed and not session.saved


@pytest.mark.parametrize("target,method,value,match", [
    ("study", "RunAnalysis", lambda: 22, "swsRunAnalysisErrorAuthorizationFailed"),
    ("study", "RunAnalysis", lambda: 24, "RunAnalysis.*24"),
    ("results", "GetMinMaxStress", _return([1, 0, 2, 90], 4), "GetMinMaxStress.*4"),
    ("results", "GetMinMaxDisplacement", _return([1, 0, 2, 0]), "Invalid URES"),
    ("results", "GetMinMaxStress", _return([1, 0, 2, 0]), "Invalid von Mises"),
    ("results", "GetReactionForcesAndMoments", _return([], 7), "GetReactionForcesAndMoments.*7"),
    ("results", "GetReactionForcesAndMoments", _return([1, 0, 0, 100]), "reaction array length 4"),
    ("results", "GetReactionForcesAndMoments", _return([1, 0, 0, -100, 100, 0, 0, 0, 0]), "does not balance"),
    ("plot", "ActivatePlot", lambda: 16, "ActivatePlot.*16"),
])
def test_solver_and_plot_failures_preserve_diagnostic(case, target, method, value, match):
    session, fake, request = case
    getattr(fake, target).members[method] = value
    with pytest.raises(SolidWorksError, match=match):
        sim.run_static_study(session, **{**request, "plots": "all"})
    path = Path(request["output_dir"]) / request["study_name"] / "summary.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    assert not report["ok"] and "error" in report and not report["studies"]


def test_bad_second_mesh_keeps_first_results(case):
    session, fake, request = case
    codes = iter([0, 24])
    fake.study.members["RunAnalysis"] = lambda: next(codes)
    with pytest.raises(SolidWorksError, match="M02.*24"):
        sim.run_static_study(session, **request)
    path = Path(request["output_dir"]) / request["study_name"] / "summary.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    assert not report["ok"] and len(report["studies"]) == 1
    assert len(session.saved) == 1


def test_solver_authorization_error_survives_cleanup_failure(case):
    session, fake, request = case
    fake.study.members["RunAnalysis"] = lambda: 22

    def lost_com(*args):
        raise RuntimeError("connection lost")

    session._close_window_of = lost_com
    session._require_model = lost_com
    with pytest.raises(SolidWorksError, match="AuthorizationFailed.*close analysis document.*reactivate source"):
        sim.run_static_study(session, **request)
    path = Path(request["output_dir"]) / request["study_name"] / "summary.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    assert not report["ok"] and report["failed_operation"] == "Beam_M01: RunAnalysis"
    assert "error code 22" in report["error"] and "connection lost" in report["error"]
    assert session._model is session.original


def test_failed_cleanup_does_not_report_success(case):
    session, _, request = case

    def failed_close(*args):
        raise RuntimeError("still open")

    session._close_window_of = failed_close
    with pytest.raises(SolidWorksError, match="close analysis document: still open"):
        sim.run_static_study(session, **request)
    path = Path(request["output_dir"]) / request["study_name"] / "summary.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    assert not report["ok"] and len(report["studies"]) == 2
    assert session._model is session.original


def test_reject_multiply_loaded_or_clamped_faces_before_copy(case):
    session, _, request = case
    request["loads"][0]["faces"] = ["#0"]
    with pytest.raises(SolidWorksError, match="fixed or loaded"):
        sim.run_static_study(session, **request)
    assert not session.closed and not session.saved


@pytest.mark.parametrize("solver_pid, pid, note, frees, expected", [
    (None, 100, None, False, []),                      # first study of the session
    (100, 100, None, False, ["simulation_used"]),     # same SolidWorks already solved
    (100, 200, None, False, []),                      # SolidWorks restarted since
    (None, None, None, False, []),                    # pid unknown: never assumed used
    (None, 100, "low", True, ["memory"]),
    (100, 100, "low", True, ["simulation_used", "memory"]),
])
def test_restart_reasons(solver_pid, pid, note, frees, expected):
    assert sim._restart_reasons(solver_pid, pid, note, frees) == expected


@pytest.mark.parametrize("solver_pid, pid, loaded, expected", [
    (None, 100, True, ["simulation_used"]),   # server restarted, add-in already up
    (None, 100, False, []),                   # fresh SolidWorks
    (200, 100, True, ["simulation_used"]),    # another SolidWorks ran it, this one has it loaded
    (None, None, True, []),                   # pid unknown
])
def test_restart_when_addin_loaded_by_unknown_history(solver_pid, pid, loaded, expected):
    assert sim._restart_reasons(solver_pid, pid, None, False, loaded) == expected


def test_low_commit_held_elsewhere_refuses_before_solver():
    with pytest.raises(SolidWorksError, match="Not starting the Simulation solver"):
        sim._restart_reasons(None, 100, "Memory is nearly used up", False)


def test_second_study_in_same_solidworks_restarts_first(case, monkeypatch):
    session, fake, request = case
    session.pid = 4242
    session.memory_reading = lambda: (None, False)
    calls = []
    session._sw.ActivateDoc3 = lambda *a: calls.append(("activate", a[0]))
    session.original.GetTitle = lambda: "source.SLDPRT"

    def restart(discard):
        calls.append(("restart", discard))
        session.pid = 4243
        return {"memory_before": {}, "memory_after": {}, "reopened": [str(session.path)]}
    session.restart_solidworks = restart
    monkeypatch.setattr(sim, "_solver_pid", [4242])
    result = sim.run_static_study(session, **request)
    assert calls == [("activate", "source.SLDPRT"), ("restart", False)]
    assert result["ok"] and result["restarted_solidworks"]["reasons"] == ["simulation_used"]
    assert sim._solver_pid[0] == 4243


# --- bolts -----------------------------------------------------------------

_SCREW = {"head_hole": "#6", "thread": "#143", "preload_n": 0}


@pytest.mark.parametrize("bolts,contact,match", [
    ([_SCREW], "bonded", "no_penetration"),
    ([_SCREW], "glued", "contact is one of"),
    ([], "no_penetration", "nonempty"),
    ([{"head_hole": "#6", "thread": "#143"}], "no_penetration", "preload_n"),
    ([{**_SCREW, "torque_nm": 10}], "no_penetration", "preload_n"),
    ([{**_SCREW, "preload_n": -1}], "no_penetration", "0 or more"),
    ([{**_SCREW, "coupling": "glue"}], "no_penetration", "coupling"),
    ([{**_SCREW, "poisson": 0.5}], "no_penetration", "poisson"),
])
def test_bolt_input_is_checked_before_com(bolts, contact, match, tmp_path):
    with pytest.raises(SolidWorksError, match=match):
        sim.run_static_study(None, **{**_request(tmp_path), "bolts": bolts, "contact": contact})
    assert not list(tmp_path.iterdir())


def test_bolt_defaults():
    row, = sim._validate_bolts([_SCREW], "no_penetration")
    assert row["young_gpa"] == 210 and row["poisson"] == 0.28 and row["coupling"] == "distributed"
    assert row["head_diameter_mm"] is None and row["shank_diameter_mm"] is None
    assert sim._validate_bolts(None, "bonded") == []


def _bolt_session(head, thread, edges):
    session = SimpleNamespace()
    entries = {0: {"cylinder": head, "center_mm": head["point_mm"]},
               1: {"cylinder": thread, "center_mm": thread["point_mm"]}}
    session._face_entry = lambda i, face: entries[i]
    return session, edges


def test_bolt_head_sits_on_the_hole_end_away_from_the_thread(monkeypatch):
    head = {"axis": [1, 0, 0], "point_mm": [5, 0, 0], "radius_mm": 3.2}
    thread = {"axis": [-1, 0, 0], "point_mm": [-10, 0, 0], "radius_mm": 2.5}
    edges = [("near", [0.5, 0, 0], 3.2), ("far", [9.5, 0, 0], 3.2), ("chamfer", [9.5, 0, 0], 3.6)]
    session, _ = _bolt_session(head, thread, edges)
    monkeypatch.setattr(sim, "_circle_edges", lambda s, face: edges)
    info, edge = sim._bolt_geometry(session, ["h", "t"], 0, 1)
    assert edge == "far" and info["head_edge_center_mm"] == [9.5, 0, 0]
    for bad, match in (({**thread, "point_mm": [-10, 0.5, 0]}, "off axis"),
                       ({**thread, "axis": [0, 1, 0]}, "not parallel"),
                       ({**thread, "radius_mm": 3.2}, "wider")):
        session, _ = _bolt_session(head, bad, edges)
        with pytest.raises(SolidWorksError, match=match):
            sim._bolt_geometry(session, ["h", "t"], 0, 1)


def test_bolt_connector_settings_are_read_back(monkeypatch):
    monkeypatch.setattr(sim, "_bolt_geometry", lambda s, f, h, t: ({}, "edge"))
    added = []
    connector = Dispatch(BoltConnectorBeginEdit=lambda: None, BoltConnectorEndEdit=lambda: 0,
                         AllowDistributedCoupling=True, HeadDiameterValue=9.6, BoltShankDiameterValue=6.4)
    manager = Dispatch(AddBoltConnector=lambda kind, head, thread, error: (
        added.append((kind, [v.value for v in head.value], [v.value for v in thread.value]))
        or setattr(error, "value", 0) or connector))
    bolt = {**sim._validate_bolts([{**_SCREW, "preload_n": 5000, "head_diameter_mm": 10}], "no_penetration")[0],
            "head_index": 0, "thread_index": 1}
    row = sim._bolt(None, manager, ["hole", "tapped"], bolt)
    assert added == [(sim.SCREW, ["edge"], ["tapped"])]
    assert row["head_diameter_mm"] == 10 and row["shank_diameter_mm"] == 6.4 and row["preload_n"] == 5000
    assert connector.members["YoungModulus"] == 210e9 and connector.members["ConnectionType"] == sim.DISTRIBUTED
    # a setting SolidWorks did not keep stops the study before the solver
    original_put = sim._put
    monkeypatch.setattr(sim, "_put", lambda o, p, v: original_put(o, p, 1.0 if p == "PreLoadForceValue" else v))
    with pytest.raises(SolidWorksError, match="PreLoadForceValue read back"):
        sim._bolt(None, manager, ["hole", "tapped"], bolt)
    # an edit SolidWorks refuses is reported with its code
    monkeypatch.setattr(sim, "_put", original_put)
    connector.members["BoltConnectorEndEdit"] = lambda: 25
    with pytest.raises(SolidWorksError, match="BoltConnectorEndEdit.*25"):
        sim._bolt(None, manager, ["hole", "tapped"], bolt)


def test_multi_body_face_indices_do_not_follow_solidworks_body_order(case):
    """SolidWorks listed a part's two bodies in either order after SaveAs; '#k' must not change."""
    session, _, _ = case
    session._body_faces = lambda body: [body.Name + str(i) for i in range(2)]
    session.body_names = ("frame", "bar")
    first = sim._all_faces(session)
    session.body_names = ("bar", "frame")
    assert sim._all_faces(session) == first == ["bar0", "bar1", "frame0", "frame1"]


def test_bolt_friction_needs_bolts_and_a_sane_value(tmp_path):
    for extra in ({"bolt_friction": 0.2}, {"bolt_friction": 0, "bolts": [_SCREW], "contact": "no_penetration"},
                  {"bolt_friction": 1.5, "bolts": [_SCREW], "contact": "no_penetration"}):
        with pytest.raises(SolidWorksError, match="bolt_friction"):
            sim.run_static_study(None, **{**_request(tmp_path), **extra})



# --- solver and local mesh controls ------------------------------------------

@pytest.mark.parametrize("extra,match", [
    ({"solver": "abaqus"}, "solver is one of"),
    ({"mesh_controls": []}, "nonempty"),
    ({"mesh_controls": [{"faces": ["#1"]}]}, "size_mm"),
    ({"mesh_controls": [{"faces": ["#1"], "size_mm": [1, 1, 1]}]}, "one size per"),
    ({"mesh_controls": [{"faces": ["#1"], "size_mm": 5}]}, "must not exceed"),
    ({"mesh_controls": [{"faces": ["#1"], "size_mm": 1, "ratio": 0.5}]}, "ratio"),
    ({"mesh_controls": [{"faces": ["#1"], "size_mm": 1, "layers": 2}]}, "faces and size_mm"),
])
def test_solver_and_mesh_control_input_is_checked_before_com(extra, match, tmp_path):
    with pytest.raises(SolidWorksError, match=match):
        sim.run_static_study(None, **{**_request(tmp_path), **extra})
    assert not list(tmp_path.iterdir())


def test_mesh_control_sizes_follow_the_mesh_sizes():
    one, two = sim._validate_mesh_controls([{"faces": ["#1"], "size_mm": 1.5},
                                            {"faces": ["#2"], "size_mm": [2, 1], "ratio": 2}], [4.0, 2.0])
    assert one["size_mm"] == [1.5, 1.5] and one["ratio"] == 1.5
    assert two["size_mm"] == [2.0, 1.0] and two["ratio"] == 2


def test_mesh_controls_are_applied_and_read_back():
    made = []

    def apply(faces, error):
        error.value = 0
        control = Dispatch(MeshControlBeginEdit=lambda: None, MeshControlEndEdit=lambda: 0, Name=f"Control-{len(made)}",
                           EntityCount=len(faces.value))
        made.append(control)
        return control

    study = Dispatch(Mesh=Dispatch(ApplyMeshControl=apply))
    controls = [{"face_indices": [0, 2], "size_mm": [2.0, 1.0], "ratio": 1.5}]
    rows = sim._mesh_controls(study, ["a", "b", "c"], controls, 1)
    assert rows == [{"name": "Control-0", "face_indices": [0, 2], "size_mm": 1.0, "ratio": 1.5}]
    assert made[0].members["ElementSize"] == 1.0 and made[0].members["Units"] == sim.MM
    made.clear()
    study.members["Mesh"].members["ApplyMeshControl"] = lambda faces, error: (
        apply(faces, error), made[-1].members.update(EntityCount=1))[0]
    with pytest.raises(SolidWorksError, match="Mesh control read back"):
        sim._mesh_controls(study, ["a", "b", "c"], controls, 0)


def test_solver_choice_is_set_and_reported(case):
    session, fake, request = case
    result = sim.run_static_study(session, **{**request, "study_name": "Ffe", "solver": "ffeplus"})
    assert all(run["solver"] == "ffeplus" for run in result["studies"])
    assert fake.study.members["StaticStudyOptions"].members["SolverType"] == sim.SOLVERS["ffeplus"]



# --- speed: reaction check, reused analysis document ---------------------------

def test_reaction_check_choice(case, tmp_path):
    session, fake, request = case
    with pytest.raises(SolidWorksError, match="check_reaction"):
        sim.run_static_study(session, **{**request, "study_name": "Bad", "check_reaction": "some"})
    result = sim.run_static_study(session, **{**request, "study_name": "None", "check_reaction": "none"})
    assert [row["reaction_force_n"] for row in result["studies"]] == [None, None]
    assert not any(name == "GetReactionForcesAndMoments" for name, _ in fake.results.calls)


def test_second_call_on_an_unchanged_part_reuses_the_analysis_document(case, monkeypatch):
    session, fake, request = case
    session.pid = 7
    monkeypatch.setattr(sim, "_solver_pid", [None])
    asked = []
    monkeypatch.setattr(sim, "_fresh_solidworks", lambda s, original, reuse=False: asked.append(reuse))
    manager = fake.cw.members["ActiveDoc"].members["StudyManager"]
    deleted = []
    manager.members.update(GetStudy=lambda i: Dispatch(Name=f"old{i}"),
                           DeleteStudy=lambda name: deleted.append(name) or manager.members.update(StudyCount=0))
    first = sim.run_static_study(session, **{**request, "study_name": "A"})
    assert first["workspace"]["reused"] is False and Path(first["analysis_part"]).is_file()
    second = sim.run_static_study(session, **{**request, "study_name": "B"})
    assert asked == [False, True] and second["workspace"] == {"path": first["workspace"]["path"], "reused": True}
    assert deleted and Path(second["analysis_part"]).is_file()
    # a changed source file gets a fresh analysis document
    session.path.write_bytes(b"changed")
    third = sim.run_static_study(session, **{**request, "study_name": "C"})
    assert asked[-1] is False and third["workspace"]["path"] != first["workspace"]["path"]


def test_surface_is_read_in_groups_and_the_peak_found_by_halving(monkeypatch):
    stress = {"a": [1, 5.0, 2, 6.0], "b": [3, 7.0, 9, 8.0], "c": [4, 1.0], "d": [6, 2.0], "sliver": None}
    calls = []

    def read(*args):
        calls.append(args[-3])
        args[-1].value = 7 if "sliver" in args[-3] else 0
        return None if "sliver" in args[-3] else [v for face in args[-3] for v in stress[face]]

    results = Dispatch(GetStressForEntities2=read)
    monkeypatch.setattr(sim, "_dispatch_array", lambda faces: list(faces))
    faces = ["a", "b", "c", "sliver", "d"]
    groups, unread = sim._read_surface(results, faces, ["x", "x", "x", "x", "y"], [{0}])
    assert unread == ["#3"]
    assert [(g["faces"], g["body"], g["singular"]) for g in groups] == [
        ([0], "x", True), ([1, 2, 3], "x", False), ([4], "y", False)]
    assert sim._peak_face(results, faces, groups, 9) == {"node": 9, "faces": ["#1"]}
    assert sim._peak_face(results, faces, groups, 42)["faces"] == []
    with pytest.raises(SolidWorksError, match="left no stress"):
        sim._loads_arrived(groups, [{"faces": ["+x"], "face_indices": [4]}], 1e9)
