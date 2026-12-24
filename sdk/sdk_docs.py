"""The list of everything a script can do, read from botscape.py itself (its headings, functions and their first words), so it
is never out of date. The hub's and the website's Functions tab shows it: GET /api/functions."""
import ast
import re
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "botscape.py"
_kept = {}


def functions():
    """[{"title": heading, "functions": [{"call", "text", "more"}]}]"""
    changed = SOURCE.stat().st_mtime
    if _kept.get("at") != changed:
        _kept.update(at=changed, list=_read(SOURCE.read_text(encoding="utf-8")))
    return _kept["list"]


def _read(source):
    headings = [(n, m.group(1).strip()) for n, line in enumerate(source.splitlines(), 1)
                if (m := re.match(r"    # --- (.+?) -*$", line))]
    bot = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == "Bot")
    groups = []
    for f in bot.body:
        if not isinstance(f, ast.FunctionDef) or f.name.startswith("_"):
            continue
        title = next((t for n, t in reversed(headings) if n < f.lineno), "the character")
        if not groups or groups[-1]["title"] != title:
            groups.append({"title": title, "functions": []})
        text = " ".join(re.split(r"\n\s*\n", ast.get_docstring(f) or "")[0].split())
        more = "\n\n".join(re.split(r"\n\s*\n", ast.get_docstring(f) or "")[1:])
        prop = any(isinstance(d, ast.Name) and d.id == "property" for d in f.decorator_list)
        args = ast.unparse(f.args).removeprefix("self").removeprefix(", ")
        groups[-1]["functions"].append({"call": f"bot.{f.name}" + ("" if prop else f"({args})"), "text": text, "more": more})
    for g in groups:
        g["title"] = g["title"][:1].upper() + g["title"][1:]
    return groups
