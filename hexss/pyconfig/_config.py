import ast
import io
import keyword
import math
import re
import textwrap
import tokenize
from pathlib import Path
from pprint import pformat, pprint
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

from hexss.constants import BLUE, CYAN, END, YELLOW

_CODING_COMMENT_RE = re.compile(r"^\s*#.*coding[:=]\s*[-\w.]+")
_INTERNAL_ATTRS = frozenset({"_file", "_data", "_namespace_cache", "_assigned_names_cache", "_cache_stat"})
_SCOPE_BOUNDARY_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


class _TrackedMixin:
    """Mixin that invokes a callback whenever a mutable container is modified."""

    def __init__(self, on_change: Optional[Callable[[], None]]) -> None:
        super().__init__()
        object.__setattr__(self, "_on_change", on_change)

    def _get_callback(self) -> Optional[Callable[[], None]]:
        return object.__getattribute__(self, "_on_change")

    def _notify_change(self) -> None:
        callback = self._get_callback()
        if callback:
            callback()


class TrackedList(list, _TrackedMixin):
    """List subclass that triggers an auto-save callback on in-place mutations."""

    def __init__(
        self,
        items: Iterable[Any] = (),
        on_change: Optional[Callable[[], None]] = None,
        *,
        _cb: Optional[Callable[[], None]] = None,
    ) -> None:
        callback = on_change if on_change is not None else _cb
        list.__init__(self, items)
        _TrackedMixin.__init__(self, callback)

    def append(self, item: Any) -> None:
        wrapped = _wrap_mutables(item, self._get_callback())
        super().append(wrapped)
        self._notify_change()

    def extend(self, iterable: Iterable[Any]) -> None:
        callback = self._get_callback()
        wrapped = [_wrap_mutables(item, callback) for item in iterable]
        super().extend(wrapped)
        self._notify_change()

    def insert(self, index: int, item: Any) -> None:
        wrapped = _wrap_mutables(item, self._get_callback())
        super().insert(index, wrapped)
        self._notify_change()

    def remove(self, value: Any) -> None:
        super().remove(value)
        self._notify_change()

    def pop(self, index: int = -1) -> Any:
        result = super().pop(index)
        self._notify_change()
        return result

    def clear(self) -> None:
        super().clear()
        self._notify_change()

    def sort(self, *args: Any, **kwargs: Any) -> None:
        super().sort(*args, **kwargs)
        self._notify_change()

    def reverse(self) -> None:
        super().reverse()
        self._notify_change()

    def __setitem__(self, index: Any, value: Any) -> None:
        callback = self._get_callback()
        if isinstance(index, slice):
            wrapped: Any = [_wrap_mutables(item, callback) for item in value]
        else:
            wrapped = _wrap_mutables(value, callback)
        super().__setitem__(index, wrapped)
        self._notify_change()

    def __delitem__(self, index: Any) -> None:
        super().__delitem__(index)
        self._notify_change()

    def __iadd__(self, other: Iterable[Any]) -> "TrackedList":
        callback = self._get_callback()
        wrapped = [_wrap_mutables(item, callback) for item in other]
        super().__iadd__(wrapped)
        self._notify_change()
        return self

    def __imul__(self, count: int) -> "TrackedList":
        super().__imul__(count)
        self._notify_change()
        return self


class TrackedDict(dict, _TrackedMixin):
    """Dict subclass that triggers an auto-save callback on in-place mutations."""

    def __init__(
        self,
        mapping: Optional[Dict[Any, Any]] = None,
        on_change: Optional[Callable[[], None]] = None,
        *,
        _cb: Optional[Callable[[], None]] = None,
    ) -> None:
        callback = on_change if on_change is not None else _cb
        dict.__init__(self, {} if mapping is None else mapping)
        _TrackedMixin.__init__(self, callback)

    def __setitem__(self, key: Any, value: Any) -> None:
        wrapped = _wrap_mutables(value, self._get_callback())
        super().__setitem__(key, wrapped)
        self._notify_change()

    def __delitem__(self, key: Any) -> None:
        super().__delitem__(key)
        self._notify_change()

    def clear(self) -> None:
        super().clear()
        self._notify_change()

    def pop(self, *args: Any) -> Any:
        result = super().pop(*args)
        self._notify_change()
        return result

    def popitem(self) -> Tuple[Any, Any]:
        result = super().popitem()
        self._notify_change()
        return result

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key in self:
            return self[key]
        wrapped = _wrap_mutables(default, self._get_callback())
        super().__setitem__(key, wrapped)
        self._notify_change()
        return wrapped

    def update(self, *args: Any, **kwargs: Any) -> None:
        callback = self._get_callback()
        incoming = dict(*args, **kwargs)
        wrapped = {k: _wrap_mutables(v, callback) for k, v in incoming.items()}
        super().update(wrapped)
        self._notify_change()

    def __ior__(self, other: Any) -> "TrackedDict":
        callback = self._get_callback()
        incoming = dict(other)
        wrapped = {k: _wrap_mutables(v, callback) for k, v in incoming.items()}
        super().__ior__(wrapped)
        self._notify_change()
        return self


