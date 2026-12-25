"""Direct tests for DictKeyVisitor internals."""

from __future__ import annotations

import ast

from amussis.languages.python.detectors.dict_keys.visitor import DictKeyVisitor


def test_dict_key_visitor_captures_dict_literals_for_schema_drift():
    source = """
def build_payload():
    return {"a": 1, "b": 2, "c": 3}
"""
    visitor = DictKeyVisitor("sample.py")
    visitor.visit(ast.parse(source))

    assert len(visitor._dict_literals) == 1
    literal = visitor._dict_literals[0]
    assert literal["file"] == "sample.py"
    assert literal["keys"] == frozenset({"a", "b", "c"})


def test_dict_key_visitor_handles_basic_writes_and_reads_without_crashing():
    source = """
def update():
    state = {}
    state["x"] = 1
    state.get("x")
    return state["y"]
"""
    visitor = DictKeyVisitor("sample.py")
    visitor.visit(ast.parse(source))

    # ``x`` was written before both reads, so only the phantom ``y`` is an
    # issue -- the consistent read stays silent.
    assert [(i["kind"], i["variable"], i["key"], i["line"]) for i in visitor._issues] == [
        ("phantom_read", "state", "y", 6)
    ]
    assert visitor._dict_literals == []
