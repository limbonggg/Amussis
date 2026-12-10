"""Test-coverage mapping: production/test index building and quality analysis."""

from .core import (
    analyze_test_quality,
    build_production_test_index,
    build_test_import_index,
    get_test_files_for_prod,
    import_based_mapping,
    naming_based_mapping,
    promote_owner_coverage,
    transitive_coverage,
)

__all__ = [
    "analyze_test_quality",
    "build_production_test_index",
    "build_test_import_index",
    "get_test_files_for_prod",
    "import_based_mapping",
    "naming_based_mapping",
    "promote_owner_coverage",
    "transitive_coverage",
]
