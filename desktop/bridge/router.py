"""Declarative HTTP route registry for the HUGUR Desktop Loopback Bridge.

Replaces monolithic if/elif dispatch chains in ``PAIBridgeHandler`` with a
centralized, declarative route registry that enforces:
  1. Origin / Host loopback request validation (``_validate_request``)
  2. Constant-time API bearer token verification (``_validate_api_token``)
  3. Per-route JSON payload byte limits (``_read_json_body``)
  4. Centralized workspace boundary policy enforcement (``_enforce_workspace_boundary``)

before invoking any domain route handler.
"""

from __future__ import annotations

import sys
import threading
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .contracts import (
    ContractValidationError,
    validate_payload,
    validate_query_params,
)
from .logging_store import _log

sys.dont_write_bytecode = True

RouteHandler = Callable[[Any, "RouteContext"], None]
RouteMatcher = Callable[[str], bool]
LazyNamespaceLoader = Callable[["RouteRegistry"], Any]


@dataclass
class RouteContext:
    """Normalized request context passed to domain route handlers."""

    method: str
    path: str
    query_params: dict[str, list[str]] = field(default_factory=dict)
    body: dict[str, Any] | None = None
    parsed_url: urllib.parse.ParseResult | None = None
    validated_body: Any = None
    validated_query: Any = None


@dataclass(frozen=True)
class RouteSpec:
    """Declarative specification for a single bridge HTTP route."""

    method: str
    pattern: str
    handler: RouteHandler
    namespace: str
    matcher: RouteMatcher
    exact: bool = True
    require_token: bool | None = None
    enforce_workspace: bool | None = None
    parse_json_body: bool = False
    max_body_bytes: int | Callable[[], int] | None = None
    request_schema: type[Any] | None = None
    query_schema: type[Any] | None = None
    response_schema: type[Any] | None = None


@dataclass(frozen=True)
class _LazyNamespaceSpec:
    """Declarative prefix/exact-path rule for lazily loading a route namespace."""

    namespace: str
    loader: LazyNamespaceLoader
    exact_paths: frozenset[str] = frozenset()
    prefixes: tuple[str, ...] = ()
    methods: frozenset[str] | None = None
    match_all_non_api: bool = False


