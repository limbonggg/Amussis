"""Tests for Go review guidance hooks: module_patterns and api_surface."""

from __future__ import annotations

from amussis.languages.go.review import api_surface, module_patterns

_GO_SOURCE = """\
package server

import "os"

import (
\t// standard library
\t"fmt"
\t"path/filepath"

\t"github.com/org/checkout/internal/store"
)

type Config struct {
\tStore *store.Client
}

type metrics struct {
\tlabels map[string]string
}

type Handler interface {
\tServe() error
}

func New(cfg *Config) *Server {
\treturn &Server{cfg: cfg}
}

func (s *Server) Start(addr string) error {
\tfmt.Println("listening")
\treturn nil
}

func (s *metrics) observe(v float64) {}

func helper() {}
"""

def test_module_patterns_extracts_bare_and_block_imports_in_order():
    assert module_patterns(_GO_SOURCE) == [
        "os",
        "fmt",
        "path/filepath",
        "github.com/org/checkout/internal/store",
    ]

def test_module_patterns_ignores_strings_inside_function_bodies():
    source = (
        "package main\n"
        "\n"
        "func main() {\n"
        '\tmsg := "not an import"\n'
        "\t_ = msg\n"
        "}\n"
    )

    assert module_patterns(source) == []

def test_module_patterns_and_api_surface_drop_special_imports_and_generics():
    """Current contract: blank/dot/aliased imports and generic declarations are
    not extracted — a regex broadening would corrupt the review context with
    junk entries like ``_`` or ``T any``."""
    source = (
        "package main\n"
        "\n"
        'import _ "embed"\n'
        'import . "fmt"\n'
        'import alias "os/exec"\n'
        "\n"
        "type Stack[T any] struct{}\n"
        "\n"
        "func Map[T any](in []T) []T { return in }\n"
    )

    assert module_patterns(source) == []
    assert api_surface({"a.go": source}) == {
        "public_types": [],
        "public_functions": [],
    }

def test_api_surface_collects_exported_types_functions_and_methods():
    surface = api_surface(
        {"server.go": _GO_SOURCE, "dup.go": "package server\n\nfunc New() {}\n"}
    )

    assert surface["public_types"] == ["Config", "Handler"]
    assert surface["public_functions"] == ["New", "Start"]

def test_api_surface_is_empty_for_unexported_only_source():
    source = (
        "package internal\n"
        "\n"
        "type cache struct {}\n"
        "\n"
        "func (c *cache) prime() {}\n"
        "\n"
        "func load() {}\n"
    )

    assert api_surface({"cache.go": source}) == {
        "public_types": [],
        "public_functions": [],
    }
