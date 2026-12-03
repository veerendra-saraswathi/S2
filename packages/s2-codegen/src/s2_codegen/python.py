"""Write a typed Python client for an ontology.

The client is one module with no dependencies beyond the standard library (Python 3.10
or later), so it can be copied into any repository and run on a site with no package
index. It decodes what S2 returns against the packs it was generated from: a value the
packs do not allow raises ContractError instead of passing through.
"""

from __future__ import annotations

import json
from typing import Any

from . import __version__
from .model import ActionType, ObjectType, Ontology, PackError, Property, check_unique, snake

RUNTIME = '''
# --------------------------------------------------------------------------- #
# Runtime (the same in every generated client)
# --------------------------------------------------------------------------- #


class S2Error(Exception):
    """S2 refused or failed a request. `status` is the HTTP status, 0 when S2 was not reached."""

    def __init__(self, status: int, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"S2 HTTP {status}: {message}" if status else f"S2: {message}")
        self.status = status
        self.message = message
        self.detail = detail or {}

    @property
    def reasons(self) -> list[str]:
        """Why a policy refused, when it says."""
        reasons = self.detail.get("reasons")
        return [str(r) for r in reasons] if isinstance(reasons, list) else []


class ContractError(Exception):
    """S2 answered with something the packs this client was generated from do not allow.

    The packs and the running S2 have drifted apart: regenerate the client, or apply the packs.
    """


class Transport(Protocol):
    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any: ...


class HttpTransport:
    """Calls S2 over HTTP with a bearer token: a string, or a function that returns a fresh one."""

    def __init__(self, base_url: str, token: str | Callable[[], str], *, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        q = {k: v for k, v in (query or {}).items() if v is not None}
        url = self.base_url + path + ("?" + urllib.parse.urlencode(q, doseq=True) if q else "")
        token = self._token() if callable(self._token) else self._token
        sent = {"Authorization": f"Bearer {token}", "Accept": "application/json", **(headers or {})}
        data = None
        if body is not None:
            data = _json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=sent)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                return _json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raise _http_error(e.code, e.read().decode(errors="replace")) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise S2Error(0, f"cannot reach {url}: {e}") from e


def _http_error(status: int, raw: str) -> S2Error:
    try:
        detail = _json.loads(raw).get("detail", raw)
    except (ValueError, AttributeError):
        detail = raw
    if isinstance(detail, dict):
        return S2Error(status, str(detail.get("message") or _json.dumps(detail))[:500], detail)
    if isinstance(detail, list) and detail and isinstance(detail[0], dict):
        first = detail[0]
        where = ".".join(str(p) for p in (first.get("loc") or [])[1:])
        return S2Error(status, f"{where + ': ' if where else ''}{first.get('msg', 'invalid request')}"[:500])
    return S2Error(status, str(detail)[:500])


def _seg(value: Any) -> str:
    return urllib.parse.quote(str(value), safe="")


class _Unset:
    _instance: _Unset | None = None

    def __new__(cls) -> _Unset:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET: Any = _Unset()
"""Leave a property as it is in patch(). None clears it."""

Decoder = Callable[[Any, str], Any]


def _bad(where: str, expected: str, value: Any) -> ContractError:
    return ContractError(f"{where}: expected {expected}, S2 sent {value!r:.80}")


def _dec_str(v: Any, where: str) -> str:
    if not isinstance(v, str):
        raise _bad(where, "a string", v)
    return v


def _dec_int(v: Any, where: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise _bad(where, "an integer", v)
    return v


def _dec_float(v: Any, where: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise _bad(where, "a number", v)
    return float(v)


def _dec_decimal(v: Any, where: str) -> _decimal.Decimal:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise _bad(where, "a decimal", v)
    try:
        return _decimal.Decimal(str(v))
    except _decimal.InvalidOperation:
        raise _bad(where, "a decimal", v) from None


def _dec_bool(v: Any, where: str) -> bool:
    if not isinstance(v, bool):
        raise _bad(where, "a boolean", v)
    return v


def _parse_ts(v: str) -> _dt.datetime:
    # fromisoformat reads a trailing Z only from Python 3.11.
    return _dt.datetime.fromisoformat(v[:-1] + "+00:00" if v.endswith("Z") else v)


def _dec_timestamp(v: Any, where: str) -> _dt.datetime:
    try:
        return _parse_ts(v)
    except (TypeError, ValueError):
        raise _bad(where, "an ISO 8601 timestamp", v) from None


def _dec_date(v: Any, where: str) -> _dt.date:
    try:
        return _dt.date.fromisoformat(v)
    except (TypeError, ValueError):
        raise _bad(where, "an ISO 8601 date", v) from None


def _dec_json(v: Any, where: str) -> Any:
    return v


def _dec_geoshape(v: Any, where: str) -> dict[str, Any]:
    if not isinstance(v, dict) or not isinstance(v.get("type"), str):
        raise _bad(where, "a GeoJSON geometry", v)
    return v


def _dec_geopoint(v: Any, where: str) -> GeoPoint:
    return GeoPoint.from_wire(v, where)


def _list_of(item: Decoder) -> Decoder:
    def decode(v: Any, where: str) -> list[Any]:
        if not isinstance(v, list):
            raise _bad(where, "a list", v)
        return [item(x, f"{where}[{i}]") for i, x in enumerate(v)]

    return decode


def _enum_of(base: Decoder, allowed: tuple[Any, ...]) -> Decoder:
    def decode(v: Any, where: str) -> Any:
        value = base(v, where)
        if value not in allowed:
            raise _bad(where, f"one of {list(allowed)}", v)
        return value

    return decode


def _req(props: dict[str, Any], name: str, decode: Decoder, where: str) -> Any:
    value = props.get(name)
    if value is None:
        raise ContractError(f"{where}.{name}: required, but S2 sent none")
    return decode(value, f"{where}.{name}")


def _opt(props: dict[str, Any], name: str, decode: Decoder, where: str) -> Any:
    value = props.get(name)
    return None if value is None else decode(value, f"{where}.{name}")


def _enc(v: Any) -> Any:
    """A Python value as S2 takes it."""
    if isinstance(v, _dt.datetime | _dt.date):
        return v.isoformat()
    if isinstance(v, _decimal.Decimal):
        return str(v)
    if isinstance(v, GeoPoint):
        return v.to_wire()
    if isinstance(v, list | tuple):
        return [_enc(x) for x in v]
    if isinstance(v, dict):
        return {k: _enc(x) for k, x in v.items()}
    return v


def _query_time(v: _dt.datetime | str | None) -> str | None:
    return v.isoformat() if isinstance(v, _dt.datetime) else v


def _check_type(o: Any, api_name: str) -> dict[str, Any]:
    if not isinstance(o, dict) or o.get("object_type") != api_name:
        got = o.get("object_type") if isinstance(o, dict) else o
        raise ContractError(f"expected a {api_name} object, S2 sent {got!r:.80}")
    return o


@dataclasses.dataclass(frozen=True)
class GeoPoint:
    """A WGS 84 point: longitude and latitude in degrees, altitude in metres if known."""

    lon: float
    lat: float
    alt: float | None = None

    def to_wire(self) -> dict[str, Any]:
        coordinates = [self.lon, self.lat] if self.alt is None else [self.lon, self.lat, self.alt]
        return {"type": "Point", "coordinates": coordinates}

    @classmethod
    def from_wire(cls, v: Any, where: str = "geopoint") -> GeoPoint:
        c = v.get("coordinates") if isinstance(v, dict) and v.get("type") == "Point" else None
        if not isinstance(c, list) or len(c) not in (2, 3):
            raise _bad(where, "a GeoJSON Point", v)
        values = [_dec_float(x, where) for x in c]
        return cls(values[0], values[1], values[2] if len(values) == 3 else None)


@dataclasses.dataclass(frozen=True)
class ObjectMeta:
    """Bookkeeping S2 keeps on every object. `version` goes up by one on each change."""

    version: int
    created_at: _dt.datetime
    updated_at: _dt.datetime

    @classmethod
    def from_wire(cls, o: dict[str, Any]) -> ObjectMeta:
        return cls(
            version=_dec_int(o.get("version"), "version"),
            created_at=_dec_timestamp(o.get("created_at"), "created_at"),
            updated_at=_dec_timestamp(o.get("updated_at"), "updated_at"),
        )


@dataclasses.dataclass(frozen=True)
class Provenance:
    """Where a write came from, when a pipeline made it. Recorded in the audit entry."""

    dataset: str
    snapshot_id: str
    branch: str = "main"
    run_id: str | None = None

    def to_wire(self) -> dict[str, Any]:
        out: dict[str, Any] = {"dataset": self.dataset, "snapshot_id": self.snapshot_id, "branch": self.branch}
        if self.run_id is not None:
            out["run_id"] = self.run_id
        return out


@dataclasses.dataclass(frozen=True)
class SeriesPoint:
    time: _dt.datetime
    value: float


@dataclasses.dataclass(frozen=True)
class Timeseries:
    """Readings of one time-series property, oldest first."""

    property: str
    metric: str
    unit: str | None
    points: list[SeriesPoint]

    @classmethod
    def from_wire(cls, o: Any) -> Timeseries:
        if not isinstance(o, dict) or not isinstance(o.get("points"), list):
            raise _bad("timeseries", "a time series", o)
        return cls(
            property=_dec_str(o.get("property"), "property"),
            metric=_dec_str(o.get("metric"), "metric"),
            unit=o.get("unit"),
            points=[
                SeriesPoint(_dec_timestamp(p.get("time"), "time"), _dec_float(p.get("value"), "value"))
                for p in o["points"]
            ],
        )


@dataclasses.dataclass(frozen=True)
class Position:
    time: _dt.datetime
    lon: float
    lat: float
    alt_m: float | None
    heading_deg: float | None
    speed_mps: float | None

    @classmethod
    def from_wire(cls, p: dict[str, Any]) -> Position:
        return cls(
            time=_dec_timestamp(p.get("time"), "time"),
            lon=_dec_float(p.get("lon"), "lon"),
            lat=_dec_float(p.get("lat"), "lat"),
            alt_m=p.get("alt_m"),
            heading_deg=p.get("heading_deg"),
            speed_mps=p.get("speed_mps"),
        )


ExecutionStatus = Literal["pending_approval", "rejected", "succeeded", "failed"]


@dataclasses.dataclass(frozen=True)
class Writeback:
    id: str
    connector: str
    operation: str
    payload: dict[str, Any]
    status: str
    attempts: int
    delivered_at: _dt.datetime | None


@dataclasses.dataclass(frozen=True)
class ActionExecution:
    """One request to run an action: run, refused, or waiting for a second person."""

    id: str
    action: str
    status: ExecutionStatus
    parameters: dict[str, Any]
    actor_type: str
    actor_id: str
    on_behalf_of: str | None
    rationale: str | None
    approved_by: str | None
    error: dict[str, Any] | None
    created_at: _dt.datetime
    completed_at: _dt.datetime | None
    writebacks: list[Writeback]

    @property
    def pending(self) -> bool:
        return self.status == "pending_approval"

    @classmethod
    def from_wire(cls, o: Any) -> ActionExecution:
        if not isinstance(o, dict):
            raise _bad("action execution", "an object", o)
        status = _enum_of(_dec_str, ("pending_approval", "rejected", "succeeded", "failed"))(
            o.get("status"), "status"
        )
        completed = o.get("completed_at")
        return cls(
            id=str(o.get("id")),
            action=_dec_str(o.get("action"), "action"),
            status=status,
            parameters=o.get("parameters") or {},
            actor_type=_dec_str(o.get("actor_type"), "actor_type"),
            actor_id=_dec_str(o.get("actor_id"), "actor_id"),
            on_behalf_of=o.get("on_behalf_of"),
            rationale=o.get("rationale"),
            approved_by=o.get("approved_by"),
            error=o.get("error"),
            created_at=_dec_timestamp(o.get("created_at"), "created_at"),
            completed_at=None if completed is None else _dec_timestamp(completed, "completed_at"),
            writebacks=[
                Writeback(
                    id=str(w.get("id")),
                    connector=str(w.get("connector")),
                    operation=str(w.get("operation")),
                    payload=w.get("payload") or {},
                    status=str(w.get("status")),
                    attempts=int(w.get("attempts") or 0),
                    delivered_at=None
                    if w.get("delivered_at") is None
                    else _dec_timestamp(w["delivered_at"], "delivered_at"),
                )
                for w in o.get("writebacks") or []
            ],
        )


def _apply(
    transport: Transport, action: str, params: dict[str, Any], rationale: str | None, idempotency_key: str | None
) -> ActionExecution:
    body: dict[str, Any] = {"parameters": params}
    if rationale is not None:
        body["rationale"] = rationale
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key is not None else None
    reply = transport.request("POST", f"/v1/actions/{_seg(action)}/apply", body=body, headers=headers)
    return ActionExecution.from_wire(reply)


def _choice(value: Any, allowed: tuple[Any, ...], where: str) -> Any:
    """Refuse, before sending, a value the packs do not allow."""
    for v in value if isinstance(value, list | tuple) else [value]:
        if v is not None and v not in allowed:
            raise ValueError(f"{where}: {v!r} is not one of {list(allowed)}")
    return value


@dataclasses.dataclass(frozen=True)
class Request:
    """A request a typed call would send. See plan()."""

    method: str
    path: str
    query: dict[str, Any] | None
    body: Any
    headers: dict[str, str] | None

    @property
    def idempotency_key(self) -> str | None:
        return (self.headers or {}).get("Idempotency-Key")


class _Planned(Exception):
    pass


class _PlanningTransport:
    def __init__(self) -> None:
        self.sent: list[Request] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        self.sent.append(Request(method, path, query, body, headers))
        raise _Planned


def plan(call: Callable[[Ontology], object]) -> Request:
    """The request a typed call would send, without sending it.

    The call's arguments are checked as for a real one (names, required ones, allowed
    values), so requests built this way ask S2 only for what the packs define:

        req = plan(lambda o: o.actions.ground_drone(drone_id="DRN-1", reason="rotor check"))
        req.method, req.path, req.body, req.idempotency_key
    """
    t = _PlanningTransport()
    try:
        call(Ontology(t))
    except _Planned:
        pass
    if not t.sent:
        raise ValueError("plan(): the call sent no request")
    return t.sent[0]
'''