class RouteRegistry:
    """Declarative route registry with centralized security pre-dispatch."""

    def __init__(self) -> None:
        self._exact_routes: dict[tuple[str, str], RouteSpec] = {}
        self._dynamic_routes: dict[str, list[RouteSpec]] = {}
        self._all_routes: list[RouteSpec] = []
        self._lazy_namespaces: list[_LazyNamespaceSpec] = []
        self._loaded_namespaces: set[str] = set()
        self._lazy_lock = threading.RLock()

    def register_lazy_namespace(
        self,
        namespace: str,
        loader: LazyNamespaceLoader,
        *,
        prefixes: tuple[str, ...] = (),
        exact_paths: tuple[str, ...] = (),
        methods: tuple[str, ...] | None = None,
        match_all_non_api: bool = False,
    ) -> None:
        """Register a deferred route namespace loaded on first matching request or enumeration."""
        norm_methods = (
            frozenset(m.upper() for m in methods) if methods is not None else None
        )
        self._lazy_namespaces.append(
            _LazyNamespaceSpec(
                namespace=namespace,
                loader=loader,
                exact_paths=frozenset(exact_paths),
                prefixes=tuple(prefixes),
                methods=norm_methods,
                match_all_non_api=match_all_non_api,
            )
        )

    def _load_namespace(self, entry: _LazyNamespaceSpec) -> None:
        if entry.namespace in self._loaded_namespaces:
            return
        with self._lazy_lock:
            if entry.namespace in self._loaded_namespaces:
                return
            entry.loader(self)
            self._loaded_namespaces.add(entry.namespace)

    def ensure_all_loaded(self) -> None:
        """Materialize all deferred route namespaces (e.g. for route enumeration)."""
        if len(self._loaded_namespaces) >= len(self._lazy_namespaces):
            return
        for entry in list(self._lazy_namespaces):
            self._load_namespace(entry)

    def register(
        self,
        method: str,
        pattern: str,
        handler: RouteHandler,
        *,
        namespace: str = "core",
        matcher: RouteMatcher | None = None,
        require_token: bool | None = None,
        enforce_workspace: bool | None = None,
        parse_json_body: bool | None = None,
        max_body_bytes: int | Callable[[], int] | None = None,
        request_schema: type[Any] | None = None,
        query_schema: type[Any] | None = None,
        response_schema: type[Any] | None = None,
    ) -> RouteSpec:
        """Register an exact or custom-matched route."""
        norm_method = method.upper()
        is_exact = matcher is None
        effective_matcher = (
            matcher if matcher is not None else (lambda p, target=pattern: p == target)
        )
        if parse_json_body is None:
            parse_json_body = norm_method in ("POST", "PUT", "PATCH")

        spec = RouteSpec(
            method=norm_method,
            pattern=pattern,
            handler=handler,
            namespace=namespace,
            matcher=effective_matcher,
            exact=is_exact,
            require_token=require_token,
            enforce_workspace=enforce_workspace,
            parse_json_body=parse_json_body,
            max_body_bytes=max_body_bytes,
            request_schema=request_schema,
            query_schema=query_schema,
            response_schema=response_schema,
        )
        if is_exact:
            key = (norm_method, pattern)
            prev = self._exact_routes.get(key)
            self._exact_routes[key] = spec
            if prev is not None:
                for idx, existing in enumerate(self._all_routes):
                    if existing is prev:
                        self._all_routes[idx] = spec
                        return spec
        else:
            self._dynamic_routes.setdefault(norm_method, []).append(spec)
        self._all_routes.append(spec)
        return spec

    def register_paths(
        self,
        method: str,
        paths: tuple[str, ...] | list[str],
        handler: RouteHandler,
        *,
        namespace: str = "core",
        require_token: bool | None = None,
        enforce_workspace: bool | None = None,
        parse_json_body: bool | None = None,
        max_body_bytes: int | Callable[[], int] | None = None,
        request_schema: type[Any] | None = None,
        query_schema: type[Any] | None = None,
        response_schema: type[Any] | None = None,
    ) -> None:
        """Register multiple exact paths pointing to the same handler."""
        for p in paths:
            self.register(
                method,
                p,
                handler,
                namespace=namespace,
                require_token=require_token,
                enforce_workspace=enforce_workspace,
                parse_json_body=parse_json_body,
                max_body_bytes=max_body_bytes,
                request_schema=request_schema,
                query_schema=query_schema,
                response_schema=response_schema,
            )

    def _match_loaded(self, norm_method: str, path: str) -> RouteSpec | None:
        exact = self._exact_routes.get((norm_method, path))
        if exact is not None:
            return exact
        for spec in self._dynamic_routes.get(norm_method, ()):
            if spec.matcher(path):
                return spec
        return None

    def match(self, method: str, path: str) -> RouteSpec | None:
        """Resolve a registered RouteSpec for ``(method, path)``, loading matching lazy namespaces on demand."""
        norm_method = method.upper()
        found = self._match_loaded(norm_method, path)
        if found is not None:
            return found

        if len(self._loaded_namespaces) < len(self._lazy_namespaces):
            candidates: list[tuple[int, int, _LazyNamespaceSpec]] = []
            for entry in self._lazy_namespaces:
                if entry.namespace in self._loaded_namespaces:
                    continue
                if entry.methods is not None and norm_method not in entry.methods:
                    continue
                if path in entry.exact_paths:
                    candidates.append((0, -len(path), entry))
                    continue
                best_prefix = 0
                for prefix in entry.prefixes:
                    if path.startswith(prefix) and len(prefix) > best_prefix:
                        best_prefix = len(prefix)
                if best_prefix > 0:
                    candidates.append((1, -best_prefix, entry))
                    continue
                if entry.match_all_non_api and not path.startswith("/api/"):
                    candidates.append((2, 0, entry))
            if candidates:
                candidates.sort(key=lambda item: (item[0], item[1]))
                for _, _, entry in candidates:
                    self._load_namespace(entry)
                    found = self._match_loaded(norm_method, path)
                    if found is not None:
                        return found
        return None

    def list_routes(self, method: str | None = None) -> list[RouteSpec]:
        """Return registered routes, optionally filtered by HTTP method."""
        self.ensure_all_loaded()
        if method is None:
            return list(self._all_routes)
        norm = method.upper()
        return [r for r in self._all_routes if r.method == norm]

    def namespaces(self) -> list[str]:
        """Return sorted unique domain namespaces registered in this router."""
        self.ensure_all_loaded()
        return sorted({r.namespace for r in self._all_routes})

    def dispatch(self, req_handler: Any, method: str) -> None:
        """Centralized security pre-dispatch and route invocation."""
        norm_method = method.upper()
        if not req_handler._validate_request():
            return

        parsed_url = urllib.parse.urlparse(req_handler.path)
        path = parsed_url.path
        query_params = urllib.parse.parse_qs(parsed_url.query)

        spec = self.match(norm_method, path)

        # 1. Centralized token enforcement (FINDING-01)
        needs_token = (
            spec.require_token
            if (spec is not None and spec.require_token is not None)
            else (
                path.startswith("/api/")
                or (norm_method == "GET" and path.startswith("/generated_images/"))
            )
        )
        if needs_token:
            if not req_handler._validate_api_token():
                return

        # 2. Centralized payload limit & JSON body parsing
        body: dict[str, Any] | None = None
        should_parse_body = (
            spec.parse_json_body
            if spec is not None
            else (norm_method in ("POST", "PUT", "PATCH"))
        ) or (
            norm_method == "DELETE"
            and (
                spec is None
                or spec.parse_json_body
                or req_handler.headers.get("Content-Length") is not None
            )
        )
        if should_parse_body:
            if spec is not None and spec.max_body_bytes is not None:
                limit = (
                    spec.max_body_bytes()
                    if callable(spec.max_body_bytes)
                    else spec.max_body_bytes
                )
                body = req_handler._read_json_body(max_bytes=limit)
            else:
                body = req_handler._read_json_body()
            if body is None:
                return

        # 3. Centralized workspace boundary enforcement
        needs_workspace = (
            spec.enforce_workspace
            if (spec is not None and spec.enforce_workspace is not None)
            else path.startswith("/api/")
        )
        if needs_workspace:
            if not req_handler._enforce_workspace_boundary(
                norm_method, path, query_params=query_params, body=body
            ):
                return

        if spec is None:
            req_handler._send_error_response(404, f"Not Found: {path}")
            return

        # 4. Centralized declarative schema validation & defensive handler dispatch
        try:
            validated_query = (
                validate_query_params(spec.query_schema, query_params)
                if spec.query_schema is not None
                else None
            )
            validated_body = (
                validate_payload(spec.request_schema, body if body is not None else {})
                if spec.request_schema is not None
                else None
            )
            ctx = RouteContext(
                method=norm_method,
                path=path,
                query_params=query_params,
                body=body,
                parsed_url=parsed_url,
                validated_body=validated_body,
                validated_query=validated_query,
            )
            spec.handler(req_handler, ctx)
        except ContractValidationError as exc:
            if not getattr(req_handler, "_response_started", False):
                field_errs = [fe.to_dict() for fe in exc.field_errors]
                try:
                    req_handler._send_error_response(
                        400,
                        exc.message,
                        error_code=exc.error_code,
                        field_errors=field_errs,
                    )
                except TypeError:
                    req_handler._send_json(exc.to_response_dict(), status=400)
        except Exception:
            _log.exception(
                "Unhandled exception in bridge route %s %s", norm_method, path
            )
            if not getattr(req_handler, "_response_started", False):
                try:
                    req_handler._send_error_response(
                        500,
                        "Internal server error.",
                        error_code="internal_error",
                    )
                except TypeError:
                    req_handler._send_error_response(500, "Internal server error.")
