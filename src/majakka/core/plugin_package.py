"""Reads a plugin package from an archive and checks it, without running any code of the plugin.

What the plugin says about itself is in its ``manifest.json``: a copy of ``PluginManifest`` that its
author makes with ``majakka plugin-manifest``. The code is only parsed. Every problem is collected,
so that the author can fix all of them at once.
"""

from __future__ import annotations

import ast
import gzip
import importlib.util
import io
import json
import sys
import tarfile
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

import majakka.core.models
import majakka.core.plugins
from majakka.core.plugins import PLUGIN_API_VERSION, Plugin, PluginManifest
from majakka.core.plugins.capabilities import CAPABILITY_PROTOCOLS, HealthChecker
from majakka.core.plugins.manager import api_problem, contract_problems, members

MANIFEST = "manifest.json"
INIT = "__init__.py"
COMMAND = "majakka plugin-manifest <folder of the plugin>"

MAX_ARCHIVE = 10_000_000  # bytes, as it is sent
MAX_UNPACKED = 50_000_000  # bytes of the whole archive
MAX_PACKAGE = 10_000_000  # bytes of the plugin itself, unpacked
MAX_FILES = 5000  # in the archive
MAX_MANIFEST = 2_000_000  # bytes

PUBLIC_API = {
    "majakka.core.plugins": majakka.core.plugins,
    "majakka.core.models": majakka.core.models,
}
# Plugins reach hosts and servers with ctx.transports, which checks keys and certificates.
CONNECTIONS = frozenset(
    (
        *("socket", "socketserver", "subprocess", "ftplib", "imaplib", "poplib", "smtplib"),
        *("http.client", "urllib.request", "xmlrpc.client", "asyncssh", "paramiko", "pypsrp"),
        *("httpx", "httpx2", "requests", "aiohttp", "urllib3", "websockets", "ldap3"),
    )
)
COMPILED = {".pyc", ".pyo", ".so", ".pyd", ".dll", ".dylib"}


@dataclass(frozen=True)
class Problem:
    text: str
    fix: str = ""  # what to do about it


class PackageError(ValueError):
    """It cannot be imported. For the user."""

    def __init__(self, *problems: Problem) -> None:
        super().__init__(" ".join(p.text for p in problems))
        self.problems = list(problems)


@dataclass(frozen=True)
class PluginPackage:
    manifest: PluginManifest
    files: dict[str, bytes]  # by path in the package

    @property
    def size(self) -> int:
        return sum(map(len, self.files.values()))


# ------------------------------------------------------------------ the archive
@dataclass
class Archive:
    files: dict[str, bytes] = field(default_factory=dict)
    links: set[str] = field(default_factory=set)  # and devices: whatever is not a file or folder


def _unsafe(name: str) -> bool:
    path = PurePosixPath(name)
    return (
        path.is_absolute()
        or ".." in path.parts
        or any(c in "\\:" or not c.isprintable() for c in name)
    )


def read_archive(data: bytes) -> Archive:
    """The files in a .tar.gz, in memory: nothing is unpacked to the disk. Raises PackageError."""
    if len(data) > MAX_ARCHIVE:
        raise PackageError(
            Problem(f"The archive is larger than {MAX_ARCHIVE // 1_000_000} MB.", SMALLER)
        )
    try:
        # Unpacked up to the limit, so that a small archive cannot become a huge one.
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as packed:
            tar = packed.read(MAX_UNPACKED + 1)
    except (OSError, EOFError, zlib.error):
        raise PackageError(NOT_AN_ARCHIVE) from None
    if len(tar) > MAX_UNPACKED:
        raise PackageError(
            Problem(f"The archive unpacks to more than {MAX_UNPACKED // 1_000_000} MB.", SMALLER)
        )
    found, unsafe = Archive(), []
    try:
        with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as archive:
            for count, member in enumerate(archive):
                if count >= MAX_FILES:
                    raise PackageError(
                        Problem(f"The archive has more than {MAX_FILES} files.", SMALLER)
                    )
                if _unsafe(member.name):
                    unsafe.append(member.name)
                    continue
                name = str(PurePosixPath(member.name))
                if member.isreg():
                    content = archive.extractfile(member)
                    found.files[name] = content.read() if content else b""
                elif not member.isdir():
                    found.links.add(name)
    except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
        if isinstance(exc, PackageError):
            raise
        raise PackageError(NOT_AN_ARCHIVE) from None
    if unsafe:
        raise PackageError(
            *(
                Problem(
                    f"The archive has a file with an unsafe path: {name[:200]!r}.",
                    "Paths have to be relative, without '..', backslashes or colons.",
                )
                for name in unsafe[:10]
            )
        )
    return found


