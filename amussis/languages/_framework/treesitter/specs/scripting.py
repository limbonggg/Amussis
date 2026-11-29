"""Tree-sitter specs for scripting/dynamic language families."""

from __future__ import annotations

from ..imports.resolvers_functional import resolve_zig_import
from ..imports.resolvers_scripts import (
    resolve_bash_source,
    resolve_js_import,
    resolve_lua_import,
    resolve_luau_import,
    resolve_perl_import,
    resolve_r_import,
    resolve_ruby_import,
)
from ..analysis.import_bindings import (
    lua_import_binding,
    luau_import_binding,
    ruby_import_binding,
    ruby_import_name_variants,
)
from ..types import TreeSitterLangSpec

RUBY_SPEC = TreeSitterLangSpec(
    grammar="ruby",
    function_query="""
        (method
            name: (identifier) @name) @func
        (singleton_method
            name: (identifier) @name) @func
    """,
    comment_node_types=frozenset({"comment"}),
    # @import is the whole call node, not the method identifier: the analyzer
    # cuts the import node's text out of the file before searching for the
    # module name, so a capture that covers only `require` would leave the path
    # literal in the searched text and the import would match itself.
    # Constrained to require/require_relative: an unqualified "any call with a
    # string argument" query would treat every `puts "..."` as an import.
    import_query="""
        (call
            method: (identifier) @_method
            arguments: (argument_list
                (string
                    (string_content) @path))
            (#match? @_method "^(require|require_relative)$")) @import
    """,
    resolve_import=resolve_ruby_import,
    import_binding=ruby_import_binding,
    import_name_variants=ruby_import_name_variants,
    # `require "json"` defines the constant JSON — the string "json" never
    # appears again in a file that uses it, so a plain name search reports the
    # load as unused. Each pair names the constant that require installs.
    implicit_import_uses=(
        (r"^json$", r"\bJSON\b"),
        (r"^yaml$", r"\bYAML\b"),
        (r"^csv$", r"\bCSV\b"),
        (r"^erb$", r"\bERB\b"),
        (r"^set$", r"\bSet\b"),
        (r"^date$", r"\bDate\b"),
        (r"^time$", r"\bTime\b"),
        (r"^uri$", r"\bURI\b"),
        (r"^open\-uri$", r"\bOpenURI\b|\bURI\.open\b"),
        (r"^openssl$", r"\bOpenSSL\b"),
        (r"^bigdecimal$", r"\bBigDecimal\b"),
        (r"^securerandom$", r"\bSecureRandom\b"),
        (r"^stringio$", r"\bStringIO\b"),
        (r"^fileutils$", r"\bFileUtils\b"),
        (r"^pathname$", r"\bPathname\b"),
        (r"^tempfile$", r"\bTempfile\b"),
        (r"^socket$", r"\bSocket\b"),
        (r"^zlib$", r"\bZlib\b"),
        (r"^base64$", r"\bBase64\b"),
        (r"^digest$", r"\bDigest\b"),
        (r"^logger$", r"\bLogger\b"),
        (r"^ostruct$", r"\bOpenStruct\b"),
        (r"^forwardable$", r"\bForwardable\b"),
        (r"^shellwords$", r"\bShellwords\b"),
        (r"^http$", r"\bNet::HTTP\b"),
        (r"^smtp$", r"\bNet::SMTP\b"),
    ),
    class_query="""
        (class
            name: (constant) @name) @class
    """,
    log_patterns=(
        r"^\s*(?:puts |p |pp |Rails\.logger)",
    ),
)

BASH_SPEC = TreeSitterLangSpec(
    grammar="bash",
    function_query="""
        (function_definition
            name: (word) @name
            body: (compound_statement) @body) @func
    """,
    comment_node_types=frozenset({"comment"}),
    import_query="""
        (command
            name: (command_name) @_cmd
            (#match? @_cmd "^(source|\\.)$")
            .
            argument: (word) @path) @import
    """,
    resolve_import=resolve_bash_source,
    log_patterns=(
        r"^\s*(?:echo |printf )",
    ),
)

LUA_SPEC = TreeSitterLangSpec(
    grammar="lua",
    function_query="""
        (function_declaration
            name: (identifier) @name
            body: (block) @body) @func
    """,
    comment_node_types=frozenset({"comment"}),
    # Constrained to require(): an unqualified "any call with a string
    # argument" query treats every print/assert message as an import.
    import_query="""
        (function_call
            name: (identifier) @_fn
            arguments: (arguments
                (string) @path)
            (#eq? @_fn "require")) @import
    """,
    resolve_import=resolve_lua_import,
    import_binding=lua_import_binding,
    log_patterns=(
        r"^\s*(?:print\(|io\.write)",
    ),
)

LUAU_SPEC = TreeSitterLangSpec(
    grammar="luau",
    function_query="""
        (function_declaration
            name: [
                (identifier)
                (dot_index_expression)
                (method_index_expression)
            ] @name
            body: (block) @body) @func
    """,
    comment_node_types=frozenset({"comment"}),
    string_node_types=frozenset({"string"}),
    # Constrained to require(): an unqualified "any call with a string
    # argument" query would treat every print/warn/assert message as an import.
    import_query="""
        (function_call
            name: (identifier) @_fn
            arguments: (arguments
                (string) @path)
            (#eq? @_fn "require")) @import
    """,
    resolve_import=resolve_luau_import,
    import_binding=luau_import_binding,
    log_patterns=(
        r"^\s*(?:print\(|warn\(|io\.write)",
    ),
)