class TrackedSet(set, _TrackedMixin):
    """Set subclass that triggers an auto-save callback on in-place mutations."""

    def __init__(
        self,
        items: Iterable[Any] = (),
        on_change: Optional[Callable[[], None]] = None,
        *,
        _cb: Optional[Callable[[], None]] = None,
    ) -> None:
        callback = on_change if on_change is not None else _cb
        set.__init__(self, items)
        _TrackedMixin.__init__(self, callback)

    def __repr__(self) -> str:
        return repr(set(self))

    def add(self, element: Any) -> None:
        wrapped = _wrap_mutables(element, self._get_callback())
        super().add(wrapped)
        self._notify_change()

    def remove(self, element: Any) -> None:
        super().remove(element)
        self._notify_change()

    def discard(self, element: Any) -> None:
        super().discard(element)
        self._notify_change()

    def pop(self) -> Any:
        result = super().pop()
        self._notify_change()
        return result

    def clear(self) -> None:
        super().clear()
        self._notify_change()

    def update(self, *others: Iterable[Any]) -> None:
        callback = self._get_callback()
        wrapped_others = [[_wrap_mutables(item, callback) for item in other] for other in others]
        super().update(*wrapped_others)
        self._notify_change()

    def difference_update(self, *others: Iterable[Any]) -> None:
        super().difference_update(*others)
        self._notify_change()

    def intersection_update(self, *others: Iterable[Any]) -> None:
        super().intersection_update(*others)
        self._notify_change()

    def symmetric_difference_update(self, other: Iterable[Any]) -> None:
        super().symmetric_difference_update(other)
        self._notify_change()

    def __ior__(self, other: Any) -> "TrackedSet":
        super().__ior__(other)
        self._notify_change()
        return self

    def __iand__(self, other: Any) -> "TrackedSet":
        super().__iand__(other)
        self._notify_change()
        return self

    def __isub__(self, other: Any) -> "TrackedSet":
        super().__isub__(other)
        self._notify_change()
        return self

    def __ixor__(self, other: Any) -> "TrackedSet":
        super().__ixor__(other)
        self._notify_change()
        return self


# Backward-compatible aliases
SaveList = TrackedList
SaveDict = TrackedDict
SaveSet = TrackedSet


def _wrap_mutables(obj: Any, on_change: Optional[Callable[[], None]]) -> Any:
    """Recursively wrap list/dict/set containers so in-place edits trigger auto-save."""
    if isinstance(obj, list):
        return TrackedList((_wrap_mutables(v, on_change) for v in obj), on_change=on_change)
    if isinstance(obj, tuple):
        return tuple(_wrap_mutables(v, on_change) for v in obj)
    if isinstance(obj, dict):
        return TrackedDict({k: _wrap_mutables(v, on_change) for k, v in obj.items()}, on_change=on_change)
    if isinstance(obj, set):
        return TrackedSet((_wrap_mutables(v, on_change) for v in obj), on_change=on_change)
    return obj


def _unwrap_mutables(obj: Any) -> Any:
    """Recursively convert Tracked* containers back to plain Python types."""
    if isinstance(obj, list):
        return [_unwrap_mutables(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_unwrap_mutables(v) for v in obj)
    if isinstance(obj, dict):
        return {k: _unwrap_mutables(v) for k, v in obj.items()}
    if isinstance(obj, set):
        return {_unwrap_mutables(v) for v in obj}
    return obj


def _is_hashable_literal_key(key: Any) -> bool:
    if isinstance(key, (str, int, float, complex, bytes, bool, type(None))):
        return True
    if isinstance(key, tuple):
        return all(_is_hashable_literal_key(item) for item in key)
    return False


def _is_storable_value(value: Any) -> bool:
    """Return True if value can be safely serialized into Python literal syntax."""
    if isinstance(value, (str, int, float, complex, bytes, bool, type(None))):
        return True
    if isinstance(value, (list, tuple, set)):
        return all(_is_storable_value(item) for item in value)
    if isinstance(value, dict):
        return all(_is_hashable_literal_key(k) and _is_storable_value(v) for k, v in value.items())
    return False


def _is_numeric_constant(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float, complex))
        and not isinstance(node.value, bool)
    )


def _is_ast_literal(node: Optional[ast.AST]) -> bool:
    """Return True if AST node represents a static literal (including complex numbers and set())."""
    if node is None:
        return False
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, int, float, complex, bytes, bool, type(None)))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return _is_numeric_constant(node.operand)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        left_ok = _is_numeric_constant(node.left) or (
            isinstance(node.left, ast.UnaryOp)
            and isinstance(node.left.op, (ast.UAdd, ast.USub))
            and _is_numeric_constant(node.left.operand)
        )
        right_ok = isinstance(node.right, ast.Constant) and isinstance(node.right.value, complex)
        return left_ok and right_ok
    if isinstance(node, ast.Call):
        return (
            isinstance(node.func, ast.Name)
            and node.func.id == "set"
            and not node.args
            and not node.keywords
        )
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_ast_literal(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            key is not None and _is_ast_literal(key) and _is_ast_literal(val)
            for key, val in zip(node.keys, node.values)
        )
    return False