# Names the runtime defines at module level; nothing generated may take one.
RUNTIME_NAMES = {
    "S2Error", "ContractError", "Transport", "HttpTransport", "UNSET", "Decoder", "GeoPoint",
    "ObjectMeta", "Provenance", "SeriesPoint", "Timeseries", "Position", "ExecutionStatus",
    "Writeback", "ActionExecution", "Ontology", "Actions", "PACKS", "Any", "Literal",
    "Protocol", "Callable", "Iterator", "ClassVar", "Request", "plan",
}  # fmt: skip

_BASE = {
    "string": ("str", "_dec_str"),
    "media_ref": ("str", "_dec_str"),
    "integer": ("int", "_dec_int"),
    "double": ("float", "_dec_float"),
    "decimal": ("_decimal.Decimal", "_dec_decimal"),
    "boolean": ("bool", "_dec_bool"),
    # Reads give a date or datetime. A write also takes an ISO 8601 string and sends it as
    # given, so re-sending a document with the same string changes nothing in S2.
    "date": ("_dt.date | str", "_dec_date"),
    "timestamp": ("_dt.datetime | str", "_dec_timestamp"),
    "json": ("Any", "_dec_json"),
    "geopoint": ("GeoPoint", "_dec_geopoint"),
    "geoshape": ("dict[str, Any]", "_dec_geoshape"),
}

