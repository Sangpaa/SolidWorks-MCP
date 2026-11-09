"""Early-binding plumbing for the SolidWorks COM API.

Why this exists: GetActiveObject returns a dispatch whose GetTypeInfo() fails on
this SolidWorks build, so EnsureDispatch/CastTo cannot infer the type. Pure late
binding then breaks for model-level objects -- e.g. IModelDoc2.FirstFeature
raises DISP_E_MEMBERNOTFOUND because the object's default dispinterface does not
expose that name, even though the dispid is valid.

Fix: generate the makepy wrappers from the installed typelib once, then wrap raw
dispatches in the generated interface classes. Early-bound calls go through
InvokeTypes(dispid, ...) and bypass name resolution entirely.

All functions here must be called on the thread that owns the COM apartment
(see com_worker.ComWorker).
"""

import os

import pythoncom
import win32com.client
from win32com.client import gencache

from .errors import SolidWorksError

# SolidWorks main typelib (sldworks.tlb). Its major version equals the major
# revision of the release (2026 = 34, 2025 = 33, ...), so connect() reads it from
# the running instance instead of pinning one release.
_SLDWORKS_TLB_GUID = "{83A33D31-27C5-11CE-BFD4-00400513BB57}"
_SLDWORKS_TLB_LCID = 0

_mod = None


def module():
    """Return the generated sldworks wrapper module (ISldWorks, IModelDoc2, ...)
    for the SolidWorks that connect() attached to."""
    if _mod is None:
        raise SolidWorksError("Not connected to SolidWorks yet; call connect() first.")
    return _mod


def _typelib_major(revision):
    """Typelib major version for a SolidWorks revision string ("34.3.0" -> 34)."""
    head = str(revision).split(".")[0]
    if not head.isdigit():
        raise SolidWorksError(f"Unexpected SolidWorks revision number: {revision!r}.")
    return int(head)


def _load_module(revision):
    major = _typelib_major(revision)
    try:
        mod = gencache.EnsureModule(_SLDWORKS_TLB_GUID, _SLDWORKS_TLB_LCID, major, 0)
    except pythoncom.com_error as exc:
        raise SolidWorksError(
            f"SolidWorks {revision} is running, but its type library (version {major}) is not "
            f"registered. Repair the SolidWorks installation. (COM error: {exc})"
        )
    if mod is None:
        raise SolidWorksError(
            f"Could not load or generate the SolidWorks type library wrappers (version {major}). "
            "Is SolidWorks installed correctly?"
        )
    _speed_up_returns(mod)
    return mod


def _speed_up_returns(mod):
    """Make the generated wrappers wrap returned objects without extra round trips.

    The generated methods pass every returned object to win32com's Dispatch.
    Without a result CLSID (methods typed as plain IDispatch, e.g.
    IModelDoc2.FirstFeature, IFeature.GetNextFeature) it asks the object for
    its type info twice. SolidWorks fails both calls ('Invalid index') and
    wraps the object late-bound with no type info. Each failed call is a
    cross-process round trip: about 10 ms per returned object outside
    CommandInProgress (measured on SOLIDWORKS 2021), several times the cost of
    the call itself.

    The replacement gives the same result without asking: a typed result goes
    straight to its generated class, an untyped one to a dumb late-bound
    dispatch, which is what win32com produced anyway once type info failed.
    """
    from win32com.client import dynamic

    classes = getattr(mod, "CLSIDToClassMap", None)
    if classes is None:
        return  # not a makepy module (a stand-in in tests): leave it alone
    slow = win32com.client.Dispatch

    def fast_dispatch(dispatch, userName=None, resultCLSID=None, typeinfo=None,
                      clsctx=pythoncom.CLSCTX_SERVER):
        if not isinstance(dispatch, _PyIDispatch):
            return slow(dispatch, userName, resultCLSID, typeinfo, clsctx)
        if resultCLSID is not None:
            klass = classes.get(str(resultCLSID))
            if klass is not None:
                return _bare(dispatch, klass) if _no_qi(klass) else klass(dispatch)
            return slow(dispatch, userName, resultCLSID, typeinfo, clsctx)
        return dynamic.DumbDispatch(dispatch, userName)

    mod.Dispatch = fast_dispatch

    # Properties (component.Transform2) and methods that return arrays
    # (body.GetFaces()) wrap their results through DispatchBaseClass.
    # _get_good_object_, which calls win32com's own Dispatch: the slow path
    # above, once per array element. Each generated class gets the fast one.
    def fast_good_object(self, obj, obUserName=None, resultCLSID=None):
        if obj is None:
            return None
        if isinstance(obj, tuple):
            return tuple(fast_good_object(self, o, obUserName, resultCLSID) for o in obj)
        if isinstance(obj, _PyIDispatch):
            return fast_dispatch(obj, obUserName, resultCLSID)
        return obj

    for klass in set(classes.values()):
        if isinstance(klass, type) and issubclass(klass, win32com.client.DispatchBaseClass):
            klass._get_good_object_ = fast_good_object


