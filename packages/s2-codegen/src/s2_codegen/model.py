"""Ontology packs, read for code generation.

The generator reads the same pack files the ontology engine applies (YAML, or JSON,
which is YAML too). It does not re-check everything the engine checks when a pack is
applied: it checks what it needs to write a client that matches the packs, and
refuses anything it could only guess at.
"""

from __future__ import annotations

import hashlib
import keyword
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DATA_TYPES = frozenset(
    {
        "string",
        "integer",
        "double",
        "decimal",
        "boolean",
        "date",
        "timestamp",
        "json",
        "geopoint",
        "geoshape",
        "timeseries",
        "media_ref",
    }
)
PASCAL = re.compile(r"^[A-Z][A-Za-z0-9]*$")
CAMEL = re.compile(r"^[a-z][A-Za-z0-9]*$")


class PackError(Exception):
    """A pack the generator cannot turn into a client."""


@dataclass(frozen=True)
class Property:
    api_name: str
    display_name: str
    description: str | None
    data_type: str
    is_array: bool
    is_primary_key: bool
    is_required: bool
    unit: str | None
    enum: tuple[Any, ...] | None
    markings: tuple[str, ...]

    @property
    def is_timeseries(self) -> bool:
        return self.data_type == "timeseries"

    @property
    def always_present(self) -> bool:
        """True when every reader of the object sees a value: required and not marked.

        A marked property is left out for readers not cleared for it, so a client must
        treat it as optional even when the pack requires it.
        """
        return (self.is_required or self.is_primary_key) and not self.markings


@dataclass
class ObjectType:
    api_name: str
    display_name: str
    description: str | None
    markings: tuple[str, ...]
    properties: list[Property]
    pack: str

    @property
    def primary_key(self) -> Property:
        return next(p for p in self.properties if p.is_primary_key)

    @property
    def stored(self) -> list[Property]:
        """Properties held on the object (everything but time series)."""
        return [p for p in self.properties if not p.is_timeseries]

    @property
    def series(self) -> list[Property]:
        return [p for p in self.properties if p.is_timeseries]

    @property
    def has_positions(self) -> bool:
        return any(p.data_type == "geopoint" for p in self.properties)


@dataclass(frozen=True)
class LinkType:
    api_name: str
    display_name: str
    reverse_api_name: str
    reverse_display_name: str
    description: str | None
    source: str
    target: str
    cardinality: str
    pack: str


@dataclass(frozen=True)
class ActionType:
    api_name: str
    display_name: str
    description: str | None
    target_object_type: str | None
    parameters: dict[str, Any]
    requires_approval: bool
    agent_access: str
    pack: str


@dataclass(frozen=True)
class PackInfo:
    name: str
    version: str
    sha256: str
    path: str


@dataclass
class Ontology:
    packs: list[PackInfo] = field(default_factory=list)
    object_types: dict[str, ObjectType] = field(default_factory=dict)
    link_types: list[LinkType] = field(default_factory=list)
    action_types: list[ActionType] = field(default_factory=list)

    def links_from(self, type_name: str) -> list[tuple[str, LinkType, bool]]:
        """(name, link, forward) for every link an object of this type can follow."""
        out = []
        for link in self.link_types:
            if link.source == type_name:
                out.append((link.api_name, link, True))
            if link.target == type_name:
                out.append((link.reverse_api_name, link, False))
        return out


def _need(d: dict[str, Any], key: str, where: str) -> Any:
    if key not in d:
        raise PackError(f"{where}: missing '{key}'")
    return d[key]