_OBJECT_METHODS = ("get", "page", "iter_all", "put", "create", "patch", "delete")


def _schema_enum(schema: Any) -> tuple[Any, ...] | None:
    """The allowed values of a parameter, or of each item of an array parameter."""
    if not isinstance(schema, dict):
        return None
    if schema.get("type") == "array":
        return _schema_enum(schema.get("items"))
    enum = schema.get("enum")
    return tuple(enum) if isinstance(enum, list) and enum else None


def _pascal(name: str) -> str:
    return name[:1].upper() + name[1:]


def _literal_ok(values: tuple[Any, ...]) -> bool:
    return all(isinstance(v, str | int | bool) and not isinstance(v, float) for v in values)


def _lit(values: tuple[Any, ...]) -> str:
    return "Literal[" + ", ".join(json.dumps(v) if isinstance(v, str) else repr(v) for v in values) + "]"


def _doc(text: str | None, indent: str) -> list[str]:
    if not text:
        return []
    text = text.replace("\\", "\\\\").replace('"""', '\\"\\"\\"').strip()
    lines = text.splitlines()
    if len(lines) == 1:
        return [f'{indent}"""{lines[0]}"""']
    return [f'{indent}"""{lines[0]}', *[f"{indent}{ln}" if ln else "" for ln in lines[1:]], f'{indent}"""']


