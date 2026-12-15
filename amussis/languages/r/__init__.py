"""R language plugin — air + Jarl + lintr + tree-sitter + R-specific smells."""

from amussis.languages._framework.base.types import DetectorPhase
from amussis.languages._framework.generic_parts.plugin import generic_tool_lang
from amussis.languages.r.phases_smells import phase_smells
from amussis.languages.r import test_coverage as r_test_coverage_hooks

generic_tool_lang(
    name="r",
    extensions=[".R", ".r"],
    tools=[
        {
            "label": "air",
            "cmd": "air format --check .",
            "fmt": "air",
            "id": "air_format",
            "tier": 1,
            "fix_cmd": "air format .",
            "capabilities": ["reads_project_config"],
        },
        {
            "label": "jarl",
            "cmd": "jarl check .",
            "fmt": "gnu",
            "id": "jarl_lint",
            "tier": 2,
            "fix_cmd": "jarl check . --fix --allow-dirty",
            "capabilities": ["reads_project_config"],
        },
        {
            "label": "lintr",
            "cmd": (
                "Rscript -e \"lintr::lint_dir('.')\""
            ),
            "fmt": "gnu",
            "id": "lintr_lint",
            "tier": 3,
            "capabilities": ["reads_project_config", "executes_project_tool"],
        },
    ],
    exclude=[".Rhistory", ".RData", ".Rproj.user", "renv", "packrat"],
    depth="shallow",
    detect_markers=["DESCRIPTION", ".Rproj"],
    default_src="R",
    external_test_dirs=["tests/testthat"],
    test_file_extensions=[".R", ".r"],
    custom_phases=[
        DetectorPhase("R code smells", phase_smells, detector_ids=("smells",)),
    ],
    test_coverage_module=r_test_coverage_hooks,
)