SMALLER = "Pack only the folder of the plugin, without its tests, pictures and history."
NOT_AN_ARCHIVE = Problem(
    "This is not a complete .tgz or .tar.gz file.",
    "Make one with: tar czf my-plugin.tgz <folder of the plugin>",
)


# ------------------------------------------------------------------ the package in it
def _inside(path: str, folder: str) -> bool:
    return not folder or path == folder or path.startswith(f"{folder}/")


def find_package(archive: Archive, below: str = "") -> tuple[str, dict[str, bytes]]:
    """The only plugin in the archive, or in the folder ``below``: the name of its folder, and its
    files. Raises PackageError."""
    files = {p: d for p, d in archive.files.items() if _inside(p, below)}
    if not files:
        where = f"The folder {below!r}" if below else "The archive"
        raise PackageError(Problem(f"{where} is empty, or not there."))
    folders = {
        "" if str(PurePosixPath(p).parent) == "." else str(PurePosixPath(p).parent)
        for p in files
        if PurePosixPath(p).name == INIT
    }

    def file(folder: str, name: str) -> str:
        return f"{folder}/{name}" if folder else name

    found = sorted(f for f in folders if file(f, MANIFEST) in files)
    if len(found) > 1:
        raise PackageError(
            Problem(
                f"There is more than one plugin: {', '.join(found[:10])}.",
                "Import them one by one: pack only the folder of one, or link to it on GitHub.",
            )
        )
    if not found:
        likely = sorted(f for f in folders if b"PLUGIN" in files[file(f, INIT)])
        if likely:
            raise PackageError(
                Problem(
                    f"The plugin in {likely[0] or 'the archive'!r} has no {MANIFEST}.",
                    f"Its author makes it with: {COMMAND}",
                )
            )
        raise PackageError(
            Problem(
                f"There is no plugin in it: no folder with an {INIT} and a {MANIFEST}.",
                "docs/plugins.md, under Importing, says how to pack one.",
            )
        )
    folder = found[0]
    if links := sorted(p for p in archive.links if _inside(p, folder)):
        raise PackageError(
            *(
                Problem(f"{p} is a link or a device.", "Put the file itself there.")
                for p in links[:10]
            )
        )
    start = len(folder) + 1 if folder else 0
    package = {p[start:]: d for p, d in files.items() if _inside(p, folder)}
    # What Python makes itself again.
    kept = {p: d for p, d in package.items() if "__pycache__" not in PurePosixPath(p).parts}
    return PurePosixPath(folder).name, kept


# ------------------------------------------------------------------ the manifest
def _minor(version: str) -> int:
    return int(version.split(".")[1])