def _extract_simple_target(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    if isinstance(node, ast.AnnAssign) and node.simple and isinstance(node.target, ast.Name):
        return node.target.id
    return None


def _collect_nested_assigned_names(tree: ast.Module) -> Set[str]:
    """Find variable names assigned inside module-level control flow (if/try/for/with/match)."""
    nested_names: Set[str] = set()

    def walk_block(stmts: List[ast.stmt], is_top_level: bool) -> None:
        for stmt in stmts:
            if isinstance(stmt, _SCOPE_BOUNDARY_NODES):
                continue
            if not is_top_level:
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name):
                            nested_names.add(target.id)
                elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    nested_names.add(stmt.target.id)
                elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name):
                    nested_names.add(stmt.target.id)
            for child_field in ("body", "orelse", "finalbody"):
                child_stmts = getattr(stmt, child_field, None)
                if isinstance(child_stmts, list):
                    walk_block(child_stmts, is_top_level=False)
            handlers = getattr(stmt, "handlers", None)
            if isinstance(handlers, list):
                for handler in handlers:
                    walk_block(handler.body, is_top_level=False)
            cases = getattr(stmt, "cases", None)
            if isinstance(cases, list):
                for case in cases:
                    walk_block(case.body, is_top_level=False)

    walk_block(tree.body, is_top_level=True)
    return nested_names


def _collect_module_assigned_names(tree: ast.Module) -> Set[str]:
    """Return all variable names assigned at module scope (top-level or module control flow)."""
    names: Set[str] = set()

    def walk_block(stmts: List[ast.stmt]) -> None:
        for stmt in stmts:
            if isinstance(stmt, _SCOPE_BOUNDARY_NODES):
                continue
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        names.add(target.id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                names.add(stmt.target.id)
            elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name):
                names.add(stmt.target.id)
            for child_field in ("body", "orelse", "finalbody"):
                child_stmts = getattr(stmt, child_field, None)
                if isinstance(child_stmts, list):
                    walk_block(child_stmts)
            handlers = getattr(stmt, "handlers", None)
            if isinstance(handlers, list):
                for handler in handlers:
                    walk_block(handler.body)
            cases = getattr(stmt, "cases", None)
            if isinstance(cases, list):
                for case in cases:
                    walk_block(case.body)

    walk_block(tree.body)
    return names


def _validate_identifier(name: str) -> None:
    if not name or not name.isidentifier() or keyword.iskeyword(name):
        raise ValueError(f"Invalid Python identifier for config key: {name!r}")


class ConfigOps:
    """Operations namespace exposed via `cfg._ops` to avoid colliding with config keys."""

    def __init__(self, cfg: "Config") -> None:
        self._cfg = cfg

    def ensure_import(self, *imports: str) -> None:
        """Ensure the specified import statements exist in the config file."""
        self._cfg._ensure_import(*imports)

    def set_expr(self, name: str, code: str) -> None:
        """Set or replace a top-level Python expression or assignment in the config file."""
        self._cfg._set_expr(name, code)

    def set_nested(self, keys: Iterable[str], value: Any) -> None:
        """Set a nested dictionary key path, creating intermediate dicts if needed."""
        self._cfg._set_nested(keys, value)

    def pprint(self, title: Optional[str] = None) -> None:
        """Pretty-print stored literal configuration values."""
        self._cfg._pprint(title)

    def reload(self) -> None:
        """Force re-reading and re-executing the config file from disk."""
        self._cfg._reload()


