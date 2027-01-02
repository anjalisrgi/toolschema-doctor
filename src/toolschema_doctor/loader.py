"""Loader for OpenAI, Anthropic, Gemini, MCP, JSON Schema, and Python AST tools."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from typing import Any

from toolschema_doctor.models import Diagnostic, ToolSpec

_TOOL_DECORATORS = {"tool", "function_tool", "tool_plain"}

_IGNORED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}


def _extract_single_tool(
    obj: dict[str, Any], source: str, idx: int | None = None
) -> ToolSpec | None:
    suffix = f"[{idx}]" if idx is not None else ""
    src_label = f"{source}{suffix}" if suffix else source

    # 1. OpenAI Chat Completions tool wrapper: {"type": "function", "function": {...}}
    if obj.get("type") == "function" and isinstance(obj.get("function"), dict):
        fn = obj["function"]
        schema = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        return ToolSpec(
            name=str(fn.get("name", "")),
            description=str(fn.get("description") or ""),
            schema=schema,
            source=src_label,
            source_format="openai-function",
            strict=fn.get("strict") if isinstance(fn.get("strict"), bool) else None,
            raw=obj,
        )

    # 2. OpenAI Structured Outputs response_format: {"type": "json_schema", "json_schema": {...}}
    if obj.get("type") == "json_schema" and isinstance(obj.get("json_schema"), dict):
        js = obj["json_schema"]
        schema = js.get("schema") if isinstance(js.get("schema"), dict) else {}
        return ToolSpec(
            name=str(js.get("name", Path(source).stem)),
            description=str(js.get("description") or ""),
            schema=schema,
            source=src_label,
            source_format="openai-json-schema",
            strict=js.get("strict") if isinstance(js.get("strict"), bool) else None,
            raw=obj,
        )

    # 3. MCP tools/list item: {"name": ..., "inputSchema": {...}}
    if "inputSchema" in obj and isinstance(obj.get("inputSchema"), dict):
        return ToolSpec(
            name=str(obj.get("name", "")),
            description=str(obj.get("description") or ""),
            schema=obj["inputSchema"],
            source=src_label,
            source_format="mcp",
            raw=obj,
        )

    # 4. Anthropic Claude tool: {"name": ..., "input_schema": {...}}
    if "input_schema" in obj and isinstance(obj.get("input_schema"), dict):
        return ToolSpec(
            name=str(obj.get("name", "")),
            description=str(obj.get("description") or ""),
            schema=obj["input_schema"],
            source=src_label,
            source_format="claude",
            raw=obj,
        )

    # 5. OpenAI Responses API function / Gemini FunctionDeclaration
    if "name" in obj and isinstance(obj.get("parameters"), dict):
        return ToolSpec(
            name=str(obj.get("name", "")),
            description=str(obj.get("description") or ""),
            schema=obj["parameters"],
            source=src_label,
            source_format="function-declaration",
            strict=obj.get("strict") if isinstance(obj.get("strict"), bool) else None,
            raw=obj,
        )

    # 6. Raw JSON Schema object
    if any(k in obj for k in ("$schema", "properties", "anyOf", "oneOf", "allOf")) or (
        isinstance(obj.get("type"), str)
    ):
        title = obj.get("title")
        name = str(title) if isinstance(title, str) and title.strip() else Path(source).stem
        return ToolSpec(
            name=name,
            description=str(obj.get("description") or ""),
            schema=obj,
            source=src_label,
            source_format="json-schema",
            raw=obj,
        )

    return None


def load_tools_from_data(
    data: Any, *, source: str = "<input>"
) -> tuple[list[ToolSpec], list[Diagnostic]]:
    """Extract ``ToolSpec`` entries and structural parse errors from decoded JSON data."""
    tools: list[ToolSpec] = []
    diags: list[Diagnostic] = []

    if isinstance(data, list):
        for i, item in enumerate(data):
            if not isinstance(item, dict):
                diags.append(
                    Diagnostic(
                        code="TSD001",
                        severity="error",
                        target="general",
                        tool_name=f"item[{i}]",
                        json_path="$",
                        message=f"Expected tool object at index {i}, got {type(item).__name__}",
                        source=source,
                    )
                )
                continue
            spec = _extract_single_tool(item, source, idx=i)
            if spec is None:
                diags.append(
                    Diagnostic(
                        code="TSD001",
                        severity="error",
                        target="general",
                        tool_name=str(item.get("name") or f"item[{i}]"),
                        json_path="$",
                        message="Unrecognized tool/schema object structure",
                        source=source,
                    )
                )
            else:
                tools.append(spec)
        return tools, diags

    if not isinstance(data, dict):
        diags.append(
            Diagnostic(
                code="TSD001",
                severity="error",
                target="general",
                tool_name=Path(source).stem,
                json_path="$",
                message=f"Expected JSON object or array of tools, got {type(data).__name__}",
                source=source,
            )
        )
        return tools, diags

    # Wrapper shapes: {"tools": [...]}, {"functionDeclarations": [...]}
    for wrapper_key in ("tools", "functionDeclarations", "function_declarations"):
        if wrapper_key in data:
            nested = data[wrapper_key]
            if not isinstance(nested, list):
                diags.append(
                    Diagnostic(
                        code="TSD001",
                        severity="error",
                        target="general",
                        tool_name=Path(source).stem,
                        json_path=f"$.{wrapper_key}",
                        message=f"Expected list for '{wrapper_key}', got {type(nested).__name__}",
                        source=source,
                    )
                )
                return tools, diags
            for i, item in enumerate(nested):
                if isinstance(item, dict) and (
                    "functionDeclarations" in item or "function_declarations" in item
                ):
                    sub_tools, sub_diags = load_tools_from_data(
                item, source=f"{source}#{wrapper_key}[{i}]"
            )
                    tools.extend(sub_tools)
                    diags.extend(sub_diags)
                elif isinstance(item, dict):
                    spec = _extract_single_tool(item, source, idx=i)
                    if spec is None:
                        diags.append(
                            Diagnostic(
                                code="TSD001",
                                severity="error",
                                target="general",
                                tool_name=str(item.get("name") or f"{wrapper_key}[{i}]"),
                                json_path=f"$.{wrapper_key}[{i}]",
                                message="Unrecognized tool definition inside wrapper",
                                source=source,
                            )
                        )
                    else:
                        tools.append(spec)
                else:
                    diags.append(
                        Diagnostic(
                            code="TSD001",
                            severity="error",
                            target="general",
                            tool_name=f"{wrapper_key}[{i}]",
                            json_path=f"$.{wrapper_key}[{i}]",
                            message=(
                                f"Expected dict inside '{wrapper_key}', "
                                f"got {type(item).__name__}"
                            ),
                            source=source,
                        )
                    )
            return tools, diags

    # MCP JSON-RPC response: {"jsonrpc": "2.0", "result": {"tools": [...]}}
    if isinstance(data.get("result"), dict) and "tools" in data["result"]:
        return load_tools_from_data(data["result"], source=source)

    single = _extract_single_tool(data, source)
    if single is None:
        diags.append(
            Diagnostic(
                code="TSD001",
                severity="error",
                target="general",
                tool_name=Path(source).stem,
                json_path="$",
                message="Unrecognized tool or JSON Schema format",
                source=source,
            )
        )
    else:
        tools.append(single)
    return tools, diags


def _ast_type_to_schema(ann: ast.expr | None) -> tuple[dict[str, Any], bool]:
    """Translate a Python AST type annotation into a JSON Schema and nullable flag."""
    if ann is None:
        return {}, False

    if isinstance(ann, ast.Name):
        mapping: dict[str, dict[str, Any]] = {
            "str": {"type": "string"},
            "int": {"type": "integer"},
            "float": {"type": "number"},
            "bool": {"type": "boolean"},
            "list": {"type": "array", "items": {}},
            "dict": {"type": "object"},
            "None": {"type": "null"},
        }
        return mapping.get(ann.id, {}), ann.id == "None"

    if isinstance(ann, ast.Constant) and ann.value is None:
        return {"type": "null"}, True

    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        left, l_null = _ast_type_to_schema(ann.left)
        right, r_null = _ast_type_to_schema(ann.right)
        is_null = l_null or r_null
        non_null = [s for s, n in ((left, l_null), (right, r_null)) if not n and s]
        if len(non_null) == 1 and is_null:
            base = dict(non_null[0])
            if isinstance(base.get("type"), str):
                return {"type": [base["type"], "null"]}, True
            return {"anyOf": [base, {"type": "null"}]}, True
        variants = [s for s in (left, right) if s]
        return ({"anyOf": variants} if variants else {}), is_null

    if isinstance(ann, ast.Subscript):
        origin = ast.unparse(ann.value).split(".")[-1]
        if origin in ("list", "List", "Sequence"):
            item_schema, _ = _ast_type_to_schema(ann.slice)
            return {"type": "array", "items": item_schema or {"type": "string"}}, False
        if origin in ("dict", "Dict", "Mapping"):
            return {"type": "object"}, False
        if origin == "Optional":
            inner, _ = _ast_type_to_schema(ann.slice)
            if isinstance(inner.get("type"), str):
                return {"type": [inner["type"], "null"]}, True
            return {"anyOf": [inner or {"type": "string"}, {"type": "null"}]}, True
        if origin == "Literal":
            elts = ann.slice.elts if isinstance(ann.slice, ast.Tuple) else [ann.slice]
            vals = [e.value for e in elts if isinstance(e, ast.Constant)]
            if vals:
                py_types = {type(v) for v in vals}
                schema_obj: dict[str, Any] = {"enum": vals}
                if py_types == {str}:
                    schema_obj["type"] = "string"
                elif py_types == {int}:
                    schema_obj["type"] = "integer"
                elif py_types <= {int, float}:
                    schema_obj["type"] = "number"
                elif py_types == {bool}:
                    schema_obj["type"] = "boolean"
                return schema_obj, False

    return {}, False


def _decorator_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names: set[str] = set()
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, ast.Attribute):
            names.add(target.attr)
    return names


def load_tools_from_python(path: Path) -> list[ToolSpec]:
    """Statically extract functions decorated with @tool, @function_tool or @tool_plain."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    tools: list[ToolSpec] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if _TOOL_DECORATORS.isdisjoint(_decorator_names(node)):
            continue

        args = node.args.posonlyargs + node.args.args
        defaults_offset = len(args) - len(node.args.defaults)
        required: list[str] = []
        properties: dict[str, Any] = {}

        for idx, arg in enumerate(args):
            if arg.arg in ("self", "cls", "ctx", "context"):
                continue
            prop_schema, is_nullable = _ast_type_to_schema(arg.annotation)
            has_default = idx >= defaults_offset
            if has_default:
                default_node = node.args.defaults[idx - defaults_offset]
                if isinstance(default_node, ast.Constant) and default_node.value is not None:
                    prop_schema = dict(prop_schema)
                    prop_schema["default"] = default_node.value
            else:
                if not is_nullable:
                    required.append(arg.arg)
            properties[arg.arg] = prop_schema or {"type": "string"}

        doc = (ast.get_docstring(node) or "").strip()
        first_line = doc.splitlines()[0].strip() if doc else ""
        schema: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "required": required,
        }
        tools.append(
            ToolSpec(
                name=node.name,
                description=first_line,
                schema=schema,
                source=f"{path}:{node.lineno}",
                source_format="python-ast",
            )
        )
    return tools