class _Emitter:
    def __init__(self, onto: Ontology) -> None:
        self.onto = onto
        self.out: list[str] = []
        self.enum_alias: dict[tuple[str, str], str] = {}
        self.globals: list[tuple[str, str]] = [(n, "the runtime") for n in RUNTIME_NAMES]

    def w(self, *lines: str) -> None:
        self.out.extend(lines)

    # ---------------------------------------------------------------- types

    def prop_type(self, ot: ObjectType, p: Property) -> str:
        alias = self.enum_alias.get((ot.api_name, p.api_name))
        base = alias or _BASE[p.data_type][0]
        return f"list[{base}]" if p.is_array else base

    def prop_decoder(self, ot: ObjectType, p: Property) -> str:
        dec = _BASE[p.data_type][1]
        if p.enum is not None:
            dec = f"_enum_of({dec}, {self.enum_const(ot, p)})"
        return f"_list_of({dec})" if p.is_array else dec

    def encode(self, ot: ObjectType, p: Property, value: str) -> str:
        """The expression that sends `value`, refusing a value outside an enum first."""
        if p.enum is None:
            return f"_enc({value})"
        return f'_enc(_choice({value}, {self.enum_const(ot, p)}, "{ot.api_name}.{p.api_name}"))'

    @staticmethod
    def enum_const(ot: ObjectType, p: Property) -> str:
        return f"_{snake(ot.api_name).upper()}_{snake(p.api_name).rstrip('_').upper()}"

    # ---------------------------------------------------------------- sections

    def header(self) -> None:
        names = ", ".join(f"{p.name} {p.version}" for p in self.onto.packs)
        self.w(f'"""Typed client for the S2 ontology: {names}.', "")
        self.w(
            f"Generated by s2-codegen {__version__}. Do not edit: change the packs and regenerate.",
            "Needs only the Python standard library, version 3.10 or later.",
            "",
            "    onto = Ontology.connect('http://localhost:8000', token)",
        )
        first = next(iter(self.onto.object_types.values()), None)
        if first is not None:
            self.w(f"    obj = onto.{snake(first.api_name)}.get('...')")
        self.w('"""', "")
        self.w(f"# s2-codegen {__version__}")
        for p in self.onto.packs:
            self.w(f"# pack {p.name} {p.version} {p.path} sha256:{p.sha256}")
        self.w(
            "",
            "# ruff: noqa: E501",
            "",
            "from __future__ import annotations",
            "",
            "import dataclasses",
            "import datetime as _dt",
            "import decimal as _decimal",
            "import json as _json",
            "import urllib.error",
            "import urllib.parse",
            "import urllib.request",
            "from collections.abc import Callable, Iterator",
            "from typing import Any, ClassVar, Literal, Protocol",
            "",
            "PACKS: dict[str, str] = {",
            *[f"    {json.dumps(p.name)}: {json.dumps(p.version)}," for p in self.onto.packs],
            "}",
            '"""The packs this client was generated from, by name and version."""',
        )
        self.w(*RUNTIME.rstrip("\n").split("\n"))

    def enums(self) -> None:
        lines: list[str] = []
        for ot in self.onto.object_types.values():
            for p in ot.stored:
                if p.enum is None:
                    continue
                const = self.enum_const(ot, p)
                lines.append(f"{const} = {p.enum!r}")
                if _literal_ok(p.enum):
                    alias = f"{ot.api_name}{_pascal(p.api_name)}"
                    self.enum_alias[(ot.api_name, p.api_name)] = alias
                    self.globals.append((alias, f"the values of {ot.api_name}.{p.api_name}"))
                    lines.append(f"{alias} = {_lit(p.enum)}")
        if lines:
            self.w("", "", "# " + "-" * 75 + " #", "# Allowed values", "# " + "-" * 75 + " #", "", *lines)

    def object_type(self, ot: ObjectType) -> None:
        cls = ot.api_name
        fields = [(snake(p.api_name), p) for p in ot.stored]
        check_unique(
            [(n, f"property {p.api_name}") for n, p in fields]
            + [(n, "the generated client") for n in ("meta", "from_wire", "to_properties", "API_NAME")],
            f"{cls} (Python)",
        )
        self.globals += [(cls, f"object type {cls}"), (f"{cls}Objects", f"the objects of {cls}")]

        self.w("", "", "@dataclasses.dataclass(frozen=True, kw_only=True)", f"class {cls}:")
        doc = ot.description or ot.display_name
        doc += "\n\nProperties S2 does not show this reader (markings) are None."
        if ot.series:
            doc += (
                "\nTime series: "
                + ", ".join(p.api_name for p in ot.series)
                + f" (read them on {cls}Objects)."
            )
        self.w(*_doc(doc, "    "), "", f'    API_NAME: ClassVar[str] = "{cls}"', "")
        for name, p in fields:
            t = self.prop_type(ot, p)
            if p.always_present:
                self.w(f"    {name}: {t}")
            else:
                self.w(f"    {name}: {t} | None = None")
            comment = p.display_name + (f" ({p.unit})" if p.unit else "")
            if p.markings:
                comment += f"; marked {', '.join(p.markings)}"
            self.w(*_doc(comment, "    "))
        self.w(
            "    meta: ObjectMeta | None = None",
            '    """Version and times; None on an object not read from S2."""',
        )

        self.w(
            "",
            "    @classmethod",
            f"    def from_wire(cls, o: Any) -> {cls}:",
            f'        o = _check_type(o, "{cls}")',
            '        p = o.get("properties") or {}',
            f'        w = "{cls}/" + str(o.get("primary_key"))',
            "        return cls(",
        )
        for name, p in fields:
            fn = "_req" if p.always_present else "_opt"
            self.w(f'            {name}={fn}(p, "{p.api_name}", {self.prop_decoder(ot, p)}, w),')
        self.w("            meta=ObjectMeta.from_wire(o),", "        )")

        pk = snake(ot.primary_key.api_name)
        self.w(
            "",
            "    def to_properties(self) -> dict[str, Any]:",
            '        """The properties as S2 takes them in a write: the primary key and unset ones left out."""',
            "        out: dict[str, Any] = {}",
        )
        for name, p in fields:
            if p.is_primary_key:
                continue
            self.w(
                f"        if self.{name} is not None:",
                f'            out["{p.api_name}"] = {self.encode(ot, p, "self." + name)}',
            )
        self.w("        return out")
        self.object_set(ot, fields, pk)

    def object_set(self, ot: ObjectType, fields: list[tuple[str, Property]], pk: str) -> None:
        cls = ot.api_name
        key = ot.primary_key
        key_t = "int" if key.data_type == "integer" else "str"
        base = f"/v1/objects/{cls}"
        links = self.onto.links_from(cls)
        names: list[tuple[str, str]] = [(m, "the generated client") for m in _OBJECT_METHODS]
        names += [(snake(n), f"link {n}") for n, _, _ in links]
        names += [("link_" + snake(n), f"link {n}") for n, _, fwd in links if fwd]
        names += [(snake(p.api_name), f"time series {p.api_name}") for p in ot.series]
        if ot.has_positions:
            names.append(("positions", "the generated client"))
        check_unique(names, f"{cls}Objects (Python)")

        self.w("", "", f"class {cls}Objects:")
        self.w(*_doc(f"{ot.display_name} objects in S2, read and written as the token's holder.", "    "))
        self.w(
            "",
            "    def __init__(self, transport: Transport) -> None:",
            "        self._t = transport",
            "",
            f"    def get(self, {pk}: {key_t}) -> {cls}:",
            '        """404 (S2Error) when it does not exist or this reader may not see it."""',
            f'        return {cls}.from_wire(self._t.request("GET", f"{base}/{{_seg({pk})}}"))',
            "",
            f"    def page(self, *, limit: int = 100, after: {key_t} | None = None) -> list[{cls}]:",
            '        """Up to `limit` objects in primary-key order, starting after `after`."""',
            f'        reply = self._t.request("GET", "{base}", query={{"limit": limit, "after": after}})',
            f"        return [{cls}.from_wire(o) for o in reply]",
            "",
            f"    def iter_all(self, *, page_size: int = 100) -> Iterator[{cls}]:",
            '        """Every object this reader may see, a page at a time."""',
            f"        after: {key_t} | None = None",
            "        while True:",
            "            batch = self.page(limit=page_size, after=after)",
            "            yield from batch",
            "            if len(batch) < page_size:",
            "                return",
            f"            after = batch[-1].{pk}",
            "",
            f"    def put(self, obj: {cls}, *, provenance: Provenance | None = None) -> {cls}:",
            '        """Create or replace: properties left None are cleared (except ones this writer cannot see)."""',
            "        return self._write(obj, provenance, None)",
            "",
            f"    def create(self, obj: {cls}, *, provenance: Provenance | None = None) -> {cls}:",
            '        """Create only: 409 (S2Error) when it already exists."""',
            '        return self._write(obj, provenance, {"If-None-Match": "*"})',
            "",
            "    def _write(",
            f"        self, obj: {cls}, provenance: Provenance | None, headers: dict[str, str] | None",
            f"    ) -> {cls}:",
            '        body: dict[str, Any] = {"properties": obj.to_properties()}',
            "        if provenance is not None:",
            '            body["provenance"] = provenance.to_wire()',
            f'        reply = self._t.request("PUT", f"{base}/{{_seg(obj.{pk})}}", body=body, headers=headers)',
            f"        return {cls}.from_wire(reply)",
        )

        writable = [(n, p) for n, p in fields if not p.is_primary_key]
        self.w("", "    def patch(", "        self,", f"        {pk}: {key_t},", "        *,")
        for name, p in writable:
            self.w(f"        {name}: {self.prop_type(ot, p)} | None = UNSET,")
        self.w(
            "        provenance: Provenance | None = None,",
            f"    ) -> {cls}:",
            '        """Change some properties. Arguments left out keep their values; None clears one."""',
            "        props: dict[str, Any] = {}",
        )
        for name, p in writable:
            self.w(
                f"        if {name} is not UNSET:",
                f'            props["{p.api_name}"] = {self.encode(ot, p, name)}',
            )
        self.w(
            '        body: dict[str, Any] = {"properties": props}',
            "        if provenance is not None:",
            '            body["provenance"] = provenance.to_wire()',
            f'        return {cls}.from_wire(self._t.request("PATCH", f"{base}/{{_seg({pk})}}", body=body))',
            "",
            f"    def delete(self, {pk}: {key_t}, *, provenance: Provenance | None = None) -> None:",
            '        headers = {"S2-Provenance": _json.dumps(provenance.to_wire())} if provenance else None',
            f'        self._t.request("DELETE", f"{base}/{{_seg({pk})}}", headers=headers)',
        )

        for name, link, forward in links:
            other = link.target if forward else link.source
            label = link.display_name if forward else link.reverse_display_name
            self.w(
                "",
                f"    def {snake(name)}(self, {pk}: {key_t}) -> list[{other}]:",
                *_doc(f"Follow '{label}' to {other} ({link.cardinality.replace('_', ' ')}).", "        "),
                f'        reply = self._t.request("GET", f"{base}/{{_seg({pk})}}/links/{name}")',
                f"        return [{other}.from_wire(o) for o in reply]",
            )
            if forward:
                self.w(
                    "",
                    f"    def link_{snake(name)}(self, {pk}: {key_t}, target: str) -> None:",
                    *_doc(
                        f"Link this object to a {other} by '{label}'. Linking twice changes nothing.",
                        "        ",
                    ),
                    "        self._t.request(",
                    f'            "POST", f"{base}/{{_seg({pk})}}/links/{name}", body={{"target_primary_key": target}}',
                    "        )",
                )

        for p in ot.series:
            doc = p.display_name + (f" ({p.unit})" if p.unit else "") + ": the newest `limit` readings in"
            doc += " [start, end), oldest first. Default window: the last hour."
            if p.markings:
                doc += f" Marked {', '.join(p.markings)}: 404 for a reader not cleared for it."
            self.w(
                "",
                f"    def {snake(p.api_name)}(",
                f"        self, {pk}: {key_t}, *, start: _dt.datetime | str | None = None,",
                "        end: _dt.datetime | str | None = None, limit: int = 1000,",
                "    ) -> Timeseries:",
                *_doc(doc, "        "),
                '        query = {"start": _query_time(start), "end": _query_time(end), "limit": limit}',
                f'        path = f"{base}/{{_seg({pk})}}/timeseries/{p.api_name}"',
                '        return Timeseries.from_wire(self._t.request("GET", path, query=query))',
            )
        if ot.has_positions:
            self.w(
                "",
                "    def positions(",
                f"        self, {pk}: {key_t}, *, start: _dt.datetime | str | None = None,",
                "        end: _dt.datetime | str | None = None, limit: int = 1000,",
                "    ) -> list[Position]:",
                '        """Positions from telemetry, oldest first. Default window: the last hour."""',
                '        query = {"start": _query_time(start), "end": _query_time(end), "limit": limit}',
                f'        reply = self._t.request("GET", f"{base}/{{_seg({pk})}}/positions", query=query)',
                '        return [Position.from_wire(p) for p in reply.get("points", [])]',
            )

    # ---------------------------------------------------------------- actions

    def schema_type(self, schema: Any) -> str:
        if not isinstance(schema, dict):
            return "Any"
        if (
            "enum" in schema
            and isinstance(schema["enum"], list)
            and schema["enum"]
            and _literal_ok(tuple(schema["enum"]))
        ):
            return _lit(tuple(schema["enum"]))
        kind = schema.get("type")
        if isinstance(kind, list):
            parts = [self.schema_type({**schema, "type": k}) for k in kind]
            return " | ".join(dict.fromkeys(parts))
        if kind == "array":
            return f"list[{self.schema_type(schema.get('items'))}]"
        return {
            "string": "str",
            "integer": "int",
            "number": "float",
            "boolean": "bool",
            "object": "dict[str, Any]",
            "null": "None",
        }.get(kind, "Any")

    def action(self, a: ActionType) -> None:
        props: dict[str, Any] = a.parameters.get("properties") or {}
        required = set(a.parameters.get("required") or [])
        args = [(snake(n), n) for n in props]
        check_unique(
            [(s, f"parameter {n}") for s, n in args]
            + [(n, "the generated client") for n in ("self", "rationale", "idempotency_key")],
            f"action {a.api_name} (Python)",
        )
        method = snake(a.api_name)
        self.w("", f"    def {method}(", "        self,", "        *,")
        ordered = [x for x in args if x[1] in required] + [x for x in args if x[1] not in required]
        for s, n in ordered:
            t = self.schema_type(props[n])
            self.w(f"        {s}: {t}," if n in required else f"        {s}: {t} | None = None,")
        self.w(
            "        rationale: str | None = None,",
            "        idempotency_key: str | None = None,",
            "    ) -> ActionExecution:",
        )
        doc = (a.description or a.display_name).strip()
        notes = []
        if a.requires_approval:
            notes.append("Needs a second person's approval: S2 answers with a pending execution.")
        if a.agent_access == "propose":
            notes.append("Agents may propose it; they must give a rationale.")
        notes.append(
            "S2 refuses it (S2Error 403) when its policy does, and changes nothing (409) when it fails."
        )
        self.w(*_doc(doc + "\n\n" + "\n".join(notes), "        "))

        def send(s: str, n: str) -> str:
            enum = _schema_enum(props[n])
            if enum is None:
                return f"_enc({s})"
            return f'_enc(_choice({s}, {enum!r}, "{a.api_name}.{n}"))'

        self.w("        params: dict[str, Any] = {")
        for s, n in ordered:
            if n in required:
                self.w(f'            "{n}": {send(s, n)},')
        self.w("        }")
        for s, n in ordered:
            if n not in required:
                self.w(f"        if {s} is not None:", f'            params["{n}"] = {send(s, n)}')
        self.w(f'        return _apply(self._t, "{a.api_name}", params, rationale, idempotency_key)')

    def actions(self) -> None:
        check_unique([(snake(a.api_name), f"action {a.api_name}") for a in self.onto.action_types], "Actions")
        self.w(
            "",
            "",
            "class Actions:",
            '    """The ontology\'s actions. Each runs, or is refused, under S2\'s policy and is audited."""',
            "",
            "    def __init__(self, transport: Transport) -> None:",
            "        self._t = transport",
        )
        for a in self.onto.action_types:
            self.action(a)

    def root(self) -> None:
        attrs = [(snake(ot.api_name), ot.api_name) for ot in self.onto.object_types.values()]
        check_unique(
            [(s, f"object type {n}") for s, n in attrs]
            + [(n, "the generated client") for n in ("actions", "transport", "connect")],
            "Ontology (Python)",
        )
        self.w(
            "",
            "",
            "class Ontology:",
            '    """Every object type and action in the packs, over one transport."""',
            "",
            "    def __init__(self, transport: Transport) -> None:",
            "        self.transport = transport",
            "        self.actions = Actions(transport)",
        )
        for s, n in attrs:
            self.w(f"        self.{s} = {n}Objects(transport)")
        self.w(
            "",
            "    @classmethod",
            "    def connect(cls, base_url: str, token: str | Callable[[], str], *, timeout: float = 30.0) -> Ontology:",
            "        return cls(HttpTransport(base_url, token, timeout=timeout))",
        )

    def run(self) -> str:
        if not self.onto.object_types and not self.onto.action_types:
            raise PackError("the packs define no object types and no actions")
        self.header()
        self.enums()
        for ot in self.onto.object_types.values():
            self.object_type(ot)
        self.actions()
        self.root()
        check_unique(self.globals, "module (Python)")
        return "\n".join(self.out).rstrip() + "\n"


def generate(onto: Ontology) -> str:
    return _Emitter(onto).run()
