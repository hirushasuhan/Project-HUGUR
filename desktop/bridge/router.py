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
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

RouteHandler = Callable[[Any, "RouteContext"], None]
RouteMatcher = Callable[[str], bool]


@dataclass
class RouteContext:
    """Normalized request context passed to domain route handlers."""

    method: str
    path: str
    query_params: Dict[str, List[str]] = field(default_factory=dict)
    body: Optional[Dict[str, Any]] = None
    parsed_url: Optional[urllib.parse.ParseResult] = None


@dataclass(frozen=True)
class RouteSpec:
    """Declarative specification for a single bridge HTTP route."""

    method: str
    pattern: str
    handler: RouteHandler
    namespace: str
    matcher: RouteMatcher
    exact: bool = True
    require_token: Optional[bool] = None
    enforce_workspace: Optional[bool] = None
    parse_json_body: bool = False
    max_body_bytes: Optional[int | Callable[[], int]] = None


class RouteRegistry:
    """Declarative route registry with centralized security pre-dispatch."""

    def __init__(self) -> None:
        self._exact_routes: Dict[Tuple[str, str], RouteSpec] = {}
        self._dynamic_routes: Dict[str, List[RouteSpec]] = {}
        self._all_routes: List[RouteSpec] = []

    def register(
        self,
        method: str,
        pattern: str,
        handler: RouteHandler,
        *,
        namespace: str = "core",
        matcher: Optional[RouteMatcher] = None,
        require_token: Optional[bool] = None,
        enforce_workspace: Optional[bool] = None,
        parse_json_body: Optional[bool] = None,
        max_body_bytes: Optional[int | Callable[[], int]] = None,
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
            self._exact_routes[(norm_method, pattern)] = spec
        else:
            self._dynamic_routes.setdefault(norm_method, []).append(spec)
        self._all_routes.append(spec)
        return spec

    def register_paths(
        self,
        method: str,
        paths: Tuple[str, ...] | List[str],
        handler: RouteHandler,
        *,
        namespace: str = "core",
        require_token: Optional[bool] = None,
        enforce_workspace: Optional[bool] = None,
        parse_json_body: Optional[bool] = None,
        max_body_bytes: Optional[int | Callable[[], int]] = None,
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

    def match(self, method: str, path: str) -> Optional[RouteSpec]:
        """Resolve a registered RouteSpec for ``(method, path)``."""
        norm_method = method.upper()
        exact = self._exact_routes.get((norm_method, path))
        if exact is not None:
            return exact
        for spec in self._dynamic_routes.get(norm_method, ()):
            if spec.matcher(path):
                return spec
        return None

    def list_routes(self, method: Optional[str] = None) -> List[RouteSpec]:
        """Return registered routes, optionally filtered by HTTP method."""
        if method is None:
            return list(self._all_routes)
        norm = method.upper()
        return [r for r in self._all_routes if r.method == norm]

    def namespaces(self) -> List[str]:
        """Return sorted unique domain namespaces registered in this router."""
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
        body: Optional[Dict[str, Any]] = None
        should_parse_body = (
            spec.parse_json_body
            if spec is not None
            else (norm_method in ("POST", "PUT", "PATCH"))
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
            if norm_method == "GET":
                if not req_handler._enforce_workspace_boundary(
                    "GET", path, query_params=query_params
                ):
                    return
            elif norm_method in ("POST", "PUT"):
                if not req_handler._enforce_workspace_boundary(
                    norm_method, path, body=body
                ):
                    return
            elif norm_method == "DELETE":
                if not req_handler._enforce_workspace_boundary(
                    "DELETE", path, query_params=query_params
                ):
                    return
            elif norm_method == "PATCH":
                # PATCH enforces workspace boundary if policy exists
                if not req_handler._enforce_workspace_boundary(
                    "PATCH", path, query_params=query_params, body=body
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