def read_manifest(data: bytes) -> PluginManifest:
    """Raises PackageError with everything that is wrong with it."""
    if len(data) > MAX_MANIFEST:
        raise PackageError(Problem(f"{MANIFEST} is larger than {MAX_MANIFEST // 1_000_000} MB."))
    try:
        given = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise PackageError(
            Problem(f"{MANIFEST} is not valid JSON: {exc}", f"Make it again with: {COMMAND}")
        ) from None
    api = given.get("api_version") if isinstance(given, dict) else None
    parts = api.split(".") if isinstance(api, str) else []
    if len(parts) != 2 or not all(p.isascii() and p.isdecimal() and len(p) < 6 for p in parts):
        raise PackageError(
            Problem(
                f"{MANIFEST} does not say which plugin API the plugin was written for.",
                f"It needs an api_version, such as {PLUGIN_API_VERSION!r}. "
                f"Make the file with: {COMMAND}",
            )
        )
    # First: what else seems wrong may only be because of this.
    assert isinstance(api, str)
    if api_problem(api):
        newer = int(parts[0]) > int(PLUGIN_API_VERSION.split(".")[0])
        raise PackageError(
            Problem(
                f"The plugin was written for plugin API {api}, and this version of Majakka has "
                f"{PLUGIN_API_VERSION}.",
                "Update Majakka first."
                if newer
                else "The plugin has to be updated by its author. The changelog of Majakka says "
                "what changed.",
            )
        )
    if _minor(api) > _minor(PLUGIN_API_VERSION):
        raise PackageError(
            Problem(
                f"The plugin needs plugin API {api}, and this version of Majakka has "
                f"{PLUGIN_API_VERSION}.",
                "Update Majakka first.",
            )
        )
    try:
        # As JSON: lists and names of choices are then read as in the file.
        return PluginManifest.model_validate_json(data)
    except ValidationError as exc:
        raise PackageError(
            *(
                Problem(
                    f"{MANIFEST}: "
                    + (f"{'.'.join(map(str, e['loc']))}: " if e["loc"] else "")
                    + e["msg"].removeprefix("Value error, "),
                    "Correct it in the manifest of the plugin, and make the file again."
                    if n == 0
                    else "",
                )
                for n, e in enumerate(exc.errors(include_url=False, include_input=False)[:20])
            )
        ) from None


def write_manifest(manifest: PluginManifest) -> str:
    """The contents of manifest.json: what differs from the defaults, and always the API."""
    given: dict[str, Any] = manifest.model_dump(mode="json", exclude_defaults=True)
    given["api_version"] = manifest.api_version
    return json.dumps(given, indent=2, ensure_ascii=False) + "\n"


def same_manifest(one: PluginManifest, other: PluginManifest) -> list[str]:
    """The fields in which they differ. Not the API version: a plugin that leaves it out has that
    of the Majakka that it runs in."""
    return [
        name
        for name in PluginManifest.model_fields
        if name != "api_version" and getattr(one, name) != getattr(other, name)
    ]


# ------------------------------------------------------------------ the code
class _Imports(ast.NodeVisitor):
    """The imports that run: not those for type checkers. ``optional``: the plugin can do without,
    as it catches the error."""

    def __init__(self) -> None:
        self.found: list[tuple[ast.Import | ast.ImportFrom, bool]] = []
        self._optional = False

    def visit_Import(self, node: ast.Import) -> None:
        self.found.append((node, self._optional))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self.found.append((node, self._optional))

    def visit_If(self, node: ast.If) -> None:
        if _last_name(node.test) == "TYPE_CHECKING":
            for part in node.orelse:
                self.visit(part)
        else:
            self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> None:
        caught = {
            _last_name(t)
            for h in node.handlers
            for t in (h.type.elts if isinstance(h.type, ast.Tuple) else [h.type])
        }
        before = self._optional
        self._optional = before or bool(caught & {"ImportError", "ModuleNotFoundError"})
        for part in node.body:
            self.visit(part)
        self._optional = before
        for other in (*node.handlers, *node.orelse, *node.finalbody):
            self.visit(other)


def _last_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Subscript):  # Base[int]
        node = node.value
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _installed(module: str) -> bool:
    if module in sys.stdlib_module_names:
        return True
    try:
        return importlib.util.find_spec(module) is not None  # top level only: imports nothing
    except (ImportError, ValueError):
        return False


def _is_connection(module: str) -> bool:
    return any(module == c or module.startswith(f"{c}.") for c in CONNECTIONS)


