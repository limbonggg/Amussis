"""Shared regex patterns for GDScript source parsing."""

from __future__ import annotations

import re

LOAD_PATH_RE = re.compile(
    r"""(?:preload|load)\(\s*['"](?P<path>res://[^'"]+\.gd)['"]\s*\)"""
)
EXTENDS_RE = re.compile(r"""(?m)^\s*extends\s+['"](?P<path>res://[^'"]+\.gd)['"]""")

CLASS_NAME_RE = re.compile(r"(?m)^\s*class_name\s+(?P<name>[A-Za-z_]\w*)")

SCENE_EXT_RESOURCE_RE = re.compile(r"(?m)^\[ext_resource\s+(?P<attrs>[^\]]*)\]")
RES_PATH_ATTR_RE = re.compile(r'path\s*=\s*"(?P<path>res://[^"]+\.gd)"')

AUTOLOAD_SECTION_RE = re.compile(r"(?ms)^\[autoload\]\s*$(?P<body>.*?)(?=^\[|\Z)")
AUTOLOAD_PATH_RE = re.compile(r"""["']\*?(?P<path>res://[^"']+\.gd)["']""")

RES_SCRIPT_LITERAL_RE = re.compile(r"""["'](?P<path>res://[^"']+\.gd)["']""")

COMMENT_RE = re.compile(r"(?m)#.*$")
STRING_RE = re.compile(r"""(?s)\"\"\".*?\"\"\"|'''.*?'''|"[^"\n]*"|'[^'\n]*'""")

__all__ = [
    "AUTOLOAD_PATH_RE",
    "AUTOLOAD_SECTION_RE",
    "CLASS_NAME_RE",
    "COMMENT_RE",
    "EXTENDS_RE",
    "LOAD_PATH_RE",
    "RES_PATH_ATTR_RE",
    "RES_SCRIPT_LITERAL_RE",
    "SCENE_EXT_RESOURCE_RE",
    "STRING_RE",
]
