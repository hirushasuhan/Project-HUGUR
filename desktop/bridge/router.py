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

sys.dont_write_bytecode = True

RouteHandler = Callable[[Any, "RouteContext"], None]
RouteMatcher = Callable[[str], bool]
RouteNamespaceLoader = Callable[["RouteRegistry"], None]


def _path_matches_prefix(path: str, prefix: str) -> bool:
    if prefix.endswith("/"):
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + "/")


@dataclass(frozen=True)
class _LazyNamespaceEntry:
    namespace: str
    loader: RouteNamespaceLoader
    prefixes: tuple[str, ...] = ()
    exact_paths: frozenset[str] = frozenset()
    fallback: bool = False


@dataclass
class RouteContext:
    """Normalized request context passed to domain route handlers."""

    method: str
    path: str
    query_params: dict[str, list[str]] = field(default_factory=dict)
    body: dict[str, Any] | None = None
    parsed_url: urllib.parse.ParseResult | None = None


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


class RouteRegistry:
    """Declarative route registry with centralized security pre-dispatch."""

    def __init__(self) -> None:
        self._exact_routes: dict[tuple[str, str], RouteSpec] = {}
        self._dynamic_routes: dict[str, list[RouteSpec]] = {}
        self._all_routes: list[RouteSpec] = []
        self._lazy_namespaces: dict[str, _LazyNamespaceEntry] = {}
        self._loaded_namespaces: set[str] = set()
        self._lazy_lock = threading.RLock()

    def register_lazy_namespace(
        self,
        namespace: str,
        loader: RouteNamespaceLoader,
        *,
        prefixes: tuple[str, ...] = (),
        exact_paths: tuple[str, ...] = (),
        fallback: bool = False,
    ) -> None:
        """Register a deferred route namespace loader matched by exact paths, prefixes, or non-/api/ fallback."""
        with self._lazy_lock:
            if namespace in self._loaded_namespaces:
                return
            self._lazy_namespaces[namespace] = _LazyNamespaceEntry(
                namespace=namespace,
                loader=loader,
                prefixes=tuple(prefixes),
                exact_paths=frozenset(exact_paths),
                fallback=bool(fallback),
            )

    def _ensure_namespace_loaded(self, namespace: str) -> None:
        if namespace in self._loaded_namespaces:
            return
        with self._lazy_lock:
            if namespace in self._loaded_namespaces:
                return
            entry = self._lazy_namespaces.get(namespace)
            if entry is None:
                return
            entry.loader(self)
            self._lazy_namespaces.pop(namespace, None)
            self._loaded_namespaces.add(namespace)

    def ensure_all_loaded(self) -> None:
        """Eagerly load all remaining deferred route namespaces (used for enumeration)."""
        if not self._lazy_namespaces:
            return
        with self._lazy_lock:
            for ns in list(self._lazy_namespaces.keys()):
                self._ensure_namespace_loaded(ns)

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

        if not self._lazy_namespaces:
            # Re-check once in case a concurrent thread finished loading the last
            # lazy namespace between our initial _match_loaded check and now.
            return self._match_loaded(norm_method, path)

        with self._lazy_lock:
            found = self._match_loaded(norm_method, path)
            if found is not None:
                return found

            entries = tuple(self._lazy_namespaces.values())

            # 1. Exact-path lazy namespace matches take priority to avoid loading
            # broader overlapping prefix namespaces unnecessarily.
            exact_matched_ns = [e.namespace for e in entries if path in e.exact_paths]
            if exact_matched_ns:
                for ns in exact_matched_ns:
                    self._ensure_namespace_loaded(ns)
                found = self._match_loaded(norm_method, path)
                if found is not None:
                    return found

            # 2. Prefix-based lazy namespace matches.
            prefix_matched_ns = [
                e.namespace
                for e in entries
                if e.namespace not in self._loaded_namespaces
                and any(_path_matches_prefix(path, pref) for pref in e.prefixes)
            ]
            if prefix_matched_ns:
                for ns in prefix_matched_ns:
                    self._ensure_namespace_loaded(ns)
                found = self._match_loaded(norm_method, path)
                if found is not None:
                    return found

            # 3. Fallback namespaces (e.g. static UI assets for non-/api/ paths).
            if not path.startswith("/api/"):
                fallback_ns = [
                    e.namespace
                    for e in entries
                    if e.fallback and e.namespace not in self._loaded_namespaces
                ]
                if fallback_ns:
                    for ns in fallback_ns:
                        self._ensure_namespace_loaded(ns)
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

        ctx = RouteContext(
            method=norm_method,
            path=path,
            query_params=query_params,
            body=body,
            parsed_url=parsed_url,
        )
        spec.handler(req_handler, ctx)