def _iter_input_files(paths: list[Path]) -> list[Path]:
    files: list[Path] = []
    for p in paths:
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if any(part in _IGNORED_DIRS for part in child.parts):
                    continue
                if child.is_file() and child.suffix in (".json", ".py"):
                    files.append(child)
    return files


def load_tools_from_paths(paths: list[Path]) -> tuple[list[ToolSpec], list[Diagnostic]]:
    """Load tool schemas from files or directories without executing target code."""
    tools: list[ToolSpec] = []
    diags: list[Diagnostic] = []

    # Reject repeated markers before the first read can block or consume the stream.
    file_paths = [p for p in paths if str(p) != "-"]
    if len(paths) - len(file_paths) > 1:
        return [], [
            Diagnostic(
                code="TSD001",
                severity="error",
                target="general",
                tool_name="stdin",
                json_path="$",
                message="stdin (-) can only be specified once",
                source="<stdin>",
            )
        ]

    for path in paths:
        if str(path) == "-":
            try:
                raw = json.loads(sys.stdin.read())
            except json.JSONDecodeError as exc:
                diags.append(
                    Diagnostic(
                        code="TSD001",
                        severity="error",
                        target="general",
                        tool_name="stdin",
                        json_path="$",
                        message=f"Invalid JSON from stdin: {exc}",
                        source="<stdin>",
                    )
                )
                continue
            stdin_tools, stdin_diags = load_tools_from_data(raw, source="<stdin>")
            tools.extend(stdin_tools)
            diags.extend(stdin_diags)
            continue
        if not path.exists():
            diags.append(
                Diagnostic(
                    code="TSD001",
                    severity="error",
                    target="general",
                    tool_name=path.stem,
                    json_path="$",
                    message="Input path does not exist",
                    source=str(path),
                )
            )

    for file_path in _iter_input_files(file_paths):
        if file_path.suffix == ".py":
            try:
                tools.extend(load_tools_from_python(file_path))
            except SyntaxError as exc:
                diags.append(
                    Diagnostic(
                        code="TSD001",
                        severity="error",
                        target="general",
                        tool_name=file_path.stem,
                        json_path="$",
                        message=f"Failed to parse Python file: {exc}",
                        source=str(file_path),
                    )
                )
            continue

        try:
            raw = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            diags.append(
                Diagnostic(
                    code="TSD001",
                    severity="error",
                    target="general",
                    tool_name=file_path.stem,
                    json_path="$",
                    message=f"Invalid JSON: {exc}",
                    source=str(file_path),
                )
            )
            continue

        file_tools, file_diags = load_tools_from_data(raw, source=str(file_path))
        tools.extend(file_tools)
        diags.extend(file_diags)

    return tools, diags
