"""Write a typed TypeScript client for an ontology.

One module, no dependencies: it uses `fetch`. Property names stay as the packs spell
them (camelCase), and objects keep S2's wire shape, so the types describe exactly what
S2 sends. Reads are checked against the packs: a wrong object type, a missing required
property or a value outside an enum throws ContractError.
"""

from __future__ import annotations

import json
from typing import Any

from . import __version__
from .model import ObjectType, Ontology, PackError, Property, check_unique

RUNTIME = """
// ------------------------------------------------------------------------- //
// Runtime (the same in every generated client)
// ------------------------------------------------------------------------- //

/** S2 refused or failed a request. `status` is the HTTP status, 0 when S2 was not reached. */
export class S2Error extends Error {
  readonly status: number;
  readonly detail: Record<string, unknown>;

  constructor(status: number, message: string, detail: Record<string, unknown> = {}) {
    super(status ? `S2 HTTP ${status}: ${message}` : `S2: ${message}`);
    this.name = "S2Error";
    this.status = status;
    this.detail = detail;
  }

  /** Why a policy refused, when it says. */
  get reasons(): string[] {
    const reasons = this.detail.reasons;
    return Array.isArray(reasons) ? reasons.map(String) : [];
  }
}

/** S2 answered with something the packs this client was generated from do not allow. */
export class ContractError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ContractError";
  }
}

export type Query = Record<string, string | number | undefined | null>;

export interface RequestOptions {
  query?: Query;
  body?: unknown;
  headers?: Record<string, string>;
}

export interface Transport {
  request(method: string, path: string, options?: RequestOptions): Promise<unknown>;
}

export interface HttpTransportOptions {
  baseUrl: string;
  /** The bearer token, fetched for each request. */
  token: () => string | null | undefined | Promise<string | null | undefined>;
  fetch?: typeof fetch;
}

export function httpTransport(options: HttpTransportOptions): Transport {
  const base = options.baseUrl.replace(/\\/+$/, "");
  const fetcher = options.fetch ?? ((...args: Parameters<typeof fetch>) => fetch(...args));
  return {
    async request(method, path, { query, body, headers } = {}) {
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries(query ?? {})) if (v !== undefined && v !== null) q.set(k, String(v));
      const url = base + path + (q.size ? `?${q}` : "");
      const token = await options.token();
      const sent: Record<string, string> = { Accept: "application/json", ...(headers ?? {}) };
      if (token) sent.Authorization = `Bearer ${token}`;
      if (body !== undefined) sent["Content-Type"] = "application/json";
      let response: Response;
      try {
        response = await fetcher(url, { method, headers: sent, body: body === undefined ? undefined : JSON.stringify(body) });
      } catch (e) {
        throw new S2Error(0, `cannot reach ${url}: ${String(e)}`);
      }
      const text = await response.text();
      if (!response.ok) throw httpError(response.status, text, response.statusText);
      return text ? JSON.parse(text) : null;
    },
  };
}

function httpError(status: number, text: string, statusText: string): S2Error {
  let detail: unknown = text;
  try {
    detail = (JSON.parse(text) as { detail?: unknown }).detail ?? text;
  } catch {
    // not JSON
  }
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const d = detail as Record<string, unknown>;
    return new S2Error(status, String(d.message ?? JSON.stringify(d)), d);
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { msg?: string; loc?: unknown[] };
    const where = Array.isArray(first.loc) ? first.loc.slice(1).join(".") : "";
    return new S2Error(status, `${where ? `${where}: ` : ""}${first.msg ?? "invalid request"}`);
  }
  return new S2Error(status, typeof detail === "string" && detail ? detail : statusText || `HTTP ${status}`);
}

/** @internal */
export const seg = (v: string | number) => encodeURIComponent(String(v));

export interface GeoPoint {
  type: "Point";
  /** [lon, lat] or [lon, lat, alt]: WGS 84 degrees, metres. */
  coordinates: [number, number] | [number, number, number];
}

export interface GeoJsonGeometry {
  type: string;
  [key: string]: unknown;
}

/** An object as S2 sends it. */
export interface S2Object<T extends string, P> {
  object_type: T;
  primary_key: string;
  properties: P;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface Provenance {
  dataset: string;
  snapshot_id: string;
  branch?: string;
  run_id?: string;
}

export interface SeriesQuery {
  start?: string;
  end?: string;
  limit?: number;
}

export interface Timeseries {
  object_type: string;
  primary_key: string;
  property: string;
  metric: string;
  unit: string | null;
  points: { time: string; value: number }[];
}

export interface Position {
  time: string;
  lon: number;
  lat: number;
  alt_m: number | null;
  heading_deg: number | null;
  speed_mps: number | null;
}

export type ExecutionStatus = "pending_approval" | "rejected" | "succeeded" | "failed";

export interface ActionExecution {
  id: string;
  action: string;
  action_type_version: number;
  status: ExecutionStatus;
  parameters: Record<string, unknown>;
  actor_type: string;
  actor_id: string;
  on_behalf_of?: string | null;
  rationale?: string | null;
  approved_by: string | null;
  policy_decision_id: string | null;
  error: Record<string, unknown> | null;
  created_at: string;
  completed_at: string | null;
  writebacks: {
    id: string;
    connector: string;
    operation: string;
    payload: Record<string, unknown>;
    status: string;
    attempts: number;
    delivered_at: string | null;
  }[];
}

export interface ApplyOptions {
  /** Why. Shown to the approver and kept in the audit log. Required from agents. */
  rationale?: string;
  /** Makes retries safe: a replay returns the first answer. */
  idempotencyKey?: string;
}

/** @internal */
export interface Shape {
  required: string[];
  enums: Record<string, readonly unknown[]>;
}

/** @internal Used by createOntology. */
export function decode<T extends string, P>(value: unknown, type: T, shape: Shape): S2Object<T, P> {
  const o = value as S2Object<T, Record<string, unknown>> | null;
  if (!o || typeof o !== "object" || o.object_type !== type) {
    throw new ContractError(`expected a ${type} object, S2 sent ${JSON.stringify((o as { object_type?: unknown } | null)?.object_type ?? o)}`);
  }
  const where = `${type}/${o.primary_key}`;
  const props = o.properties ?? {};
  for (const name of shape.required) {
    if (props[name] === undefined || props[name] === null) throw new ContractError(`${where}.${name}: required, but S2 sent none`);
  }
  for (const [name, allowed] of Object.entries(shape.enums)) {
    const v = props[name];
    if (v === undefined || v === null) continue;
    for (const item of Array.isArray(v) ? v : [v]) {
      if (!allowed.includes(item)) throw new ContractError(`${where}.${name}: expected one of ${JSON.stringify(allowed)}, S2 sent ${JSON.stringify(item)}`);
    }
  }
  return o as S2Object<T, P>;
}

/** @internal Used by createOntology. */
export function decodeExecution(value: unknown): ActionExecution {
  const e = value as ActionExecution | null;
  if (!e || typeof e !== "object" || !["pending_approval", "rejected", "succeeded", "failed"].includes(e.status)) {
    throw new ContractError(`expected an action execution, S2 sent ${JSON.stringify(value)?.slice(0, 80)}`);
  }
  return e;
}

/** @internal Used by createOntology. */
export function objectSet<T extends string, P, W>(t: Transport, type: T, shape: Shape) {
  const base = `/v1/objects/${type}`;
  const one = (v: unknown) => decode<T, P>(v, type, shape);
  const write = async (key: string | number, properties: W, provenance?: Provenance, headers?: Record<string, string>) =>
    one(await t.request("PUT", `${base}/${seg(key)}`, { body: { properties, ...(provenance ? { provenance } : {}) }, headers }));
  return {
    /** 404 (S2Error) when it does not exist or this reader may not see it. */
    get: async (key: string | number) => one(await t.request("GET", `${base}/${seg(key)}`)),
    /** Up to `limit` objects in primary-key order, starting after `after`. */
    page: async (options: { limit?: number; after?: string | number } = {}) =>
      ((await t.request("GET", base, { query: { limit: options.limit ?? 100, after: options.after } })) as unknown[]).map(one),
    /** Create or replace: properties left out are cleared (except ones this writer cannot see). */
    put: (key: string | number, properties: W, provenance?: Provenance) => write(key, properties, provenance),
    /** Create only: 409 (S2Error) when it already exists. */
    create: (key: string | number, properties: W, provenance?: Provenance) => write(key, properties, provenance, { "If-None-Match": "*" }),
    /** Change some properties; null clears one, properties left out keep their values. */
    patch: async (key: string | number, properties: { [K in keyof W]?: W[K] | null }, provenance?: Provenance) =>
      one(await t.request("PATCH", `${base}/${seg(key)}`, { body: { properties, ...(provenance ? { provenance } : {}) } })),
    delete: async (key: string | number, provenance?: Provenance) => {
      await t.request("DELETE", `${base}/${seg(key)}`, { headers: provenance ? { "S2-Provenance": JSON.stringify(provenance) } : undefined });
    },
  };
}

/** @internal Used by createOntology. */
export function follow<T extends string, P>(t: Transport, from: string, link: string, type: T, shape: Shape) {
  return async (key: string | number) =>
    ((await t.request("GET", `/v1/objects/${from}/${seg(key)}/links/${link}`)) as unknown[]).map((v) => decode<T, P>(v, type, shape));
}

/** @internal Used by createOntology. */
export function linker(t: Transport, from: string, link: string) {
  return async (key: string | number, target: string) => {
    await t.request("POST", `/v1/objects/${from}/${seg(key)}/links/${link}`, { body: { target_primary_key: target } });
  };
}

/** @internal Used by createOntology. */
export function series(t: Transport, type: string, property: string) {
  return async (key: string | number, q: SeriesQuery = {}) =>
    (await t.request("GET", `/v1/objects/${type}/${seg(key)}/timeseries/${property}`, { query: { ...q } })) as Timeseries;
}

/** @internal Used by createOntology. */
export function positions(t: Transport, type: string) {
  return async (key: string | number, q: SeriesQuery = {}) =>
    ((await t.request("GET", `/v1/objects/${type}/${seg(key)}/positions`, { query: { ...q } })) as { points: Position[] }).points;
}

/** @internal Used by createOntology. */
export async function apply(t: Transport, action: string, parameters: unknown, options: ApplyOptions = {}): Promise<ActionExecution> {
  const body = { parameters, ...(options.rationale !== undefined ? { rationale: options.rationale } : {}) };
  const headers = options.idempotencyKey !== undefined ? { "Idempotency-Key": options.idempotencyKey } : undefined;
  return decodeExecution(await t.request("POST", `/v1/actions/${seg(action)}/apply`, { body, headers }));
}
"""

