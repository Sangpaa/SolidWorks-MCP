"""Custom properties, configurations and the order of the feature tree.

The functions take the session as their first argument and become its methods
(session.py). The idea to cover these, and which SolidWorks calls do it, comes
from andrewbartels1/SolidworksMCP-python (MIT); see THIRD_PARTY.md.
"""

from . import binding
from .constants import SW_SUPPRESS_FEATURE, SW_THIS_CONFIGURATION, SW_UNSUPPRESS_DEPENDENT
from .errors import SolidWorksError

_TEXT = 30              # swCustomInfoType_e.swCustomInfoText
_DELETE_AND_ADD = 1     # swCustomPropertyAddOption_e
_BAR_END, _BAR_BEFORE, _BAR_AFTER = 1, 3, 4   # swMoveRollbackBarTo_e
_FOLDER_CONTAINING = 2  # swFeatureTreeFolderType_e
_FOLDER_END = "___EndTag___"


def _property_manager(session, configuration):
    model = session._require_model()
    if configuration:
        _known(session, configuration)
    extension = binding.wrap(model.Extension, session._mod.IModelDocExtension)
    return binding.wrap(extension.CustomPropertyManager(configuration), session._mod.ICustomPropertyManager)


def _read_properties(manager) -> dict:
    out = {}
    for name in manager.GetNames() or ():
        _, value, resolved, *_ = manager.Get6(name, False)
        out[name] = {"value": value, "resolved": resolved}
    return out


def get_properties(session, configuration: str = "") -> dict:
    """The document's custom properties, or one configuration's: the text as
    typed and what it resolves to ("SW-Mass@..." links give the number)."""
    return {"ok": True, "configuration": configuration or None,
            "properties": _read_properties(_property_manager(session, configuration))}


def set_properties(session, properties: dict, configuration: str = "") -> dict:
    """Write custom properties; None deletes one. Read back and compared."""
    if not isinstance(properties, dict) or not properties:
        raise SolidWorksError("properties must be a non-empty {name: value} object; None deletes one.")
    manager = _property_manager(session, configuration)
    present = set(manager.GetNames() or ())
    missing = [n for n, v in properties.items() if v is None and n not in present]
    if missing:
        raise SolidWorksError(f"No such properties to delete: {missing}. Present: {sorted(present)}.")
    for name, value in properties.items():
        if value is None:
            manager.Delete2(name)
        else:
            manager.Add3(name, _TEXT, str(value), _DELETE_AND_ADD)
    now = _read_properties(manager)
    wrong = [n for n, v in properties.items() if (n in now) != (v is not None) or (v is not None and now[n]["value"] != str(v))]
    if wrong:
        raise SolidWorksError(f"SolidWorks did not take these properties: {wrong}.")
    return {"ok": True, "configuration": configuration or None, "properties": now}


def _names(session) -> list:
    return list(session._require_model().GetConfigurationNames() or ())


def _active(session) -> str:
    manager = binding.wrap(session._require_model().ConfigurationManager, session._mod.IConfigurationManager)
    return binding.wrap(manager.ActiveConfiguration, session._mod.IConfiguration).Name


def _known(session, name):
    names = _names(session)
    if name not in names:
        raise SolidWorksError(f"No configuration '{name}'. The document has: {', '.join(names)}.")


def _configuration_entry(session, name) -> dict:
    configuration = binding.wrap(session._model.GetConfigurationByName(name), session._mod.IConfiguration)
    parent = binding.wrap(configuration.GetParent(), session._mod.IConfiguration)
    return {"name": name, "description": configuration.Description or "", "parent": parent.Name if parent else None}


def list_configurations(session) -> dict:
    return {"ok": True, "active": _active(session),
            "configurations": [_configuration_entry(session, n) for n in _names(session)]}


def _show(session, name):
    if _active(session) != name and not session._model.ShowConfiguration2(name):
        raise SolidWorksError(f"SolidWorks did not show the configuration '{name}'.")


def activate_configuration(session, name: str) -> dict:
    """Show a configuration; the tools then read and change that one."""
    _known(session, name)
    previous = _active(session)
    _show(session, name)
    rebuilt = bool(session._model.ForceRebuild3(False))
    return {"ok": True, "active": _active(session), "previous": previous, "rebuild_ok": rebuilt}


def add_configuration(session, name: str, parent: str | None = None, description: str = "",
                      dimensions: dict | None = None, suppress: list | None = None,
                      unsuppress: list | None = None, activate: bool = False) -> dict:
    """A new configuration with its own dimension values and suppressed features.

    dimensions {name: value} (mm, degrees for an angle) and suppress/unsuppress
    [feature names] hold in this configuration only. A configuration that
    cannot be made as asked is deleted again.
    """
    names = _names(session)
    if not str(name).strip() or name in names:
        raise SolidWorksError(f"'{name}' is no free configuration name. Present: {', '.join(names)}.")
    if parent:
        _known(session, parent)
    before = _active(session)
    manager = binding.wrap(session._model.ConfigurationManager, session._mod.IConfigurationManager)
    if manager.AddConfiguration2(name, "", "", 0, parent or "", description, True) is None:
        raise SolidWorksError(f"SolidWorks made no configuration '{name}'.")
    try:
        _show(session, name)
        changed = _write_here(session, dimensions or {}, suppress or [], unsuppress or [])
        entry = _configuration_entry(session, name)
        measured = session.get_mass_properties()["mass_properties"] if int(session._model.GetType()) == 1 else None
        if not activate:
            _show(session, before)
    except Exception:
        _show(session, before)
        session._model.DeleteConfiguration2(name)
        raise
    return {"ok": True, **entry, **changed, "active": _active(session), "configurations": _names(session),
            "mass_properties": measured}


