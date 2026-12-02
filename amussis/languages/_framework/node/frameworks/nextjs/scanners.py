"""Next.js-specific scanners.

These scanners are intentionally lightweight (regex/heuristic-based) so they
can run as part of the normal smell phase without requiring a full TS AST.

Split modules: scanners_common (shared primitives),
scanners_directives, scanners_client, scanners_router, scanners_pages.
This module re-exports the public scanner API; callers keep importing from here.
"""


from __future__ import annotations

from .scanners_client import (
    scan_nextjs_server_exports_in_client, scan_nextjs_server_imports_in_client,
    scan_nextjs_server_navigation_apis_in_client
)

from .scanners_directives import (
    scan_nextjs_async_client_components,
    scan_nextjs_browser_globals_missing_use_client, scan_nextjs_client_layouts,
    scan_nextjs_env_leaks_in_client, scan_nextjs_error_files_missing_use_client,
    scan_nextjs_navigation_hooks_missing_use_client, scan_nextjs_use_client_not_first,
    scan_nextjs_use_server_in_client, scan_nextjs_use_server_not_first,
    scan_rsc_missing_use_client
)

from .scanners_pages import (
    scan_mixed_router_layout, scan_nextjs_app_router_exports_in_pages_router,
    scan_nextjs_next_document_misuse, scan_nextjs_pages_api_route_handlers,
    scan_nextjs_server_modules_in_pages_router
)

from .scanners_router import (
    scan_next_router_imports_in_app_router, scan_nextjs_next_head_in_app_router,
    scan_nextjs_pages_router_apis_in_app_router,
    scan_nextjs_pages_router_artifacts_in_app_router,
    scan_nextjs_route_handlers_and_middleware_misuse
)


__all__ = [
    "scan_nextjs_app_router_exports_in_pages_router",
    "scan_nextjs_async_client_components",
    "scan_nextjs_browser_globals_missing_use_client",
    "scan_nextjs_client_layouts",
    "scan_nextjs_error_files_missing_use_client",
    "scan_mixed_router_layout",
    "scan_next_router_imports_in_app_router",
    "scan_nextjs_env_leaks_in_client",
    "scan_nextjs_navigation_hooks_missing_use_client",
    "scan_nextjs_next_document_misuse",
    "scan_nextjs_next_head_in_app_router",
    "scan_nextjs_pages_router_apis_in_app_router",
    "scan_nextjs_pages_api_route_handlers",
    "scan_nextjs_pages_router_artifacts_in_app_router",
    "scan_nextjs_route_handlers_and_middleware_misuse",
    "scan_nextjs_server_navigation_apis_in_client",
    "scan_nextjs_server_modules_in_pages_router",
    "scan_nextjs_server_exports_in_client",
    "scan_nextjs_server_imports_in_client",
    "scan_nextjs_use_client_not_first",
    "scan_nextjs_use_server_not_first",
    "scan_nextjs_use_server_in_client",
    "scan_rsc_missing_use_client",
]
