"""Tests for AST-based Python code smell detectors."""

from pathlib import Path

from amussis.languages.python.detectors.smells import detect_smells
from amussis.languages.python.tests._smell_helpers import (
    find_smell,
    smell_ids as _smell_ids,
    write_smell_source as _write_smell_source,
)


def _smell_matches(entries: list[dict], smell_id: str) -> list[dict]:
    """Extract match rows for one smell ID from detect_smells output."""
    smell = find_smell(entries, smell_id)
    return smell["matches"] if smell is not None else []


class TestEmptyExcept:
    def test_except_pass(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except:
                pass
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "empty_except" in ids
        assert "silent_except" not in ids

    def test_broad_exception_pass_only_emits_empty_except(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except Exception:
                pass
            try:
                risky()
            except BaseException:
                pass
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "empty_except" in ids
        assert "silent_except" not in ids

    def test_narrow_except_pass_only_emits_silent_except(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except ValueError:
                pass
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "silent_except" in ids
        assert "empty_except" not in ids

    def test_broad_except_continue_only_emits_silent_except(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            for item in items:
                try:
                    risky(item)
                except Exception:
                    continue
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "silent_except" in ids
        assert "empty_except" not in ids

    def test_narrow_except_continue_only_emits_silent_except(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            for item in items:
                try:
                    risky(item)
                except ValueError:
                    continue
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "silent_except" in ids
        assert "empty_except" not in ids
        matches = _smell_matches(entries, "silent_except")
        assert [match["line"] for match in matches] == [4]

    def test_inline_exception_pass_emits_silent_except(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except Exception: pass
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "silent_except" in ids
        assert "empty_except" not in ids
        matches = _smell_matches(entries, "silent_except")
        assert len(matches) == 1
        assert matches[0]["line"] == 3
        assert "except Exception: pass" in matches[0]["content"]

    def test_inline_base_exception_pass_emits_silent_except(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except BaseException: pass
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "silent_except" in ids
        assert "empty_except" not in ids
        matches = _smell_matches(entries, "silent_except")
        assert len(matches) == 1
        assert matches[0]["line"] == 3
        assert "except BaseException: pass" in matches[0]["content"]

    def test_pass_with_noqa_comment_emits_silent_except(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except Exception:
                pass  # noqa
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "silent_except" in ids
        assert "empty_except" not in ids
        matches = _smell_matches(entries, "silent_except")
        assert [match["line"] for match in matches] == [3]

    def test_multiline_commented_pass_emits_silent_except(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except Exception:
                # intentionally suppressed
                pass
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "silent_except" in ids
        assert "empty_except" not in ids
        matches = _smell_matches(entries, "silent_except")
        assert [match["line"] for match in matches] == [3]

    def test_silent_except_deduped_only_on_empty_except_lines(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except Exception:
                pass
            try:
                risky()
            except BaseException: pass
        """,
        )
        entries, _ = detect_smells(path)
        empty = _smell_matches(entries, "empty_except")
        silent = _smell_matches(entries, "silent_except")
        assert [match["line"] for match in empty] == [3]
        assert [match["line"] for match in silent] == [7]
        assert not {(m["file"], m["line"]) for m in empty} & {
            (m["file"], m["line"]) for m in silent
        }

    def test_except_with_handling_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except Exception as e:
                raise RuntimeError("oops") from e
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "empty_except" not in ids
        assert "silent_except" not in ids


class TestSwallowedError:
    def test_only_logging(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except Exception as e:
                logging.error(e)
        """,
        )
        entries, _ = detect_smells(path)
        assert "swallowed_error" in _smell_ids(entries)

    def test_reraise_not_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except Exception as e:
                logging.error(e)
                raise
        """,
        )
        entries, _ = detect_smells(path)
        assert "swallowed_error" not in _smell_ids(entries)


class TestOptionalParamSprawl:
    def test_optional_param_sprawl_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def build_payload(required, a=1, b=2, c=3, d=4):
                return required + a + b + c + d
        """,
        )
        entries, _ = detect_smells(path)
        assert "optional_param_sprawl" in _smell_ids(entries)

    def test_dataclass_init_is_excluded(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            from dataclasses import dataclass

            @dataclass
            class Config:
                value: int
                a: int = 1
                b: int = 2
                c: int = 3
                d: int = 4

                def __init__(self, value, a=1, b=2, c=3, d=4):
                    self.value = value
                    self.a = a
                    self.b = b
                    self.c = c
                    self.d = d
        """,
        )
        entries, _ = detect_smells(path)
        assert "optional_param_sprawl" not in _smell_ids(entries)


class TestMonsterFunction:
    def test_monster_detected(self, tmp_path):
        body = "\n".join(f"    x_{i} = {i}" for i in range(160))
        code = f"def monster():\n{body}\n"
        path = _write_smell_source(tmp_path, code)
        entries, _ = detect_smells(path)
        assert "monster_function" in _smell_ids(entries)

    def test_small_function_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def small():
                return 42
        """,
        )
        entries, _ = detect_smells(path)
        assert "monster_function" not in _smell_ids(entries)


class TestDeadFunction:
    def test_pass_only(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def noop():
                pass
        """,
        )
        entries, checked = detect_smells(path)
        matches = [
            match
            for entry in entries
            if entry["id"] == "dead_function"
            for match in entry["matches"]
        ]
        assert checked == 1
        assert len(matches) == 1
        assert Path(matches[0]["file"]).name == "test_mod.py"
        assert "noop()" in matches[0]["content"]

    def test_return_none(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def noop2():
                return None
        """,
        )
        entries, _ = detect_smells(path)
        assert "dead_function" in _smell_ids(entries)

    def test_real_function_not_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def real():
                return 42
        """,
        )
        entries, _ = detect_smells(path)
        assert "dead_function" not in _smell_ids(entries)

    def test_decorated_function_not_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            @abstractmethod
            def interface():
                pass
        """,
        )
        entries, _ = detect_smells(path)
        assert "dead_function" not in _smell_ids(entries)


class TestDeferredImport:
    def test_import_inside_function(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def lazy():
                import json
                return json.dumps({})
        """,
        )
        entries, _ = detect_smells(path)
        assert "deferred_import" in _smell_ids(entries)

    def test_typing_import_not_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def typed():
                from typing import Optional
                return None
        """,
        )
        entries, _ = detect_smells(path)
        assert "deferred_import" not in _smell_ids(entries)


class TestInlineClass:
    def test_class_inside_function(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def outer():
                class Inner:
                    pass
                return Inner()
        """,
        )
        entries, _ = detect_smells(path)
        assert "inline_class" in _smell_ids(entries)


class TestSubprocessNoTimeout:
    def test_subprocess_run_no_timeout(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import subprocess
            def run_it():
                subprocess.run(["ls"])
        """,
        )
        entries, _ = detect_smells(path)
        assert "subprocess_no_timeout" in _smell_ids(entries)

    def test_subprocess_with_timeout_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import subprocess
            def run_it():
                subprocess.run(["ls"], timeout=30)
        """,
        )
        entries, _ = detect_smells(path)
        assert "subprocess_no_timeout" not in _smell_ids(entries)

    def test_popen_with_bounded_wait_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import subprocess
            def run_it():
                process = subprocess.Popen(["worker"])
                process.wait(timeout=30)
        """,
        )
        entries, _ = detect_smells(path)
        assert "subprocess_no_timeout" not in _smell_ids(entries)


class TestUnreachableCode:
    def test_code_after_return(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def early():
                return 1
                x = 2
        """,
        )
        entries, _ = detect_smells(path)
        assert "unreachable_code" in _smell_ids(entries)

    def test_code_after_raise(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def raiser():
                raise ValueError("bad")
                cleanup()
        """,
        )
        entries, _ = detect_smells(path)
        assert "unreachable_code" in _smell_ids(entries)
    def test_code_after_raise_in_except_block(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def guarded():
                try:
                    risky()
                except ValueError:
                    raise ValueError("wrapped")
                    cleanup()
        """,
        )
        entries, _ = detect_smells(path)
        assert "unreachable_code" in _smell_ids(entries)

    def test_code_after_raise_in_except_star_block(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def guarded():
                try:
                    risky()
                except* ValueError:
                    raise ValueError("wrapped")
                    cleanup()
        """,
        )
        entries, _ = detect_smells(path)
        assert "unreachable_code" in _smell_ids(entries)

    def test_code_after_return_in_match_case(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def pick(x):
                match x:
                    case 1:
                        return 1
                        print("late")
        """,
        )
        entries, _ = detect_smells(path)
        assert "unreachable_code" in _smell_ids(entries)



class TestConstantReturn:
    def test_always_returns_true(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def always_true(x):
                if x > 0:
                    return True
                elif x < 0:
                    return True
                else:
                    return True
        """,
        )
        entries, _ = detect_smells(path)
        assert "constant_return" in _smell_ids(entries)

    def test_varying_returns_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def varying(x):
                if x > 0:
                    return True
                else:
                    return False
        """,
        )
        entries, _ = detect_smells(path)
        assert "constant_return" not in _smell_ids(entries)

    def test_cli_main_guarded_by_module_entrypoint_is_not_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            '''\
            def main(argv=None):
                if argv:
                    return 0
                return 0


            if __name__ == "__main__":
                raise SystemExit(main())
            ''',
        )

        entries, _ = detect_smells(path)

        assert "constant_return" not in _smell_ids(entries)

    def test_unguarded_main_with_constant_returns_is_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            '''\
            def main(argv=None):
                if argv:
                    return 0
                return 0
            ''',
        )

        entries, _ = detect_smells(path)
        constant_return = next(
            (entry for entry in entries if entry["id"] == "constant_return"),
            None,
        )

        assert constant_return is not None
        assert any("main()" in match["content"] for match in constant_return["matches"])

    def test_module_main_guard_does_not_exempt_other_constant_function(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            '''\
            def render(argv=None):
                if argv:
                    return 0
                return 0


            if __name__ == "__main__":
                raise SystemExit(render())
            ''',
        )

        entries, _ = detect_smells(path)
        constant_return = next(
            (entry for entry in entries if entry["id"] == "constant_return"),
            None,
        )

        assert constant_return is not None
        assert any("render()" in match["content"] for match in constant_return["matches"])

    def test_module_main_guard_does_not_exempt_nested_main(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            '''\
            def main(argv=None):
                if argv:
                    return 0
                return 0


            def wrapper(flag):
                def main(value):
                    if value:
                        return 0
                    return 0
                return main(flag)


            if __name__ == "__main__":
                raise SystemExit(main())
            ''',
        )

        entries, _ = detect_smells(path)
        constant_return = next(
            (entry for entry in entries if entry["id"] == "constant_return"),
            None,
        )

        assert constant_return is not None
        main_matches = [
            match for match in constant_return["matches"] if "main()" in match["content"]
        ]
        assert len(main_matches) == 1

    def test_nested_function_returns_are_ignored(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def wrapper(flag):
                def helper(value):
                    if value:
                        return True
                    return True
                return True
        """,
        )
        entries, _ = detect_smells(path)
        constant_return = next((entry for entry in entries if entry["id"] == "constant_return"), None)
        assert constant_return is not None
        contents = [match["content"] for match in constant_return["matches"]]
        assert any("helper()" in content for content in contents)
        assert not any("wrapper()" in content for content in contents)


class TestUnsafeFileWrite:
    def test_write_text_no_atomic(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            from pathlib import Path
            def save(data):
                Path("out.txt").write_text(data)
        """,
        )
        entries, _ = detect_smells(path)
        assert "unsafe_file_write" in _smell_ids(entries)

    def test_write_with_os_replace_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import os
            from pathlib import Path
            def safe_save(data):
                Path("out.tmp").write_text(data)
                os.replace("out.tmp", "out.txt")
        """,
        )
        entries, _ = detect_smells(path)
        assert "unsafe_file_write" not in _smell_ids(entries)

    def test_module_atomic_writer_not_mistaken_for_path_method(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import atomic_io
            def safe_save(data):
                atomic_io.write_text("out.txt", data)
        """,
        )
        entries, _ = detect_smells(path)
        assert "unsafe_file_write" not in _smell_ids(entries)

    def test_open_write_no_atomic(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def save(data):
                with open("out.txt", "w") as fh:
                    fh.write(data)
        """,
        )
        entries, _ = detect_smells(path)
        assert "unsafe_file_write" in _smell_ids(entries)

    def test_open_read_mode_not_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def load():
                with open("in.txt") as fh:
                    return fh.read()
        """,
        )
        entries, _ = detect_smells(path)
        assert "unsafe_file_write" not in _smell_ids(entries)

    def test_open_write_with_os_replace_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import os
            def safe_save(data):
                with open("out.tmp", "w") as fh:
                    fh.write(data)
                os.replace("out.tmp", "out.txt")
        """,
        )
        entries, _ = detect_smells(path)
        assert "unsafe_file_write" not in _smell_ids(entries)



class TestVestigialParameter:
    def test_unused_comment_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def process(
                data,
                legacy_mode=False,  # unused, kept for backward compat
            ):
                return data
        """,
        )
        entries, _ = detect_smells(path)
        assert "vestigial_parameter" in _smell_ids(entries)

    def test_deprecated_comment_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def fetch(url, timeout=30):  # deprecated, no longer used
                return url
        """,
        )
        entries, _ = detect_smells(path)
        assert "vestigial_parameter" in _smell_ids(entries)

    def test_normal_comment_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def fetch(url, timeout=30):  # seconds
                return url
        """,
        )
        entries, _ = detect_smells(path)
        assert "vestigial_parameter" not in _smell_ids(entries)


class TestNoopFunction:
    def test_noop_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def process(data):
                if not data:
                    return
                logger.info("processing")
                print("done")
                return
        """,
        )
        entries, _ = detect_smells(path)
        assert "noop_function" in _smell_ids(entries)

    def test_real_function_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            def process(data):
                result = transform(data)
                save(result)
                return result
        """,
        )
        entries, _ = detect_smells(path)
        assert "noop_function" not in _smell_ids(entries)

    def test_short_function_not_flagged(self, tmp_path):
        """Functions with < 3 statements (after docstring) are too short to flag."""
        path = _write_smell_source(
            tmp_path,
            """\
            def stub():
                pass
                return
        """,
        )
        entries, _ = detect_smells(path)
        assert "noop_function" not in _smell_ids(entries)

    def test_init_not_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            class Foo:
                def __init__(self):
                    pass
                    return
                    return
        """,
        )
        entries, _ = detect_smells(path)
        assert "noop_function" not in _smell_ids(entries)

    def test_decorated_not_flagged(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            @abstractmethod
            def interface(self):
                pass
                return
                return
        """,
        )
        entries, _ = detect_smells(path)
        assert "noop_function" not in _smell_ids(entries)


class TestStderrTraceback:
    def test_print_exc_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import traceback
            try:
                risky()
            except Exception:
                traceback.print_exc()
        """,
        )
        entries, _ = detect_smells(path)
        assert "stderr_traceback" in _smell_ids(entries)

    def test_no_traceback_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import logging
            try:
                risky()
            except Exception:
                logging.exception("failed")
        """,
        )
        entries, _ = detect_smells(path)
        assert "stderr_traceback" not in _smell_ids(entries)


class TestBoundaryPurity:
    def test_import_time_boundary_mutations_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import sys
            import logging
            from dotenv import load_dotenv

            sys.path.append("/tmp/local")
            load_dotenv()
            logging.basicConfig(level=logging.INFO)
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "import_path_mutation" in ids
        assert "import_env_mutation" in ids
        assert "import_runtime_init" in ids

    def test_main_guard_suppresses_boundary_mutation_smells(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import sys
            from dotenv import load_dotenv

            if __name__ == "__main__":
                sys.path.insert(0, "/tmp/local")
                load_dotenv()
        """,
        )
        entries, _ = detect_smells(path)
        ids = _smell_ids(entries)
        assert "import_path_mutation" not in ids
        assert "import_env_mutation" not in ids

    def test_function_scope_does_not_trigger_import_time_smell(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import sys

            def configure():
                sys.path.append("/tmp/local")
        """,
        )
        entries, _ = detect_smells(path)
        assert "import_path_mutation" not in _smell_ids(entries)


class TestSilentExceptTupleLabels:
    def test_tuple_except_keeps_placeholder_for_attribute_error(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            try:
                risky()
            except (ValueError, pkg.Error):
                pass
        """,
        )
        entries, _ = detect_smells(path)
        matches = _smell_matches(entries, "silent_except")
        assert len(matches) == 1
        assert "except (ValueError, ...): pass" in matches[0]["content"]