class Config:
    """Python-file-backed configuration object with auto-save for literal values."""

    @property
    def _ops(self) -> ConfigOps:
        """Return the operations helper bound to this Config instance."""
        return ConfigOps(self)

    def __init__(
        self,
        config_file: Union[Path, str] = "config.py",
        default: str = "",
        *,
        default_text: Optional[str] = None,
    ) -> None:
        initial_code = default if default_text is None else default_text
        object.__setattr__(self, "_file", Path(config_file))
        object.__setattr__(self, "_data", {})
        object.__setattr__(self, "_namespace_cache", None)
        object.__setattr__(self, "_assigned_names_cache", None)
        object.__setattr__(self, "_cache_stat", None)

        if self._file.exists():
            self._load()
        else:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(initial_code, encoding="utf-8")
            if initial_code.strip():
                self._load()

    def __repr__(self) -> str:
        return pformat(_unwrap_mutables(self._data), indent=4, sort_dicts=False)

    def _invalidate_cache(self) -> None:
        object.__setattr__(self, "_namespace_cache", None)
        object.__setattr__(self, "_assigned_names_cache", None)
        object.__setattr__(self, "_cache_stat", None)

    def _get_file_stat(self) -> Optional[Tuple[int, int]]:
        try:
            stat = self._file.stat()
            return (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return None

    def _exec_namespace(self, code: str) -> Dict[str, Any]:
        resolved_file = self._file.resolve()
        parent_dir = resolved_file.parent

        def run_exec() -> Dict[str, Any]:
            ns: Dict[str, Any] = {"__file__": str(resolved_file), "__name__": "__config__"}
            exec(code, ns)
            return ns

        attempts = 0
        while True:
            try:
                return run_exec()
            except FileNotFoundError as exc:
                attempts += 1
                missing_raw = getattr(exc, "filename", None)
                missing = Path(missing_raw).resolve() if missing_raw else None
                can_create_dir = (
                    attempts <= 5
                    and missing is not None
                    and not missing.exists()
                    and missing.suffix == ""
                    and (parent_dir in missing.parents or missing.parent == parent_dir)
                )
                if not can_create_dir:
                    raise
                missing.mkdir(parents=True, exist_ok=True)

    def _get_cached_namespace(self, code: Optional[str] = None) -> Dict[str, Any]:
        current_stat = self._get_file_stat()
        if self._namespace_cache is not None and self._cache_stat == current_stat:
            return self._namespace_cache
        source = code if code is not None else (self._file.read_text(encoding="utf-8") if self._file.exists() else "")
        ns = self._exec_namespace(source)
        object.__setattr__(self, "_namespace_cache", ns)
        object.__setattr__(self, "_cache_stat", current_stat)
        return ns

    def _load(self) -> None:
        source = self._file.read_text(encoding="utf-8") if self._file.exists() else ""
        try:
            tree = ast.parse(source or "\n")
        except Exception as exc:
            raise RuntimeError(f"Failed to parse config: {exc}") from exc

        try:
            namespace = self._exec_namespace(source)
        except Exception as exc:
            raise RuntimeError(f"Failed to load config: {exc}") from exc

        object.__setattr__(self, "_namespace_cache", namespace)
        object.__setattr__(self, "_assigned_names_cache", _collect_module_assigned_names(tree))
        object.__setattr__(self, "_cache_stat", self._get_file_stat())

        nested_assigned = _collect_nested_assigned_names(tree)
        top_level_literal: Dict[str, bool] = {}
        for node in tree.body:
            key = _extract_simple_target(node)
            if key:
                rhs = getattr(node, "value", None)
                top_level_literal[key] = _is_ast_literal(rhs)

        raw = {
            key: value
            for key, value in namespace.items()
            if not key.startswith("__")
            and key in top_level_literal
            and top_level_literal[key]
            and key not in nested_assigned
            and _is_storable_value(value)
        }
        object.__setattr__(self, "_data", _wrap_mutables(raw, self._save))

    def _reload(self) -> None:
        """Force re-reading and re-executing the config file from disk."""
        self._invalidate_cache()
        self._load()

    def _split_inline_comment(self, line: str) -> Tuple[str, str]:
        try:
            for token in tokenize.generate_tokens(io.StringIO(line).readline):
                if token.type == tokenize.COMMENT:
                    col = token.start[1]
                    return line[:col].rstrip(), token.string
        except tokenize.TokenError:
            pass
        return line.rstrip(), ""

    def _format_value(
        self,
        value: Any,
        indent: str,
        key: str,
        annotation: Optional[str] = None,
    ) -> str:
        def pad(level: int) -> str:
            return " " * (level * 4)

        def fmt(val: Any, level: int) -> List[str]:
            val = _unwrap_mutables(val)
            if isinstance(val, float) and not isinstance(val, bool):
                if math.isnan(val):
                    return ["float('nan')"]
                if math.isinf(val):
                    return ["float('inf')" if val > 0 else "float('-inf')"]
            if isinstance(val, (str, int, complex, bytes, bool, type(None))):
                return [repr(val)]
            if isinstance(val, set):
                if not val:
                    return ["set()"]
                try:
                    items = sorted(val)
                except TypeError:
                    items = sorted(val, key=repr)
                lines = ["{"]
                for idx, item in enumerate(items):
                    item_lines = fmt(item, level + 1)
                    lines.append(f"{pad(level + 1)}{item_lines[0]}")
                    lines.extend(item_lines[1:])
                    if idx != len(items) - 1:
                        lines[-1] += ","
                lines.append(f"{pad(level)}}}")
                return lines
            if isinstance(val, (list, tuple)):
                is_tuple = isinstance(val, tuple)
                open_bracket, close_bracket = ("(", ")") if is_tuple else ("[", "]")
                if not val:
                    return [open_bracket + close_bracket]
                lines = [open_bracket]
                for idx, item in enumerate(val):
                    item_lines = fmt(item, level + 1)
                    lines.append(f"{pad(level + 1)}{item_lines[0]}")
                    lines.extend(item_lines[1:])
                    if idx != len(val) - 1 or (is_tuple and len(val) == 1):
                        lines[-1] += ","
                lines.append(f"{pad(level)}{close_bracket}")
                return lines
            if isinstance(val, dict):
                if not val:
                    return ["{}"]
                lines = ["{"]
                items = list(val.items())
                for idx, (dict_key, dict_val) in enumerate(items):
                    val_lines = fmt(dict_val, level + 1)
                    lines.append(f"{pad(level + 1)}{repr(dict_key)}: {val_lines[0]}")
                    lines.extend(val_lines[1:])
                    if idx != len(items) - 1:
                        lines[-1] += ","
                lines.append(f"{pad(level)}}}")
                return lines
            return [repr(val)]

        value_lines = fmt(value, level=0)
        assignment = f"{indent}{key}: {annotation} = " if annotation else f"{indent}{key} = "
        if len(value_lines) == 1:
            return f"{assignment}{value_lines[0]}"
        out = [f"{assignment}{value_lines[0]}"]
        out.extend(f"{indent}{line}" for line in value_lines[1:])
        return "\n".join(out)

    def _save(self) -> None:
        source = self._file.read_text(encoding="utf-8") if self._file.exists() else ""
        lines = source.splitlines()
        try:
            tree = ast.parse(source or "\n")
        except SyntaxError as exc:
            raise RuntimeError(f"Cannot save config because {self._file} has a syntax error: {exc}") from exc

        spans: Dict[str, Tuple[int, int, str, Optional[str]]] = {}
        for node in tree.body:
            key = _extract_simple_target(node)
            if key and key in self._data:
                start = getattr(node, "lineno", 1) - 1
                end = getattr(node, "end_lineno", node.lineno) - 1
                indent = ""
                if 0 <= start < len(lines):
                    match = re.match(r"^(\s*)", lines[start])
                    indent = match.group(1) if match else ""
                annotation: Optional[str] = None
                if isinstance(node, ast.AnnAssign):
                    annotation = ast.get_source_segment(source, node.annotation)
                spans[key] = (start, end, indent, annotation)

        start_to_keys: Dict[int, List[str]] = {}
        for key, (start, _end, _indent, _ann) in spans.items():
            start_to_keys.setdefault(start, []).append(key)

        out: List[str] = []
        line_idx = 0
        seen: Set[str] = set()
        while line_idx < len(lines):
            if line_idx in start_to_keys:
                keys_on_line = start_to_keys[line_idx]
                max_end = max(spans[k][1] for k in keys_on_line)
                if len(keys_on_line) == 1:
                    key = keys_on_line[0]
                    start, end, indent, annotation = spans[key]
                    comment = ""
                    if start == end:
                        _, inline_comment = self._split_inline_comment(lines[start])
                        comment = f" {inline_comment}" if inline_comment else ""
                    block = self._format_value(self._data[key], indent, key, annotation)
                    if comment and "\n" not in block:
                        block += comment
                    out.append(block)
                    seen.add(key)
                else:
                    for key in keys_on_line:
                        _start, _end, indent, annotation = spans[key]
                        out.append(self._format_value(self._data[key], indent, key, annotation))
                        seen.add(key)
                line_idx = max_end + 1
            else:
                out.append(lines[line_idx])
                line_idx += 1

        missing = [k for k in self._data.keys() if k not in seen and k not in spans]
        for key in missing:
            out.append(self._format_value(self._data[key], indent="", key=key))

        new_source = "\n".join(out)
        if new_source and not new_source.endswith("\n"):
            new_source += "\n"
        self._file.write_text(new_source, encoding="utf-8")
        self._invalidate_cache()

    def _get_assigned_object(self, name: str) -> Any:
        current_stat = self._get_file_stat()
        source: Optional[str] = None

        if self._assigned_names_cache is not None and self._cache_stat == current_stat:
            assigned_names = self._assigned_names_cache
        else:
            source = self._file.read_text(encoding="utf-8") if self._file.exists() else ""
            try:
                tree = ast.parse(source or "\n")
            except SyntaxError as exc:
                raise RuntimeError(f"Failed to parse config {self._file}: {exc}") from exc
            assigned_names = _collect_module_assigned_names(tree)
            if self._cache_stat != current_stat:
                object.__setattr__(self, "_namespace_cache", None)
            object.__setattr__(self, "_assigned_names_cache", assigned_names)
            object.__setattr__(self, "_cache_stat", current_stat)

        if name not in assigned_names:
            raise KeyError(name)

        if self._namespace_cache is not None and self._cache_stat == current_stat:
            namespace = self._namespace_cache
        else:
            if source is None:
                source = self._file.read_text(encoding="utf-8") if self._file.exists() else ""
            namespace = self._exec_namespace(source)
            object.__setattr__(self, "_namespace_cache", namespace)
            object.__setattr__(self, "_cache_stat", current_stat)

        if name not in namespace:
            raise KeyError(name)
        return namespace[name]

    def __getattr__(self, key: str) -> Any:
        if key.startswith("__") and key.endswith("__"):
            raise AttributeError(key)
        if key in self._data:
            return self._data[key]
        try:
            return self._get_assigned_object(key)
        except KeyError:
            return None

    def __setattr__(self, key: str, value: Any) -> None:
        if key == "_ops":
            raise AttributeError("Cannot overwrite read-only attribute '_ops'")
        if key in _INTERNAL_ATTRS:
            super().__setattr__(key, value)
            return
        _validate_identifier(key)
        if key.startswith("_"):
            print(f"{YELLOW}Warning: {key}, You shouldn't start with '_'{END}")
        if not _is_storable_value(value):
            raise TypeError(
                f"Config attribute {key!r} only accepts storable literal values; "
                f"got {type(value).__name__}. Use _ops.set_expr() for Python expressions."
            )
        self._data[key] = _wrap_mutables(value, self._save)
        self._save()

    def __delattr__(self, key: str) -> None:
        if key == "_ops" or key in _INTERNAL_ATTRS:
            raise AttributeError(f"Cannot delete internal attribute {key!r}")

        removed_from_data = key in self._data
        if removed_from_data:
            del self._data[key]

        source = self._file.read_text(encoding="utf-8") if self._file.exists() else ""
        lines = source.splitlines()
        tree = ast.parse(source or "\n")

        spans_to_remove: List[Tuple[int, int]] = []
        for node in tree.body:
            if _extract_simple_target(node) == key:
                start = node.lineno - 1
                end = getattr(node, "end_lineno", node.lineno) - 1
                spans_to_remove.append((start, end))

        if not removed_from_data and not spans_to_remove:
            raise AttributeError(f"'Config' object has no attribute {key!r}")

        for start, end in reversed(spans_to_remove):
            del lines[start : end + 1]

        new_source = "\n".join(lines)
        if new_source and not new_source.endswith("\n"):
            new_source += "\n"
        self._file.write_text(new_source, encoding="utf-8")
        self._invalidate_cache()

    def _set_nested(self, keys: Iterable[str], value: Any) -> None:
        key_list = list(keys)
        if not key_list:
            raise ValueError("keys must not be empty")
        if not _is_storable_value(value):
            raise TypeError(
                f"Nested value at {key_list!r} must be a storable literal; got {type(value).__name__}."
            )
        _validate_identifier(key_list[0])
        if len(key_list) == 1:
            setattr(self, key_list[0], value)
            return

        target: Any = self._data
        for key in key_list[:-1]:
            if key not in target or not isinstance(target[key], dict):
                dict.__setitem__(target, key, TrackedDict({}, on_change=self._save))
            target = target[key]
        dict.__setitem__(target, key_list[-1], _wrap_mutables(value, self._save))
        self._save()

    def _update(self, path: Iterable[str], value: Any) -> None:
        """Backward-compatible alias for _set_nested()."""
        self._set_nested(path, value)

    def _pprint(self, title: Optional[str] = None, *, head: Optional[str] = None) -> None:
        heading = title if title is not None else head
        if heading:
            print(f"{BLUE}{heading}{END}")
        print(end=f"{CYAN}")
        pprint(_unwrap_mutables(self._data))
        print(f"{END}")

    def _ensure_import(self, *imports: str) -> None:
        source = self._file.read_text(encoding="utf-8") if self._file.exists() else ""
        lines = source.splitlines()

        try:
            tree = ast.parse(source or "\n")
        except SyntaxError as exc:
            raise RuntimeError(f"Cannot edit imports because {self._file} has a syntax error: {exc}") from exc

        normalized_inputs: List[str] = []
        for raw in imports:
            stripped = (raw or "").strip()
            if not stripped:
                continue
            low = stripped.lower()
            if low.startswith("import ") or low.startswith("from "):
                normalized_inputs.append(stripped)
            else:
                for part in stripped.split(","):
                    part = part.strip()
                    if part:
                        normalized_inputs.append(f"import {part}")

        parsed_requests: List[Union[ast.Import, ast.ImportFrom]] = []
        for stmt_text in normalized_inputs:
            try:
                mod = ast.parse(stmt_text)
            except SyntaxError as exc:
                raise ValueError(f"Invalid import statement {stmt_text!r}: {exc}") from exc
            if len(mod.body) != 1 or not isinstance(mod.body[0], (ast.Import, ast.ImportFrom)):
                raise ValueError(f"Expected an import statement, got {stmt_text!r}")
            parsed_requests.append(mod.body[0])

        import_nodes: List[Union[ast.Import, ast.ImportFrom]] = [
            node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        existing_imports: Set[Tuple[str, Optional[str]]] = set()
        from_nodes_by_key: Dict[Tuple[str, int], List[ast.ImportFrom]] = {}

        for node in import_nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    existing_imports.add((alias.name, alias.asname))
            else:
                key = (node.module or "", node.level or 0)
                from_nodes_by_key.setdefault(key, []).append(node)

        def format_alias(alias: ast.alias) -> str:
            return f"{alias.name} as {alias.asname}" if alias.asname else alias.name

        pending_new_imports: List[str] = []
        pending_new_future: List[str] = []
        pending_new_from: Dict[Tuple[str, int], List[ast.alias]] = {}
        pending_merges: Dict[ast.ImportFrom, List[ast.alias]] = {}

        for req in parsed_requests:
            if isinstance(req, ast.Import):
                missing_aliases = [
                    alias for alias in req.names if (alias.name, alias.asname) not in existing_imports
                ]
                for alias in missing_aliases:
                    existing_imports.add((alias.name, alias.asname))
                    pending_new_imports.append(f"import {format_alias(alias)}")
                continue

            key = (req.module or "", req.level or 0)
            matching_nodes = from_nodes_by_key.get(key, [])
            existing_pairs: Set[Tuple[str, Optional[str]]] = {
                (alias.name, alias.asname)
                for node in matching_nodes
                for alias in node.names
            }
            existing_bound_names: Set[str] = {
                (alias.asname or alias.name)
                for node in matching_nodes
                for alias in node.names
            }

            merge_target: Optional[ast.ImportFrom] = None
            for node in matching_nodes:
                if not any(alias.name == "*" for alias in node.names):
                    merge_target = node
                    break

            for alias in req.names:
                pair = (alias.name, alias.asname)
                if pair in existing_pairs:
                    continue
                bound_name = alias.asname or alias.name
                has_star = alias.name == "*"
                if (
                    merge_target is not None
                    and not has_star
                    and key != ("__future__", 0)
                    and bound_name not in existing_bound_names
                ):
                    pending_merges.setdefault(merge_target, []).append(alias)
                    existing_pairs.add(pair)
                    existing_bound_names.add(bound_name)
                else:
                    if key == ("__future__", 0):
                        dots = "." * key[1]
                        pending_new_future.append(f"from {dots}{key[0]} import {format_alias(alias)}")
                    else:
                        pending_new_from.setdefault(key, []).append(alias)
                    existing_pairs.add(pair)
                    existing_bound_names.add(bound_name)

        if pending_merges:
            edits: List[Tuple[int, int, List[str]]] = []
            for target_node, additions in pending_merges.items():
                start = target_node.lineno - 1
                end = getattr(target_node, "end_lineno", target_node.lineno) - 1
                add_text = ", ".join(format_alias(alias) for alias in additions)
                if start == end:
                    code_part, comment_part = self._split_inline_comment(lines[start])
                    stripped_code = code_part.rstrip()
                    if stripped_code.endswith(")"):
                        paren_idx = stripped_code.rfind(")")
                        before, after = stripped_code[:paren_idx], stripped_code[paren_idx:]
                        comma = "" if before.rstrip().endswith(("(", ",")) else ","
                        updated_line = f"{before}{comma} {add_text}{after}"
                    else:
                        comma = "" if stripped_code.endswith(",") else ","
                        updated_line = f"{stripped_code}{comma} {add_text}"
                    if comment_part:
                        updated_line = f"{updated_line} {comment_part}"
                    edits.append((start, end, [updated_line]))
                else:
                    chunk_lines = list(lines[start : end + 1])
                    last_code, last_comment = self._split_inline_comment(chunk_lines[-1])
                    paren_idx = last_code.rfind(")")
                    if paren_idx != -1:
                        before_paren = last_code[:paren_idx]
                        after_paren = last_code[paren_idx:]
                        has_prev_comma = False
                        for prev_line in reversed(chunk_lines[:-1]):
                            prev_code, _ = self._split_inline_comment(prev_line)
                            if prev_code.strip():
                                has_prev_comma = prev_code.rstrip().endswith(("(", ","))
                                break
                        if before_paren.strip():
                            comma = "" if before_paren.rstrip().endswith(("(", ",")) else ","
                            chunk_lines[-1] = f"{before_paren}{comma} {add_text}{after_paren}"
                        else:
                            if not has_prev_comma and len(chunk_lines) >= 2:
                                for idx in range(len(chunk_lines) - 2, -1, -1):
                                    prev_code, prev_comment = self._split_inline_comment(chunk_lines[idx])
                                    if prev_code.strip():
                                        chunk_lines[idx] = f"{prev_code},{(' ' + prev_comment) if prev_comment else ''}"
                                        break
                            item_indent = "    "
                            for candidate in chunk_lines[1:-1]:
                                stripped_candidate = candidate.lstrip()
                                if stripped_candidate and not stripped_candidate.startswith("#"):
                                    item_indent = candidate[: len(candidate) - len(stripped_candidate)]
                                    break
                            chunk_lines.insert(-1, f"{item_indent}{add_text}")
                            chunk_lines[-1] = f"{before_paren}{after_paren}"
                        if last_comment:
                            chunk_lines[-1] = f"{chunk_lines[-1]} {last_comment}"
                        edits.append((start, end, chunk_lines))
                    else:
                        joined_code = "\n".join(chunk_lines)
                        edits.append((start, end, f"{joined_code}, {add_text}".splitlines()))

            for start, end, new_lines in sorted(edits, key=lambda item: item[0], reverse=True):
                lines[start : end + 1] = new_lines

        new_import_lines: List[str] = list(pending_new_imports)
        for (module, level), aliases in pending_new_from.items():
            dots = "." * level
            alias_text = ", ".join(format_alias(alias) for alias in aliases)
            new_import_lines.append(f"from {dots}{module} import {alias_text}")

        if pending_new_future or new_import_lines:
            # Re-parse after merge edits so line numbers match current `lines`.
            updated_tree = ast.parse("\n".join(lines) or "\n")
            header_end = 0
            if lines and lines[0].startswith("#!"):
                header_end = 1
            if header_end < len(lines) and _CODING_COMMENT_RE.match(lines[header_end]):
                header_end += 1
            if (
                updated_tree.body
                and isinstance(updated_tree.body[0], ast.Expr)
                and isinstance(updated_tree.body[0].value, ast.Constant)
                and isinstance(updated_tree.body[0].value.value, str)
            ):
                doc_end = getattr(updated_tree.body[0], "end_lineno", updated_tree.body[0].lineno)
                header_end = max(header_end, doc_end)

            if pending_new_future:
                future_idx = header_end
                while future_idx < len(lines) and lines[future_idx].strip() == "":
                    future_idx += 1
                lines[future_idx:future_idx] = pending_new_future
                updated_tree = ast.parse("\n".join(lines) or "\n")

            insert_idx = header_end
            for node in updated_tree.body:
                if (
                    isinstance(node, ast.Expr)
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                    and node is updated_tree.body[0]
                ):
                    continue
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    insert_idx = max(insert_idx, getattr(node, "end_lineno", node.lineno))
                else:
                    break

            if new_import_lines:
                pre_blank = insert_idx > 0 and insert_idx <= len(lines) and lines[insert_idx - 1].strip() != ""
                post_blank = insert_idx < len(lines) and lines[insert_idx].strip() != ""
                to_insert: List[str] = []
                if pre_blank:
                    to_insert.append("")
                to_insert.extend(new_import_lines)
                if post_blank:
                    to_insert.append("")
                lines[insert_idx:insert_idx] = to_insert

        new_source = "\n".join(lines)
        if new_source and not new_source.endswith("\n"):
            new_source += "\n"
        self._file.write_text(new_source, encoding="utf-8")
        self._invalidate_cache()

    def _set_expr(self, name: str, code: str) -> None:
        _validate_identifier(name)
        dedented = textwrap.dedent(code).strip()
        if not dedented:
            raise ValueError("code must not be empty")

        def needs_wrap(target_name: str, snippet: str) -> bool:
            try:
                mod = ast.parse(snippet)
            except SyntaxError:
                return True
            if len(mod.body) != 1:
                return True
            return _extract_simple_target(mod.body[0]) != target_name

        block = f"{name} = {dedented}" if needs_wrap(name, dedented) else dedented
        try:
            ast.parse(block)
        except SyntaxError as exc:
            raise ValueError(f"Invalid Python expression/assignment for {name!r}: {exc}") from exc

        source = self._file.read_text(encoding="utf-8") if self._file.exists() else ""
        lines = source.splitlines()
        try:
            tree = ast.parse(source or "\n")
        except SyntaxError as exc:
            raise RuntimeError(f"Cannot update {name!r} because {self._file} has a syntax error: {exc}") from exc

        target_span: Optional[Tuple[int, int]] = None
        for node in tree.body:
            if _extract_simple_target(node) == name:
                target_span = (node.lineno - 1, getattr(node, "end_lineno", node.lineno) - 1)
                break

        block_lines = block.splitlines()
        if target_span is not None:
            start, end = target_span
            lines[start : end + 1] = block_lines
        else:
            if lines and lines[-1].strip() != "":
                lines.append("")
            lines.extend(block_lines)

        new_source = "\n".join(lines)
        if new_source and not new_source.endswith("\n"):
            new_source += "\n"
        self._file.write_text(new_source, encoding="utf-8")
        self._invalidate_cache()

        new_tree = ast.parse(new_source or "\n")
        nested_assigned = _collect_nested_assigned_names(new_tree)
        last_rhs: Optional[ast.AST] = None
        for node in new_tree.body:
            if _extract_simple_target(node) == name:
                last_rhs = getattr(node, "value", None)

        if _is_ast_literal(last_rhs) and name not in nested_assigned:
            namespace = self._get_cached_namespace(new_source)
            if name in namespace and _is_storable_value(namespace[name]):
                self._data[name] = _wrap_mutables(namespace[name], self._save)
            else:
                self._data.pop(name, None)
        else:
            self._data.pop(name, None)

    def _update_block(self, name: str, code: str) -> None:
        """Backward-compatible alias for _set_expr()."""
        self._set_expr(name, code)


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg = Config(Path(tmpdir) / "config.py")
        cfg.x = 1
        cfg.y = 2.06
        cfg.z = 3 + 2j
        cfg.a = "abc"
        cfg.b = b"abc"
        cfg.c = True
        cfg.users = ["alice", "bob"]
        cfg.users.append("charlie")
        cfg.settings = {"theme": "dark", "retries": 3}
        cfg.settings["theme"] = "light"

        cfg._ops.ensure_import(
            "from pathlib import Path",
            "os, sys, json",
            "from typing import Dict, List",
            "from typing import Optional as Opt",
        )
        cfg._ops.set_expr("base_dir", "Path(__file__).parent")
        cfg._ops.set_nested(["rects", "r1", "x"], 15)
        cfg._ops.pprint("Current literal config:")
