"""homeops config loader.

Reads config.yaml. Caches in module global. Re-read with `reload()`.

We avoid PyYAML to keep deps zero. The config is hand-shaped enough that a
small handwritten parser is fine, but we'd prefer YAML — so try the stdlib-ish
path of importing yaml, and fall back to a minimal parser only if missing.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"

_cache: dict[str, Any] | None = None


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml  # type: ignore
        with path.open("r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except ModuleNotFoundError:
        return _mini_yaml(path.read_text(encoding="utf-8"))


def _mini_yaml(text: str) -> dict[str, Any]:
    """Tiny YAML subset parser: maps, scalars, lists of scalars, lists of maps,
    integers, floats, booleans, null, and quoted strings. Preserves indent
    structure. Not a general YAML parser — it just covers what config.yaml uses.
    """
    root: dict[str, Any] = {}
    stack: list[tuple[int, Any]] = [(-1, root)]

    def coerce(v: str) -> Any:
        v = v.strip()
        if v == "" or v == "null" or v == "~":
            return None
        if v in ("true", "True", "yes"):
            return True
        if v in ("false", "False", "no"):
            return False
        if (v.startswith('"') and v.endswith('"')) or \
           (v.startswith("'") and v.endswith("'")):
            return v[1:-1]
        try:
            if "." in v:
                return float(v)
            return int(v)
        except ValueError:
            return v

    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        i += 1
        line = raw.split("#", 1)[0].rstrip() if not _in_string(raw) else raw
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        body = line.strip()

        # pop stack to current scope
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1] if stack else root

        if body.startswith("- "):
            item_body = body[2:].strip()
            if isinstance(parent, list):
                if ":" in item_body and not item_body.startswith('"'):
                    # list of maps: first kv on this line
                    k, _, v = item_body.partition(":")
                    new_map: dict[str, Any] = {}
                    if v.strip():
                        new_map[k.strip()] = coerce(v)
                    parent.append(new_map)
                    stack.append((indent, new_map))
                else:
                    parent.append(coerce(item_body))
            else:
                # shouldn't really happen given how YAML lists work, but guard
                pass
        elif ":" in body:
            k, _, v = body.partition(":")
            key = k.strip()
            val = v.strip()
            if val == "":
                # peek next non-blank line to determine list vs map
                nxt_indent, nxt_body = _peek(lines, i)
                if nxt_body and nxt_body.startswith("- ") and \
                        nxt_indent > indent:
                    new_list: list[Any] = []
                    if isinstance(parent, dict):
                        parent[key] = new_list
                    stack.append((indent, new_list))
                else:
                    new_map2: dict[str, Any] = {}
                    if isinstance(parent, dict):
                        parent[key] = new_map2
                    stack.append((indent, new_map2))
            else:
                if isinstance(parent, dict):
                    parent[key] = coerce(val)

    return root


def _peek(lines: list[str], i: int) -> tuple[int, str]:
    while i < len(lines):
        ln = lines[i]
        s = ln.split("#", 1)[0].rstrip()
        if s.strip():
            return len(s) - len(s.lstrip()), s.strip()
        i += 1
    return 0, ""


def _in_string(line: str) -> bool:
    # crude: a colon inside quotes shouldn't be split as a comment
    return line.count('"') % 2 == 1 or line.count("'") % 2 == 1


def get() -> dict[str, Any]:
    global _cache
    if _cache is None:
        _cache = _load_yaml(CONFIG_PATH)
    return _cache


def reload() -> dict[str, Any]:
    global _cache
    _cache = None
    return get()


def root() -> Path:
    return ROOT


if __name__ == "__main__":
    import json
    print(json.dumps(get(), indent=2, default=str))