RUNTIME_NAMES = {
    "S2Error", "ContractError", "Query", "RequestOptions", "Transport", "HttpTransportOptions",
    "httpTransport", "GeoPoint", "GeoJsonGeometry", "S2Object", "Provenance", "SeriesQuery",
    "Timeseries", "Position", "ExecutionStatus", "ActionExecution", "ApplyOptions", "PACKS",
    "createOntology", "Ontology", "SHAPES",
}  # fmt: skip

_BASE = {
    "string": "string",
    "media_ref": "string",
    "integer": "number",
    "double": "number",
    "decimal": "number | string",
    "boolean": "boolean",
    "date": "string",
    "timestamp": "string",
    "json": "unknown",
    "geopoint": "GeoPoint",
    "geoshape": "GeoJsonGeometry",
}


def _lit(values: tuple[Any, ...] | list[Any]) -> str:
    return " | ".join(json.dumps(v) for v in values)


def _doc(text: str | None, indent: str) -> list[str]:
    if not text:
        return []
    lines = text.replace("*/", "* /").strip().splitlines()
    if len(lines) == 1:
        return [f"{indent}/** {lines[0]} */"]
    return [f"{indent}/**", *[f"{indent} * {ln}".rstrip() for ln in lines], f"{indent} */"]


class _Emitter:
    def __init__(self, onto: Ontology) -> None:
        self.onto = onto
        self.out: list[str] = []
        self.globals: list[tuple[str, str]] = [(n, "the runtime") for n in RUNTIME_NAMES]

    def w(self, *lines: str) -> None:
        self.out.extend(lines)

    def prop_type(self, ot: ObjectType, p: Property) -> str:
        base = (
            f"{ot.api_name}{p.api_name[:1].upper()}{p.api_name[1:]}"
            if p.enum is not None
            else _BASE[p.data_type]
        )
        if p.is_array:
            return f"({base})[]" if "|" in base else f"{base}[]"
        return base

    def schema_type(self, schema: Any) -> str:
        if not isinstance(schema, dict):
            return "unknown"
        if isinstance(schema.get("enum"), list) and schema["enum"]:
            return _lit(schema["enum"])
        kind = schema.get("type")
        if isinstance(kind, list):
            return " | ".join(dict.fromkeys(self.schema_type({**schema, "type": k}) for k in kind))
        if kind == "array":
            item = self.schema_type(schema.get("items"))
            return f"({item})[]" if "|" in item else f"{item}[]"
        return {
            "string": "string",
            "integer": "number",
            "number": "number",
            "boolean": "boolean",
            "object": "Record<string, unknown>",
            "null": "null",
        }.get(kind, "unknown")

    def header(self) -> None:
        names = ", ".join(f"{p.name} {p.version}" for p in self.onto.packs)
        self.w(
            f"// Typed client for the S2 ontology: {names}.",
            f"// Generated by s2-codegen {__version__}. Do not edit: change the packs and regenerate.",
            f"// s2-codegen {__version__}",
            *[f"// pack {p.name} {p.version} {p.path} sha256:{p.sha256}" for p in self.onto.packs],
            "",
            "/* eslint-disable */",
            "",
            "/** The packs this client was generated from, by name and version. */",
            "export const PACKS = {",
            *[f"  {json.dumps(p.name)}: {json.dumps(p.version)}," for p in self.onto.packs],
            "} as const;",
        )
        self.w(*RUNTIME.rstrip("\n").split("\n"))

    def object_type(self, ot: ObjectType) -> None:
        name = ot.api_name
        self.globals += [
            (name, f"object type {name}"),
            (f"{name}Properties", f"object type {name}"),
            (f"{name}Write", f"object type {name}"),
        ]
        stored = ot.stored
        self.w("", "// " + "-" * 73 + " //", f"// {name}", "// " + "-" * 73 + " //", "")
        for p in stored:
            if p.enum is not None:
                alias = f"{name}{p.api_name[:1].upper()}{p.api_name[1:]}"
                self.globals.append((alias, f"the values of {name}.{p.api_name}"))
                self.w(f"export type {alias} = {_lit(p.enum)};")

        doc = (
            ot.description or ot.display_name
        ) + "\nProperties S2 does not show this reader (markings) are absent."
        if ot.series:
            doc += "\nTime series: " + ", ".join(p.api_name for p in ot.series) + "."
        self.w(*_doc(doc, ""), f"export interface {name}Properties {{")
        for p in stored:
            comment = p.display_name + (f" ({p.unit})" if p.unit else "")
            if p.markings:
                comment += f"; marked {', '.join(p.markings)}"
            self.w(*_doc(comment, "  "))
            opt = "" if p.always_present else "?"
            self.w(f"  {p.api_name}{opt}: {self.prop_type(ot, p)};")
        self.w("}", "")
        writable = [p for p in stored if not p.is_primary_key]
        self.w(
            "/** What a write sends: the primary key goes in the path. */", f"export interface {name}Write {{"
        )
        for p in writable:
            opt = "" if p.is_required else "?"
            self.w(f"  {p.api_name}{opt}: {self.prop_type(ot, p)};")
        self.w("}", "", f'export type {name} = S2Object<"{name}", {name}Properties>;')

    def shapes(self) -> None:
        self.w("", "const SHAPES = {")
        for ot in self.onto.object_types.values():
            required = [p.api_name for p in ot.stored if p.always_present]
            enums = {p.api_name: list(p.enum) for p in ot.stored if p.enum is not None}
            self.w(f"  {ot.api_name}: {{ required: {json.dumps(required)}, enums: {json.dumps(enums)} }},")
        self.w("} satisfies Record<string, Shape>;")

    def object_sets(self) -> list[str]:
        lines = []
        for ot in self.onto.object_types.values():
            name = ot.api_name
            links = self.onto.links_from(name)
            check_unique([(n, f"link {n}") for n, _, _ in links], f"{name} links (TypeScript)")
            lines.append(f"    {name}: {{")
            lines.append(
                f'      ...objectSet<"{name}", {name}Properties, {name}Write>(t, "{name}", SHAPES.{name}),'
            )
            if links:
                lines.append("      links: {")
                for n, link, forward in links:
                    other = link.target if forward else link.source
                    lines.append(
                        f'        {n}: follow<"{other}", {other}Properties>(t, "{name}", "{n}", "{other}", SHAPES.{other}),'
                    )
                lines.append("      },")
                forwards = [(n, link) for n, link, fwd in links if fwd]
                if forwards:
                    lines.append("      link: {")
                    lines += [f'        {n}: linker(t, "{name}", "{n}"),' for n, _ in forwards]
                    lines.append("      },")
            if ot.series:
                lines.append("      series: {")
                lines += [f'        {p.api_name}: series(t, "{name}", "{p.api_name}"),' for p in ot.series]
                lines.append("      },")
            if ot.has_positions:
                lines.append(f'      positions: positions(t, "{name}"),')
            lines.append("    },")
        return lines

    def actions(self) -> list[str]:
        lines = []
        for a in self.onto.action_types:
            params = f"{a.api_name[:1].upper()}{a.api_name[1:]}Params"
            self.globals.append((params, f"action {a.api_name}"))
            props: dict[str, Any] = a.parameters.get("properties") or {}
            required = set(a.parameters.get("required") or [])
            self.w(
                "",
                *_doc(f"Parameters of {a.api_name}: {a.display_name}.", ""),
                f"export interface {params} {{",
            )
            for n, schema in props.items():
                if isinstance(schema, dict) and schema.get("description"):
                    self.w(*_doc(schema["description"], "  "))
                self.w(f"  {n}{'' if n in required else '?'}: {self.schema_type(schema)};")
            self.w("}")
            doc = (a.description or a.display_name).strip()
            if a.requires_approval:
                doc += "\nNeeds a second person's approval: S2 answers with a pending execution."
            if a.agent_access == "propose":
                doc += "\nAgents may propose it; they must give a rationale."
            lines += _doc(doc, "    ")
            lines.append(
                f"    {a.api_name}: (parameters: {params}, options?: ApplyOptions) => "
                f'apply(t, "{a.api_name}", parameters, options),'
            )
        return lines

    def run(self) -> str:
        if not self.onto.object_types and not self.onto.action_types:
            raise PackError("the packs define no object types and no actions")
        self.header()
        for ot in self.onto.object_types.values():
            self.object_type(ot)
        self.shapes()
        sets = self.object_sets()
        acts = self.actions()
        self.w(
            "",
            "/** Every object type and action in the packs, over one transport. */",
            "export function createOntology(t: Transport) {",
            "  return {",
            "    transport: t,",
            "    objects: {",
            *sets,
            "    },",
            "    actions: {",
            *acts,
            "    },",
            "  };",
            "}",
            "",
            "export type Ontology = ReturnType<typeof createOntology>;",
        )
        check_unique(self.globals, "module (TypeScript)")
        return "\n".join(self.out).rstrip() + "\n"


def generate(onto: Ontology) -> str:
    return _Emitter(onto).run()