def _write_here(session, dimensions, suppress, unsuppress) -> dict:
    """Dimension values and suppression states for the shown configuration only."""
    values = {}
    for dimension_name, value in dimensions.items():
        dim = session._dimension(dimension_name)
        unit, to_system, from_system = session._dimension_unit(dim)
        dim.SetSystemValue3(to_system(value), SW_THIS_CONFIGURATION, None)
        values[dimension_name] = unit, from_system, value
    for names, action in ((suppress, SW_SUPPRESS_FEATURE), (unsuppress, SW_UNSUPPRESS_DEPENDENT)):
        for name in names:
            if not session._history_feature(name).SetSuppression2(action, SW_THIS_CONFIGURATION, None):
                raise SolidWorksError(f"SolidWorks did not change the suppression of '{name}'.")
    rebuilt = bool(session._model.ForceRebuild3(False))
    applied = {}
    for dimension_name, (unit, from_system, value) in values.items():
        now = from_system(session._dimension(dimension_name).SystemValue)
        if abs(now - value) > 1e-6:
            raise SolidWorksError(f"'{dimension_name}' reads {now:g} {unit}, not {value:g}: a driven dimension or "
                                  "one set by an equation cannot differ per configuration this way.")
        applied[dimension_name] = now
    return {"dimensions": applied, "suppressed": list(suppress), "rebuild_ok": rebuilt}


def delete_configuration(session, name: str) -> dict:
    _known(session, name)
    if _active(session) == name:
        raise SolidWorksError(f"'{name}' is the active configuration: activate another one first.")
    if not session._model.DeleteConfiguration2(name) or name in _names(session):
        raise SolidWorksError(f"SolidWorks did not delete '{name}' (a configuration derived from it?).")
    return {"ok": True, "deleted": name, "configurations": _names(session)}


def rename_feature(session, name: str, new_name: str) -> dict:
    """Rename a feature or sketch; its dimensions become 'D1@new_name'."""
    session._require_model()
    feature = session._history_feature(name)
    if any(f.Name.lower() == str(new_name).lower() for f in session._history() if f.Name != name):
        raise SolidWorksError(f"The name '{new_name}' is taken.")
    feature.Name = new_name
    if feature.Name != new_name:
        feature.Name = name  # the guard takes a feature of another name for a new one and removes it
        raise SolidWorksError(f"SolidWorks does not take the name '{new_name}'.")
    return {"ok": True, "feature": feature.Name, "was": name}


def group_features(session, features: list, folder: str) -> dict:
    """Put features that follow one another in the tree into a named folder."""
    model = session._require_model()
    if not features:
        raise SolidWorksError("Give the features to put in the folder.")
    order = [f.Name for f in session._history()]
    found = [session._history_feature(n) for n in features]
    model.ClearSelection2(True)
    for i, feature in enumerate(sorted(found, key=lambda f: order.index(f.Name))):
        feature.Select2(i > 0, 0)
    manager = binding.wrap(model.FeatureManager, session._mod.IFeatureManager)
    made = manager.InsertFeatureTreeFolder2(_FOLDER_CONTAINING)
    model.ClearSelection2(True)
    if made is None:
        raise SolidWorksError("SolidWorks made no folder: the features must follow one another in the tree.")
    made = binding.wrap(made, session._mod.IFeature)
    made.Name = folder
    inside = binding.wrap(made.GetSpecificFeature2(), session._mod.IFeatureFolder)
    return {"ok": True, "folder": made.Name,
            "features": [binding.wrap(f, session._mod.IFeature).Name for f in inside.GetFeatures() or ()]}


def roll_back(session, feature: str | None = None, before: bool = False) -> dict:
    """Move the rollback bar after a feature (or before it); without one, to the
    end. New features go in where the bar is."""
    model = session._require_model()
    if feature is not None:
        feature = session._history_feature(feature).Name
    where = _BAR_END if feature is None else _BAR_BEFORE if before else _BAR_AFTER
    manager = binding.wrap(model.FeatureManager, session._mod.IFeatureManager)
    if not manager.EditRollback(where, feature or ""):
        raise SolidWorksError("SolidWorks did not move the rollback bar there.")
    return {"ok": True, "rolled_back": [f.Name for f in session._history()
                                        if f.IsRolledBack() and _FOLDER_END not in f.Name]}


TOOLS = (get_properties, set_properties, list_configurations, activate_configuration, add_configuration,
         delete_configuration, rename_feature, group_features, roll_back)
READ_ONLY = {"get_properties", "list_configurations"}