def _name(value: Any, pattern: re.Pattern[str], where: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        style = "PascalCase" if pattern is PASCAL else "camelCase"
        raise PackError(f"{where}: api_name {value!r} is not {style}")
    return value


def _property(raw: dict[str, Any], where: str) -> Property:
    name = _name(_need(raw, "api_name", where), CAMEL, where)
    where = f"{where}.{name}"
    data_type = _need(raw, "data_type", where)
    if data_type not in DATA_TYPES:
        raise PackError(f"{where}: unknown data_type {data_type!r}")
    constraints = raw.get("constraints") or {}
    enum = constraints.get("enum")
    if enum is not None and (not isinstance(enum, list) or not enum):
        raise PackError(f"{where}: constraints.enum must be a non-empty list")
    return Property(
        api_name=name,
        display_name=str(raw.get("display_name", name)),
        description=raw.get("description"),
        data_type=data_type,
        is_array=bool(raw.get("is_array", False)),
        is_primary_key=bool(raw.get("is_primary_key", False)),
        is_required=bool(raw.get("is_required", False)) or bool(raw.get("is_primary_key", False)),
        unit=raw.get("unit"),
        enum=tuple(enum) if enum is not None else None,
        markings=tuple(raw.get("markings") or ()),
    )


def _object_type(raw: dict[str, Any], pack: str) -> ObjectType:
    where = f"{pack}: object type"
    name = _name(_need(raw, "api_name", where), PASCAL, where)
    where = f"{pack}: {name}"
    props = [_property(p, where) for p in _need(raw, "properties", where)]
    if sum(p.is_primary_key for p in props) != 1:
        raise PackError(f"{where}: exactly one property must be the primary key")
    if len({p.api_name for p in props}) != len(props):
        raise PackError(f"{where}: duplicate property api_name")
    return ObjectType(
        api_name=name,
        display_name=str(raw.get("display_name", name)),
        description=raw.get("description"),
        markings=tuple(raw.get("markings") or ()),
        properties=props,
        pack=pack,
    )


def _link_type(raw: dict[str, Any], pack: str) -> LinkType:
    where = f"{pack}: link type"
    name = _name(_need(raw, "api_name", where), CAMEL, where)
    where = f"{pack}: link {name}"
    return LinkType(
        api_name=name,
        display_name=str(raw.get("display_name", name)),
        reverse_api_name=_name(_need(raw, "reverse_api_name", where), CAMEL, where),
        reverse_display_name=str(raw.get("reverse_display_name", raw["reverse_api_name"])),
        description=raw.get("description"),
        source=_name(_need(raw, "source_object_type", where), PASCAL, where),
        target=_name(_need(raw, "target_object_type", where), PASCAL, where),
        cardinality=str(_need(raw, "cardinality", where)),
        pack=pack,
    )


def _action_type(raw: dict[str, Any], pack: str) -> ActionType:
    where = f"{pack}: action type"
    name = _name(_need(raw, "api_name", where), CAMEL, where)
    where = f"{pack}: action {name}"
    params = raw.get("parameters") or {"type": "object", "properties": {}}
    if params.get("type", "object") != "object" or not isinstance(params.get("properties", {}), dict):
        raise PackError(f"{where}: parameters must be a JSON Schema object")
    for pname in params.get("properties", {}):
        if not isinstance(pname, str) or not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", pname):
            raise PackError(f"{where}: parameter name {pname!r} cannot become an argument")
    return ActionType(
        api_name=name,
        display_name=str(raw.get("display_name", name)),
        description=raw.get("description"),
        target_object_type=raw.get("target_object_type"),
        parameters=params,
        requires_approval=bool(raw.get("requires_approval", False)),
        agent_access=str(raw.get("agent_access", "none")),
        pack=pack,
    )


def load(paths: list[str | Path]) -> Ontology:
    """Read packs in the order given. A pack's `requires` must come earlier in the list."""
    onto = Ontology()
    seen: dict[str, str] = {}
    for path in paths:
        path = Path(path)
        data = path.read_bytes()
        raw = yaml.safe_load(data)
        if not isinstance(raw, dict):
            raise PackError(f"{path}: not a pack")
        name = _need(raw, "name", str(path))
        version = str(_need(raw, "version", str(path)))
        if name in seen:
            raise PackError(f"{path}: pack {name} given twice")
        for required in raw.get("requires") or []:
            if required not in seen:
                raise PackError(f"{path}: {name} requires {required}; give that pack before it")
        seen[name] = version
        onto.packs.append(PackInfo(name, version, hashlib.sha256(data).hexdigest(), path.name))

        for item in raw.get("object_types") or []:
            ot = _object_type(item, name)
            if ot.api_name in onto.object_types:
                owner = onto.object_types[ot.api_name].pack
                raise PackError(f"{name}: object type {ot.api_name} is already defined by {owner}")
            onto.object_types[ot.api_name] = ot
        for item in raw.get("link_types") or []:
            onto.link_types.append(_link_type(item, name))
        for item in raw.get("action_types") or []:
            onto.action_types.append(_action_type(item, name))

    for link in onto.link_types:
        for end in (link.source, link.target):
            if end not in onto.object_types:
                raise PackError(f"{link.pack}: link {link.api_name} names {end}, which no given pack defines")
    for action in onto.action_types:
        if action.target_object_type and action.target_object_type not in onto.object_types:
            raise PackError(
                f"{action.pack}: action {action.api_name} targets {action.target_object_type}, "
                "which no given pack defines"
            )
    names = [a.api_name for a in onto.action_types]
    if len(names) != len(set(names)):
        raise PackError("an action api_name is defined twice")
    return onto


# --------------------------------------------------------------------------- #
# Naming
# --------------------------------------------------------------------------- #


def snake(name: str) -> str:
    """camelCase or PascalCase to snake_case: droneId -> drone_id, HILSRun -> hils_run."""
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s).lower()
    return s + "_" if keyword.iskeyword(s) or keyword.issoftkeyword(s) else s


def check_unique(names: list[tuple[str, str]], where: str) -> None:
    """names: (generated name, what it came from). Two things must never share a name."""
    seen: dict[str, str] = {}
    for generated, origin in names:
        if generated in seen:
            raise PackError(
                f"{where}: {origin} and {seen[generated]} would both be called '{generated}' in the "
                "generated client; rename one of them in its pack"
            )
        seen[generated] = origin