def _import_problem(module: str, name: str, optional: bool, own: str) -> Problem | None:
    """``name``: what is imported from the module, or "" for the module itself."""
    top = module.split(".")[0]
    whole = f"{module}.{name}" if name else module
    if top == "majakka":
        if whole in PUBLIC_API or (name == "*" and module in PUBLIC_API):
            return None
        if module not in PUBLIC_API:
            return Problem(
                f"imports {whole}, which is not part of the plugin API",
                f"Plugins import only from {' and '.join(PUBLIC_API)}.",
            )
        if not hasattr(PUBLIC_API[module], name):
            return Problem(f"imports {name} from {module}, which does not have it")
        return None
    if _is_connection(module) or (name and _is_connection(whole)):
        return Problem(
            f"imports {whole} to make connections or run programs itself",
            "Plugins reach hosts and servers with ctx.transports.",
        )
    if _installed(top) or optional:
        return None
    if top == own:
        return Problem(
            f"imports {module} by the name of its own package",
            "Use a relative import, such as: from .module import name",
        )
    return Problem(
        f"needs the Python package {top}, which Majakka does not have",
        "Imported plugins cannot bring packages: use the standard library or what comes with "
        "Majakka, or install the plugin with pip in an image of your own.",
    )


def _relative_problem(node: ast.ImportFrom, path: str, files: Iterable[str]) -> Problem | None:
    folder = list(PurePosixPath(path).parent.parts)
    up = node.level - 1
    if up > len(folder):
        return Problem("imports from outside of its package")
    if not node.module:
        return None  # a name in a package: only running it says whether it is there
    target = "/".join([*folder[: len(folder) - up], *node.module.split(".")])
    if f"{target}.py" in files or any(f.startswith(f"{target}/") for f in files):
        return None
    return Problem(f"imports {'.' * node.level}{node.module}, which is not in the package")


def _code_problems(
    trees: Mapping[str, ast.Module], files: Iterable[str], own: str
) -> list[Problem]:
    found: dict[Problem, None] = {}
    files = set(files)
    for path, tree in sorted(trees.items()):
        imports = _Imports()
        imports.visit(tree)
        for node, optional in imports.found:
            problems: list[Problem | None]
            if isinstance(node, ast.Import):
                problems = [_import_problem(a.name, "", optional, own) for a in node.names]
            elif node.level:
                problems = [_relative_problem(node, path, files)]
            else:
                module = node.module or ""
                problems = [_import_problem(module, a.name, optional, own) for a in node.names]
            for p in problems:
                if p:
                    text = f"{path}, line {node.lineno}: it {p.text}."
                    found.setdefault(Problem(text, p.fix))
    return list(found)


def _defines(tree: ast.Module, name: str) -> tuple[bool, str]:
    """Whether a module has a global ``name``, and which name it is set to, if that is all."""
    found, value = False, ""
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                found = True
                value = node.value.id if isinstance(node.value, ast.Name) else ""
        elif isinstance(node, ast.ImportFrom | ast.Import):
            if any((a.asname or a.name) == name for a in node.names):
                found, value = True, ""
        elif isinstance(node, ast.ClassDef) and node.name == name:
            found, value = True, name
    return found, value


_PROTOCOLS = {p.__name__: members(p) for p in (*CAPABILITY_PROTOCOLS.values(), HealthChecker)}


def _methods(trees: Mapping[str, ast.Module], name: str) -> set[str] | None:
    """The methods of a class of the package, with those that it inherits. None if that cannot be
    told from the code: then only loading it says whether it has what it needs."""
    classes: dict[str, list[ast.ClassDef]] = {}
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                classes.setdefault(node.name, []).append(node)
    found: set[str] = set()
    seen: set[str] = set()
    todo = [name]
    while todo:
        current = todo.pop()
        if current in seen or current in ("Plugin", "object", "ABC"):
            continue
        seen.add(current)
        if current in classes:
            if len(classes[current]) > 1:
                return None
            node = classes[current][0]
            if node.decorator_list or node.keywords:
                return None
            for part in node.body:
                if isinstance(part, ast.FunctionDef | ast.AsyncFunctionDef):
                    found.add(part.name)
                elif isinstance(part, ast.Assign):
                    found |= {t.id for t in part.targets if isinstance(t, ast.Name)}
                elif isinstance(part, ast.AnnAssign | ast.Expr):
                    if isinstance(part, ast.AnnAssign) and isinstance(part.target, ast.Name):
                        found.add(part.target.id)
                elif not isinstance(part, ast.Pass | ast.ClassDef):
                    return None  # such as methods in an "if"
            todo += [_last_name(b) for b in node.bases]
        elif current in _PROTOCOLS:
            found |= _PROTOCOLS[current]
        else:
            return None
    return found