_PyIDispatch = pythoncom.TypeIIDs[pythoncom.IID_IDispatch]

# Interfaces whose objects take every one of their calls through the IDispatch
# they come with, so wrapping them needs no QueryInterface.
#
# A QueryInterface on an object SolidWorks just returned is a cross-process
# round trip of about 1.5 ms. That is several times the cost of the property
# read that follows it. Walking the 2033 components of an assembly for their
# names and transforms took 7.4 s with the QueryInterface calls and 0.6 s
# without them (SOLIDWORKS 2021).
#
# Verified, with identical results, on components, features, bodies, faces,
# edges, faces as IEntity, mates and their entities, and math transforms.
# These dispid spaces do not overlap with IEntity's.
#
# Documents are left out on purpose. IModelDoc2, IPartDoc, IAssemblyDoc and
# IDrawingDoc give 539 dispids different meanings (4 is IPartDoc.FirstFeature
# but IAssemblyDoc.EditRebuild), so a document must be QueryInterface'd to the
# interface it is used as. Set SOLIDWORKS_MCP_ALWAYS_QI=1 to QueryInterface
# everything, as before.
NO_QI_INTERFACES = frozenset({
    "IComponent2", "IFeature", "IBody2", "IFace2", "IEdge", "IVertex", "IEntity",
    "IMate2", "IMateEntity2", "IMathTransform",
})
_ALWAYS_QI = os.environ.get("SOLIDWORKS_MCP_ALWAYS_QI", "") not in ("", "0")


def _no_qi(cls) -> bool:
    return not _ALWAYS_QI and cls.__name__ in NO_QI_INTERFACES


def _bare(oleobj, cls):
    """An instance of generated class `cls` on `oleobj` as it is (no QueryInterface)."""
    inst = cls.__new__(cls)
    inst.__dict__["_oleobj_"] = oleobj
    return inst


def wrap(obj, cls):
    """Re-wrap a raw or dynamic dispatch as an early-bound generated class.

    Idempotent. Returns None unchanged so callers can guard on falsy COM returns
    (many SolidWorks methods return None/False on failure without raising).
    """
    if obj is None:
        return None
    if type(obj) is cls:
        return obj  # already this interface: skip the QueryInterface of a re-wrap
    oleobj = getattr(obj, "_oleobj_", obj)
    if isinstance(oleobj, _PyIDispatch) and _no_qi(cls):
        return _bare(oleobj, cls)
    return cls(oleobj)


def connect():
    """Attach to a running SolidWorks and return an early-bound ISldWorks.

    Also loads the wrapper module matching that release, which module() returns.
    Raises SolidWorksError with a readable message if SolidWorks is not running.
    """
    global _mod
    try:
        raw = win32com.client.GetActiveObject("SldWorks.Application")
    except pythoncom.com_error as exc:
        raise SolidWorksError(
            "No running SolidWorks found. Start SolidWorks and try again. "
            f"(COM error: {exc})"
        )
    # Read the revision without type info: the matching wrappers aren't loaded yet.
    revision = win32com.client.dynamic.DumbDispatch(raw._oleobj_).RevisionNumber
    _mod = _load_module(revision)
    sw = wrap(raw, _mod.ISldWorks)
    sw.Visible = True
    return sw