PERL_SPEC = TreeSitterLangSpec(
    grammar="perl",
    function_query="""
        (subroutine_declaration_statement
            name: (bareword) @name
            body: (block) @body) @func
    """,
    comment_node_types=frozenset({"comment"}),
    import_query="""
        (use_statement (package) @path) @import
    """,
    resolve_import=resolve_perl_import,
    log_patterns=(
        r"^\s*(?:print |say |warn )",
    ),
)

ZIG_SPEC = TreeSitterLangSpec(
    grammar="zig",
    function_query="""
        (Decl
            (FnProto
                function: (IDENTIFIER) @name)
            (Block) @body) @func
    """,
    comment_node_types=frozenset({"line_comment"}),
    import_query="""
        (SuffixExpr
            (BUILTINIDENTIFIER) @_bi
            (FnCallArguments
                (ErrorUnionExpr
                    (SuffixExpr
                        (STRINGLITERALSINGLE) @path)))) @import
    """,
    resolve_import=resolve_zig_import,
    log_patterns=(
        r"^\s*(?:std\.debug\.print|std\.log\.)",
    ),
)

NIM_SPEC = TreeSitterLangSpec(
    grammar="nim",
    function_query="""
        (proc_declaration
            name: (identifier) @name
            body: (statement_list) @body) @func
    """,
    comment_node_types=frozenset({"comment"}),
    log_patterns=(
        r"^\s*(?:echo |debugEcho )",
    ),
)

POWERSHELL_SPEC = TreeSitterLangSpec(
    grammar="powershell",
    function_query="""
        (function_statement
            (function_name) @name
            (script_block) @body) @func
    """,
    comment_node_types=frozenset({"comment"}),
    log_patterns=(
        r"^\s*(?:Write-Host|Write-Output|Write-Debug|Write-Verbose)",
    ),
)

GDSCRIPT_SPEC = TreeSitterLangSpec(
    grammar="gdscript",
    function_query="""
        (function_definition
            name: (name) @name
            body: (body) @body) @func
    """,
    comment_node_types=frozenset({"comment"}),
    class_query="""
        (class_definition
            name: (name) @name
            body: (class_body) @body) @class
    """,
    log_patterns=(
        r"^\s*(?:print\(|push_error\(|push_warning\()",
    ),
)

R_SPEC = TreeSitterLangSpec(
    grammar="r",
    function_query="""
        (binary_operator
            (identifier) @name
            (function_definition
                (parameters) @params
                body: (braced_expression) @body)) @func
        (call
            function: (identifier) @fn
            arguments: (arguments
                (argument
                    (function_definition
                        (parameters) @params
                        body: (braced_expression) @body)))) @func
    """,
    comment_node_types=frozenset({"comment"}),
    import_query="""
        (call
            function: (identifier) @fn
            arguments: (arguments
                (argument) @path)) @import
        (call
            function: (namespace_operator
                (identifier) @path
                "::"
                (identifier) @fn)) @import
    """,
    resolve_import=resolve_r_import,
    log_patterns=(
        r"^\s*(?:print\(|cat\(|message\(|browser\(|debug\()",
    ),
)

JS_SPEC = TreeSitterLangSpec(
    grammar="javascript",
    function_query="""
        (function_declaration
            name: (identifier) @name
            body: (statement_block) @body) @func
        (method_definition
            name: (property_identifier) @name
            body: (statement_block) @body) @func
        (variable_declarator
            name: (identifier) @name
            value: (arrow_function
                body: (statement_block) @body)) @func
    """,
    comment_node_types=frozenset({"comment"}),
    import_query="""
        (import_statement
            source: (string (string_fragment) @path)) @import
        (export_statement
            source: (string (string_fragment) @path)) @import
        (call_expression
            function: (identifier) @_require_fn
            arguments: (arguments . (string (string_fragment) @path))
            (#eq? @_require_fn "require")) @import
        (call_expression
            function: (import)
            arguments: (arguments . (string (string_fragment) @path))) @import
    """,
    resolve_import=resolve_js_import,
    class_query="""
        (class_declaration
            name: (identifier) @name
            body: (class_body) @body) @class
    """,
    log_patterns=(r"^\s*console\.",),
)

TYPESCRIPT_SPEC = TreeSitterLangSpec(
    grammar="tsx",
    function_query="""
        (function_declaration
            name: (identifier) @name
            body: (statement_block) @body) @func
        (method_definition
            name: (property_identifier) @name
            body: (statement_block) @body) @func
        (variable_declarator
            name: (identifier) @name
            value: (arrow_function
                body: (statement_block) @body)) @func
    """,
    comment_node_types=frozenset({"comment"}),
    import_query="""
        (import_statement
            source: (string (string_fragment) @path)) @import
        (call_expression
            function: (identifier) @_require_fn
            arguments: (arguments . (string (string_fragment) @path))
            (#eq? @_require_fn "require")) @import
        (call_expression
            function: (import)
            arguments: (arguments . (string (string_fragment) @path))) @import
    """,
    resolve_import=resolve_js_import,
    class_query="""
        (class_declaration
            name: (type_identifier) @name
            body: (class_body) @body) @class
    """,
    log_patterns=(r"^\s*console\.",),
)