def _missing_methods(m: PluginManifest, methods: set[str]) -> list[str]:
    """What would only fail when someone uses it."""
    needed: list[tuple[bool, str, set[str]]] = [
        (bool(m.drawers), "drawers", {"drawer_view"}),
        (any(d.actions for d in m.drawers), "drawer actions", {"drawer_action"}),
        (bool(m.widgets), "widgets", {"widget_value", "widget_view"}),
        (any(w.host_link for w in m.widgets), "widgets with host_link", {"host_link"}),
        (bool(m.lists), "lists", {"list_values"}),
    ]
    return [
        f"declares {what} but does not implement {' or '.join(f'{n}()' for n in sorted(names))}"
        for used, what, names in needed
        if used and not names & methods and all(hasattr(Plugin, n) for n in names)
    ]


# ------------------------------------------------------------------ all of it
def check_package(files: Mapping[str, bytes], own: str = "") -> PluginPackage:
    """``own``: the name of its folder. Raises PackageError with every problem that was found."""
    if sum(map(len, files.values())) > MAX_PACKAGE:
        raise PackageError(
            Problem(f"The plugin is larger than {MAX_PACKAGE // 1_000_000} MB.", SMALLER)
        )
    problems: list[Problem] = []
    manifest: PluginManifest | None = None
    try:
        if MANIFEST not in files:
            raise PackageError(
                Problem(f"There is no {MANIFEST}.", f"Its author makes it with: {COMMAND}")
            )
        manifest = read_manifest(files[MANIFEST])
    except PackageError as exc:
        problems += exc.problems

    trees: dict[str, ast.Module] = {}
    folders = {str(p) for f in files for p in PurePosixPath(f).parents}
    for path, data in sorted(files.items()):
        if path in folders:
            problems.append(Problem(f"{path} is both a file and a folder."))
        if PurePosixPath(path).suffix.lower() in COMPILED:
            problems.append(
                Problem(
                    f"{path} is compiled code, which cannot be checked.",
                    "Leave it out, and pack the source instead.",
                )
            )
        elif path.endswith(".py"):
            try:
                trees[path] = ast.parse(data, path)
            except (SyntaxError, ValueError) as exc:
                line = f", line {exc.lineno}" if isinstance(exc, SyntaxError) and exc.lineno else ""
                said = exc.msg if isinstance(exc, SyntaxError) else str(exc)
                version = f"{sys.version_info.major}.{sys.version_info.minor}"
                problems.append(
                    Problem(f"{path}{line}: this is not valid Python {version}: {said}.")
                )
            except (RecursionError, MemoryError):
                problems.append(Problem(f"{path} is nested too deeply to read."))
    try:
        problems += _code_problems(trees, files, own)
    except RecursionError:
        problems.append(Problem("The code is nested too deeply to check."))

    if (init := trees.get(INIT)) is not None:
        defined, name = _defines(init, "PLUGIN")
        if not defined:
            problems.append(
                Problem(f"{INIT} does not define PLUGIN.", "End it with: PLUGIN = <class name>")
            )
        methods = _methods(trees, name) if name else None
        if manifest and methods is not None:
            wrong = contract_problems(manifest, methods) + _missing_methods(manifest, methods)
            problems += [
                Problem(f"The plugin {text}." if _verb(text) else _sentence(text)) for text in wrong
            ]
    if problems or manifest is None:
        raise PackageError(*problems)
    return PluginPackage(manifest, dict(files))


def _verb(text: str) -> bool:
    return text.split(" ")[0] in ("declares", "implements", "offers", "works")


def _sentence(text: str) -> str:
    return f"{text[0].upper()}{text[1:]}."


def read_folder(folder: Path) -> dict[str, bytes]:
    """The files of a package that its author is working on, as they would be in an archive."""
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }
