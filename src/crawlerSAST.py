#!/usr/bin/env python3
"""
Recolector de métricas de repositorios de GitHub a través de la API de GitHub.

Uso:
    python crawler.py https://github.com/owner/repo
    python crawler.py https://github.com/owner/repo --token TU_TOKEN --output salida.csv
    python crawler.py --input repos.txt --output salida.json

Variables recolectadas:
    1.  language
    2.  large_file_count
    3.  todo_count
    4.  deprecated_count
    5.  pct_comentarios
    6.  tamano_mb
    7.  todo_10k_loc
    8.  colab_10k_loc
    9.  large_files_10k_loc
    10. deprecated_10k_loc
    11. long_lines_10k_loc
    12. commits_dia
    13. blank_lines_10k_loc
    14. avg_loc_file
    15. num_dependencias
    16. estrellas
    17. ratio_forks_estrellas
    18. ratio_colab_estrellas
    19. branches
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ImportError:
    tomllib = None  # type: ignore[assignment]

GITHUB_API_BASE = "https://api.github.com"

# Extensiones de código fuente y su configuración de comentarios:
# (prefijos de comentario de línea, tuplas de (inicio_bloque, fin_bloque))
COMMENT_STYLES: dict[str, tuple[tuple[str, ...], tuple[tuple[str, str], ...]]] = {
    # Estilo Python / Shell / Ruby / YAML / R / Perl
    ".py": (("#",), (('"""', '"""'), ("'''", "'''"))),
    ".pyw": (("#",), (('"""', '"""'), ("'''", "'''"))),
    ".rb": (("#",), (("=begin", "=end"),)),
    ".sh": (("#",), ()),
    ".bash": (("#",), ()),
    ".zsh": (("#",), ()),
    ".ps1": (("#",), (("<#", "#>"),)),
    ".r": (("#",), ()),
    ".R": (("#",), ()),
    ".pl": (("#",), ()),
    ".pm": (("#",), ()),
    ".coffee": (("#",), (("###", "###"),)),
    ".ex": (("#",), ()),
    ".exs": (("#",), ()),
    ".jl": (("#",), (("#=", "=#"),)),
    # Estilo C / Java / JS / TS / Go / Rust / C# / Swift / Kotlin / PHP / Dart / Scala
    ".c": (("//",), (("/*", "*/"),)),
    ".h": (("//",), (("/*", "*/"),)),
    ".cpp": (("//",), (("/*", "*/"),)),
    ".cc": (("//",), (("/*", "*/"),)),
    ".cxx": (("//",), (("/*", "*/"),)),
    ".hpp": (("//",), (("/*", "*/"),)),
    ".cs": (("//",), (("/*", "*/"),)),
    ".java": (("//",), (("/*", "*/"),)),
    ".js": (("//",), (("/*", "*/"),)),
    ".jsx": (("//",), (("/*", "*/"),)),
    ".mjs": (("//",), (("/*", "*/"),)),
    ".cjs": (("//",), (("/*", "*/"),)),
    ".ts": (("//",), (("/*", "*/"),)),
    ".tsx": (("//",), (("/*", "*/"),)),
    ".go": (("//",), (("/*", "*/"),)),
    ".rs": (("//",), (("/*", "*/"),)),
    ".swift": (("//",), (("/*", "*/"),)),
    ".kt": (("//",), (("/*", "*/"),)),
    ".kts": (("//",), (("/*", "*/"),)),
    ".scala": (("//",), (("/*", "*/"),)),
    ".dart": (("//",), (("/*", "*/"),)),
    ".php": (("//", "#"), (("/*", "*/"),)),
    ".groovy": (("//",), (("/*", "*/"),)),
    ".gradle": (("//",), (("/*", "*/"),)),
    ".m": (("//",), (("/*", "*/"),)),
    ".mm": (("//",), (("/*", "*/"),)),
    ".zig": (("//",), ()),
    ".sol": (("//",), (("/*", "*/"),)),
    # CSS / SCSS / LESS
    ".css": ((), (("/*", "*/"),)),
    ".scss": (("//",), (("/*", "*/"),)),
    ".sass": (("//",), (("/*", "*/"),)),
    ".less": (("//",), (("/*", "*/"),)),
    # HTML / XML / Vue / Svelte
    ".html": ((), (("<!--", "-->"),)),
    ".htm": ((), (("<!--", "-->"),)),
    ".vue": (("//",), (("<!--", "-->"), ("/*", "*/"))),
    ".svelte": (("//",), (("<!--", "-->"), ("/*", "*/"))),
    # SQL / Lua / Haskell
    ".sql": (("--",), (("/*", "*/"),)),
    ".lua": (("--",), (("--[[", "]]"),)),
    ".hs": (("--",), (("{-", "-}"),)),
    # MATLAB / LaTeX / Erlang
    ".erl": (("%",), ()),
    ".tex": (("%",), ()),
    # Lisp / Clojure
    ".clj": ((";",), ()),
    ".cljs": ((";",), ()),
    ".lisp": ((";",), ()),
    ".el": ((";",), ()),
    # VB / Fortran
    ".vb": (("'",), ()),
    ".f90": (("!",), ()),
    ".f95": (("!",), ()),
}

IGNORED_DIRS = {
    ".git",
    ".github",
    ".idea",
    ".vscode",
    "node_modules",
    "vendor",
    "venv",
    ".venv",
    "env",
    "__pycache__",
    "dist",
    "build",
    "target",
    "out",
    "bin",
    "obj",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    "coverage",
    "third_party",
    "external",
}

IGNORED_SUFFIXES = (".min.js", ".min.css", ".bundle.js", ".map")


LARGE_FILE_LOC_THRESHOLD = 1000
LONG_LINE_THRESHOLD = 120
TODO_PATTERN = re.compile(r"\b(?:TODO|FIXME)\b", re.IGNORECASE)
DEPRECATED_PATTERN = re.compile(r"\bdeprecated\b", re.IGNORECASE)


@dataclass
class RepoMetrics:
    language: str
    large_file_count: int
    todo_count: int
    deprecated_count: int
    pct_comentarios: float
    tamano_mb: float
    todo_10k_loc: float
    colab_10k_loc: float
    large_files_10k_loc: float
    deprecated_10k_loc: float
    long_lines_10k_loc: float
    commits_dia: float
    blank_lines_10k_loc: float
    avg_loc_file: float
    num_dependencias: int
    estrellas: int
    ratio_forks_estrellas: float
    ratio_colab_estrellas: float
    branches: int


class GitHubClient:
    """Cliente ligero para la API REST de GitHub usando solo la biblioteca estándar."""

    def __init__(self, token: str | None = None, timeout: int = 30) -> None:
        self.token = token or os.environ.get("GITHUB_TOKEN")
        self.timeout = timeout

    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "User-Agent": "diegoRisk-github-metrics-crawler/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def request_json(
        self, path: str, params: dict[str, Any] | None = None
    ) -> tuple[Any, dict[str, str]]:
        url = f"{GITHUB_API_BASE}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        req = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return json.loads(raw), headers
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            if e.code == 403 and "rate limit" in body.lower():
                raise RuntimeError(
                    "Límite de peticiones de la API de GitHub alcanzado. "
                    "Configura la variable de entorno GITHUB_TOKEN o pasa --token."
                ) from e
            raise

    def request_bytes(self, path: str) -> bytes:
        url = f"{GITHUB_API_BASE}{path}"
        req = urllib.request.Request(url, headers=self._headers())
        with urllib.request.urlopen(req, timeout=max(self.timeout, 120)) as resp:
            return resp.read()

    def get_paginated_count(
        self, path: str, params: dict[str, Any] | None = None
    ) -> int:
        """Obtiene el conteo total de un endpoint paginado en 1 sola petición."""
        query = dict(params or {})
        query["per_page"] = 1
        try:
            data, headers = self.request_json(path, query)
        except urllib.error.HTTPError as e:
            if e.code in (404, 409, 204):  # repo vacío o recurso no disponible
                return 0
            raise

        link = headers.get("link", "")
        if link:
            match = re.search(r'[?&]page=(\d+)>;\s*rel="last"', link)
            if match:
                return int(match.group(1))
        return len(data) if isinstance(data, list) else 0


def parse_github_url(url: str) -> tuple[str, str]:
    """Extrae (owner, repo) a partir de una URL de GitHub o formato 'owner/repo'."""
    cleaned = url.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]

    if "://" not in cleaned and cleaned.count("/") == 1:
        owner, repo = cleaned.split("/", 1)
        return owner, repo

    parsed = urllib.parse.urlparse(cleaned)
    if parsed.netloc.lower() not in ("github.com", "www.github.com"):
        raise ValueError(f"URL de GitHub no válida: {url}")

    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"No se pudo extraer owner/repo de: {url}")

    return parts[0], parts[1]


def analyze_source_file(
    text: str, ext: str
) -> dict[str, int]:
    """
    Analiza un archivo fuente y devuelve conteos de:
    code_lines, comment_lines, blank_lines, long_lines, todo_count y deprecated_count.
    """
    line_prefixes, block_delimiters = COMMENT_STYLES.get(ext, ((), ()))
    code_lines = 0
    comment_lines = 0
    blank_lines = 0
    long_lines = 0
    todo_count = 0
    deprecated_count = 0
    active_block_end: str | None = None

    for raw_line in text.splitlines():
        if len(raw_line) > LONG_LINE_THRESHOLD:
            long_lines += 1

        line = raw_line.strip()
        if not line:
            blank_lines += 1
            continue

        if TODO_PATTERN.search(line):
            todo_count += 1
        if DEPRECATED_PATTERN.search(line):
            deprecated_count += 1

        if active_block_end is not None:
            comment_lines += 1
            if active_block_end in line:
                active_block_end = None
            continue

        # Comprobar inicio de comentario de bloque al principio de la línea
        matched_block = False
        for start_tok, end_tok in block_delimiters:
            if line.startswith(start_tok):
                comment_lines += 1
                rest = line[len(start_tok):]
                if end_tok not in rest:
                    active_block_end = end_tok
                matched_block = True
                break
        if matched_block:
            continue

        # Comprobar comentario de una sola línea
        if any(line.startswith(prefix) for prefix in line_prefixes):
            comment_lines += 1
            continue

        code_lines += 1

    return {
        "code_lines": code_lines,
        "comment_lines": comment_lines,
        "blank_lines": blank_lines,
        "long_lines": long_lines,
        "todo_count": todo_count,
        "deprecated_count": deprecated_count,
    }


def extract_imports_from_file(text: str, ext: str) -> set[str]:
    """
    Extrae las librerías/módulos importados o incluidos en un archivo fuente
    según su extensión (ej. #include en C/C++, import en Python/Java/JS/etc.).
    """
    libs: set[str] = set()
    ext_l = ext.lower()

    if ext_l in (".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".m", ".mm"):
        for match in re.finditer(
            r'^\s*#\s*(?:include|import)\s*[<"]([^>"]+)[>"]', text, re.MULTILINE
        ):
            libs.add(match.group(1).strip())

    elif ext_l in (".py", ".pyw"):
        for match in re.finditer(r"^\s*import\s+([^\n#;]+)", text, re.MULTILINE):
            for part in match.group(1).split(","):
                mod = part.strip().split()[0].split(".")[0]
                if mod:
                    libs.add(mod)
        for match in re.finditer(
            r"^\s*from\s+([A-Za-z_][A-Za-z0-9_]*)(?:\.[A-Za-z0-9_]+)*\s+import\b",
            text,
            re.MULTILINE,
        ):
            libs.add(match.group(1))

    elif ext_l in (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte"):
        patterns = (
            r"""import\s+.*?\s+from\s+['"]([^'"]+)['"]""",
            r"""^\s*import\s+['"]([^'"]+)['"]""",
            r"""\brequire\s*\(\s*['"]([^'"]+)['"]\s*\)""",
        )
        for pat in patterns:
            for match in re.finditer(pat, text, re.MULTILINE):
                target = match.group(1).strip()
                if target and not target.startswith((".", "/")):
                    libs.add(target)

    elif ext_l in (".java", ".kt", ".kts", ".scala", ".groovy", ".dart"):
        for match in re.finditer(
            r"""^\s*import\s+(?:static\s+)?['"]?([A-Za-z0-9_.:/-]+)['"]?""",
            text,
            re.MULTILINE,
        ):
            libs.add(match.group(1).strip())

    elif ext_l == ".cs":
        for match in re.finditer(
            r"^\s*using\s+(?:static\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*;",
            text,
            re.MULTILINE,
        ):
            libs.add(match.group(1))

    elif ext_l == ".go":
        in_block = False
        for line in text.splitlines():
            stripped = line.strip()
            if re.match(r"^import\s*\(", stripped):
                in_block = True
                continue
            if in_block:
                if stripped.startswith(")"):
                    in_block = False
                    continue
                m = re.search(r'"([^"]+)"', stripped)
                if m:
                    libs.add(m.group(1))
            else:
                m = re.match(r'^import\s+(?:[A-Za-z0-9_.]+\s+)?"([^"]+)"', stripped)
                if m:
                    libs.add(m.group(1))

    elif ext_l == ".rs":
        for match in re.finditer(
            r"^\s*(?:pub\s+)?use\s+([A-Za-z_][A-Za-z0-9_]*)(?:::|;)",
            text,
            re.MULTILINE,
        ):
            crate = match.group(1)
            if crate not in ("self", "super", "crate"):
                libs.add(crate)
        for match in re.finditer(
            r"^\s*extern\s+crate\s+([A-Za-z_][A-Za-z0-9_]*)", text, re.MULTILINE
        ):
            libs.add(match.group(1))

    elif ext_l == ".php":
        for match in re.finditer(
            r"^\s*use\s+([A-Za-z_\\][A-Za-z0-9_\\]*)", text, re.MULTILINE
        ):
            libs.add(match.group(1).lstrip("\\"))
        for match in re.finditer(
            r"""\b(?:require|include)(?:_once)?\s*\(?\s*['"]([^'"]+)['"]""", text
        ):
            libs.add(match.group(1))

    elif ext_l == ".rb":
        for match in re.finditer(
            r"""^\s*require\s+['"]([^'"]+)['"]""", text, re.MULTILINE
        ):
            libs.add(match.group(1))

    elif ext_l == ".swift":
        for match in re.finditer(
            r"^\s*import\s+(?:(?:typealias|struct|class|enum|protocol|let|var|func)\s+)?([A-Za-z_][A-Za-z0-9_]*)",
            text,
            re.MULTILINE,
        ):
            libs.add(match.group(1))

    elif ext_l == ".r":
        for match in re.finditer(
            r"""\b(?:library|require)\s*\(\s*['"]?([A-Za-z0-9_.]+)['"]?\s*\)""", text
        ):
            libs.add(match.group(1))

    elif ext_l == ".lua":
        for match in re.finditer(
            r"""\brequire\s*\(?\s*['"]([^'"]+)['"]\s*\)?""", text
        ):
            libs.add(match.group(1))

    elif ext_l in (".pl", ".pm"):
        for match in re.finditer(
            r"^\s*(?:use|require)\s+([A-Za-z_][A-Za-z0-9_:]*)", text, re.MULTILINE
        ):
            libs.add(match.group(1))

    elif ext_l == ".hs":
        for match in re.finditer(
            r"^\s*import\s+(?:qualified\s+)?([A-Za-z_][A-Za-z0-9_.]*)",
            text,
            re.MULTILINE,
        ):
            libs.add(match.group(1))

    elif ext_l in (".ex", ".exs"):
        for match in re.finditer(
            r"^\s*(?:import|use|alias|require)\s+([A-Za-z_][A-Za-z0-9_.]*)",
            text,
            re.MULTILINE,
        ):
            libs.add(match.group(1))

    elif ext_l == ".jl":
        for match in re.finditer(
            r"^\s*(?:using|import)\s+([^\n#]+)", text, re.MULTILINE
        ):
            for part in match.group(1).split(","):
                pkg = part.strip().split(":")[0].split(".")[0].strip()
                if pkg:
                    libs.add(pkg)

    elif ext_l in (".sh", ".bash", ".zsh"):
        for match in re.finditer(
            r"^\s*(?:source|\.)\s+([^\s;#]+)", text, re.MULTILINE
        ):
            libs.add(match.group(1).strip("'\""))

    return libs


def count_dependencies_from_zip(zf: zipfile.ZipFile) -> int:
    """
    Método de respaldo para estimar dependencias leyendo manifiestos comunes
    dentro del zip del repositorio cuando la API SBOM no está habilitada.
    """
    deps: set[str] = set()

    for info in zf.infolist():
        if info.is_dir():
            continue
        parts = Path(info.filename).parts
        # Ignorar directorios excluidos (saltando el directorio raíz del zip)
        rel_parts = parts[1:] if len(parts) > 1 else parts
        if any(p in IGNORED_DIRS for p in rel_parts[:-1]):
            continue

        name = rel_parts[-1].lower() if rel_parts else ""
        try:
            content = zf.read(info).decode("utf-8", errors="ignore")
        except Exception:
            continue

        if name == "package.json":
            try:
                pkg = json.loads(content)
                for key in ("dependencies", "devDependencies", "peerDependencies"):
                    if isinstance(pkg.get(key), dict):
                        deps.update(f"npm:{k}" for k in pkg[key].keys())
            except json.JSONDecodeError:
                pass

        elif re.fullmatch(r"requirements.*\.txt", name):
            for line in content.splitlines():
                line = line.strip()
                if not line or line.startswith(("#", "-r", "-c", "-e", "--")):
                    continue
                pkg_name = re.split(r"[=<>!~;\[\s]", line, maxsplit=1)[0].strip()
                if pkg_name:
                    deps.add(f"pypi:{pkg_name.lower()}")

        elif name == "pyproject.toml" and tomllib is not None:
            try:
                data = tomllib.loads(content)
                proj_deps = data.get("project", {}).get("dependencies", [])
                for d in proj_deps:
                    pkg_name = re.split(r"[=<>!~;\[\s]", str(d), maxsplit=1)[0].strip()
                    if pkg_name:
                        deps.add(f"pypi:{pkg_name.lower()}")
                opt_deps = data.get("project", {}).get("optional-dependencies", {})
                for group in opt_deps.values():
                    for d in group:
                        pkg_name = re.split(r"[=<>!~;\[\s]", str(d), maxsplit=1)[0].strip()
                        if pkg_name:
                            deps.add(f"pypi:{pkg_name.lower()}")
                poetry_deps = data.get("tool", {}).get("poetry", {}).get("dependencies", {})
                for k in poetry_deps:
                    if k.lower() != "python":
                        deps.add(f"pypi:{k.lower()}")
            except Exception:
                pass

        elif name == "cargo.toml" and tomllib is not None:
            try:
                data = tomllib.loads(content)
                for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                    for k in data.get(key, {}):
                        deps.add(f"cargo:{k}")
            except Exception:
                pass

        elif name == "go.mod":
            in_require = False
            for line in content.splitlines():
                stripped = line.strip()
                if stripped.startswith("require ("):
                    in_require = True
                    continue
                if in_require:
                    if stripped == ")":
                        in_require = False
                    elif stripped and not stripped.startswith("//"):
                        deps.add(f"go:{stripped.split()[0]}")
                elif stripped.startswith("require "):
                    tokens = stripped.split()
                    if len(tokens) >= 2:
                        deps.add(f"go:{tokens[1]}")

        elif name == "pom.xml":
            for match in re.finditer(
                r"<dependency>.*?<artifactId>\s*([^<\s]+)\s*</artifactId>.*?</dependency>",
                content,
                re.DOTALL,
            ):
                deps.add(f"maven:{match.group(1)}")

        elif name in ("build.gradle", "build.gradle.kts"):
            for match in re.finditer(
                r"""(?:implementation|api|compile|testImplementation|runtimeOnly)\s*\(?\s*['"]([^'"]+)['"]""",
                content,
            ):
                deps.add(f"gradle:{match.group(1)}")

        elif name == "composer.json":
            try:
                comp = json.loads(content)
                for key in ("require", "require-dev"):
                    if isinstance(comp.get(key), dict):
                        for k in comp[key]:
                            if k != "php" and not k.startswith("ext-"):
                                deps.add(f"composer:{k}")
            except json.JSONDecodeError:
                pass

        elif name == "gemfile":
            for match in re.finditer(r"""^\s*gem\s+['"]([^'"]+)['"]""", content, re.MULTILINE):
                deps.add(f"gem:{match.group(1)}")

        elif name.endswith(".csproj"):
            for match in re.finditer(r'PackageReference\s+Include="([^"]+)"', content):
                deps.add(f"nuget:{match.group(1)}")

    return len(deps)


def analyze_zipball(zip_bytes: bytes) -> dict[str, Any]:
    """Analiza el código fuente del repositorio descargado como zipball."""
    total_code_lines = 0
    total_comment_lines = 0
    total_blank_lines = 0
    total_long_lines = 0
    total_todo_count = 0
    total_deprecated_count = 0
    source_files_count = 0
    large_file_count = 0
    imported_libs: set[str] = set()

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir() or info.file_size == 0 or info.file_size > 5 * 1024 * 1024:
                continue

            parts = Path(info.filename).parts
            rel_parts = parts[1:] if len(parts) > 1 else parts
            if not rel_parts:
                continue
            if any(p in IGNORED_DIRS for p in rel_parts[:-1]):
                continue

            filename = rel_parts[-1]
            lower_name = filename.lower()
            if lower_name.endswith(IGNORED_SUFFIXES):
                continue

            ext = Path(filename).suffix
            if ext not in COMMENT_STYLES:
                ext_lower = ext.lower()
                if ext_lower not in COMMENT_STYLES:
                    continue
                ext = ext_lower

            try:
                raw = zf.read(info)
                if b"\x00" in raw[:4096]:  # archivo binario
                    continue
                text = raw.decode("utf-8", errors="ignore")
            except Exception:
                continue

            imported_libs.update(extract_imports_from_file(text, ext))

            stats = analyze_source_file(text, ext)
            code_lines = stats["code_lines"]
            comment_lines = stats["comment_lines"]
            if code_lines == 0 and comment_lines == 0:
                continue

            source_files_count += 1
            total_code_lines += code_lines
            total_comment_lines += comment_lines
            total_blank_lines += stats["blank_lines"]
            total_long_lines += stats["long_lines"]
            total_todo_count += stats["todo_count"]
            total_deprecated_count += stats["deprecated_count"]
            if code_lines > LARGE_FILE_LOC_THRESHOLD:
                large_file_count += 1

        fallback_deps = count_dependencies_from_zip(zf)

    return {
        "total_loc": total_code_lines,
        "total_comment_lines": total_comment_lines,
        "total_blank_lines": total_blank_lines,
        "total_long_lines": total_long_lines,
        "todo_count": total_todo_count,
        "deprecated_count": total_deprecated_count,
        "source_files_count": source_files_count,
        "large_file_count": large_file_count,
        "imported_libs_count": len(imported_libs),
        "fallback_deps": fallback_deps,
    }


def get_sbom_dependencies(client: GitHubClient, owner: str, repo: str) -> int | None:
    """Intenta obtener el número de dependencias desde la API SBOM de GitHub."""
    try:
        data, _ = client.request_json(f"/repos/{owner}/{repo}/dependency-graph/sbom")
        packages = data.get("sbom", {}).get("packages", [])
        # El primer paquete suele ser el propio repositorio
        root_name = f"com.github.{owner}/{repo}".lower()
        filtered = [
            p for p in packages
            if str(p.get("name", "")).lower() != root_name
        ]
        return len(filtered)
    except urllib.error.HTTPError as e:
        if e.code in (403, 404, 422):
            return None
        raise


def collect_repo_metrics(url: str, client: GitHubClient) -> RepoMetrics:
    """Recolecta las 19 métricas exactas para un repositorio de GitHub."""
    owner, repo = parse_github_url(url)

    # 1. Metadatos principales del repositorio
    repo_data, _ = client.request_json(f"/repos/{owner}/{repo}")

    language: str | None = repo_data.get("language")
    if not language:
        langs_data, _ = client.request_json(f"/repos/{owner}/{repo}/languages")
        if langs_data:
            language = max(langs_data, key=langs_data.get)
    language = language or "Unknown"

    size_kb = int(repo_data.get("size", 0))
    tamano_mb = round(size_kb / 1024.0, 4)

    estrellas = int(repo_data.get("stargazers_count", 0))
    forks = int(repo_data.get("forks_count", 0))
    default_branch = repo_data.get("default_branch", "main")

    created_at_str = repo_data.get("created_at")
    created_at = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
    dias_vida = max(1.0, (datetime.now(timezone.utc) - created_at).total_seconds() / 86400.0)

    # 2. Conteos paginados (1 petición cada uno)
    total_commits = client.get_paginated_count(
        f"/repos/{owner}/{repo}/commits", {"sha": default_branch}
    )
    num_colaboradores = client.get_paginated_count(
        f"/repos/{owner}/{repo}/contributors", {"anon": "true"}
    )
    branches = client.get_paginated_count(f"/repos/{owner}/{repo}/branches")

    # 3. Análisis de código fuente mediante zipball (1 sola petición)
    try:
        zip_bytes = client.request_bytes(f"/repos/{owner}/{repo}/zipball/{default_branch}")
        code_stats = analyze_zipball(zip_bytes)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            code_stats = {
                "total_loc": 0,
                "total_comment_lines": 0,
                "total_blank_lines": 0,
                "total_long_lines": 0,
                "todo_count": 0,
                "deprecated_count": 0,
                "source_files_count": 0,
                "large_file_count": 0,
                "imported_libs_count": 0,
                "fallback_deps": 0,
            }
        else:
            raise

    total_loc = code_stats["total_loc"]
    total_comments = code_stats["total_comment_lines"]
    total_blank_lines = code_stats["total_blank_lines"]
    total_long_lines = code_stats["total_long_lines"]
    todo_count = code_stats["todo_count"]
    deprecated_count = code_stats["deprecated_count"]
    source_files_count = code_stats["source_files_count"]
    large_file_count = code_stats["large_file_count"]

    # 4. Dependencias / librerías: escaneo directo de imports/#include en el código
    # (con respaldo en SBOM y manifiestos si no se detectan imports en código fuente)
    imported_libs_count = code_stats["imported_libs_count"]
    if imported_libs_count > 0:
        num_dependencias = imported_libs_count
    else:
        sbom_deps = get_sbom_dependencies(client, owner, repo)
        num_dependencias = sbom_deps if sbom_deps is not None else code_stats["fallback_deps"]

    # 5. Cálculo de ratios y porcentajes (0.0 en lugar de None cuando el denominador es 0)
    if total_loc > 0:
        bloques_10k_loc = max(1, round(total_loc / 10_000))
        todo_10k_loc = round(todo_count / bloques_10k_loc, 4)
        colab_10k_loc = round(num_colaboradores / bloques_10k_loc, 4)
        large_files_10k_loc = round(large_file_count / bloques_10k_loc, 4)
        deprecated_10k_loc = round(deprecated_count / bloques_10k_loc, 4)
        long_lines_10k_loc = round(total_long_lines / bloques_10k_loc, 4)
        blank_lines_10k_loc = round(total_blank_lines / bloques_10k_loc, 4)
    else:
        todo_10k_loc = 0.0
        colab_10k_loc = 0.0
        large_files_10k_loc = 0.0
        deprecated_10k_loc = 0.0
        long_lines_10k_loc = 0.0
        blank_lines_10k_loc = 0.0

    commits_dia = round(total_commits / dias_vida, 4)

    total_non_blank = total_loc + total_comments
    pct_comentarios = (
        round((total_comments / total_non_blank) * 100.0, 2)
        if total_non_blank > 0
        else 0.0
    )
    avg_loc_file = (
        round(total_loc / source_files_count, 2) if source_files_count > 0 else 0.0
    )
    ratio_forks_estrellas = round(forks / estrellas, 4) if estrellas > 0 else 0.0
    ratio_colab_estrellas = (
        round(num_colaboradores / estrellas, 4) if estrellas > 0 else 0.0
    )

    return RepoMetrics(
        language=language,
        large_file_count=large_file_count,
        todo_count=todo_count,
        deprecated_count=deprecated_count,
        pct_comentarios=pct_comentarios,
        tamano_mb=tamano_mb,
        todo_10k_loc=todo_10k_loc,
        colab_10k_loc=colab_10k_loc,
        large_files_10k_loc=large_files_10k_loc,
        deprecated_10k_loc=deprecated_10k_loc,
        long_lines_10k_loc=long_lines_10k_loc,
        commits_dia=commits_dia,
        blank_lines_10k_loc=blank_lines_10k_loc,
        avg_loc_file=avg_loc_file,
        num_dependencias=num_dependencias,
        estrellas=estrellas,
        ratio_forks_estrellas=ratio_forks_estrellas,
        ratio_colab_estrellas=ratio_colab_estrellas,
        branches=branches,
    )


def save_results(results: list[RepoMetrics], output_path: str) -> None:
    """Guarda los resultados en formato JSON o CSV según la extensión."""
    path = Path(output_path)
    rows = [asdict(r) for r in results]

    if path.suffix.lower() == ".csv":
        if not rows:
            return
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    else:
        with path.open("w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, ensure_ascii=False)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Recolecta métricas de repositorios de GitHub a través de su API."
    )
    parser.add_argument(
        "urls",
        nargs="*",
        help="URL(s) de GitHub (ej: https://github.com/psf/requests)",
    )
    parser.add_argument(
        "-i",
        "--input",
        help="Archivo de texto con una URL de GitHub por línea.",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Archivo de salida (.json o .csv).",
    )
    parser.add_argument(
        "-t",
        "--token",
        help="Token personal de GitHub (también se lee de GITHUB_TOKEN).",
    )
    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()

    urls: list[str] = list(args.urls)
    if args.input:
        input_path = Path(args.input)
        urls.extend(
            line.strip()
            for line in input_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        )

    if not urls:
        entered = input("Introduce el enlace del repositorio de GitHub: ").strip()
        if not entered:
            print("No se proporcionó ningún enlace.", file=sys.stderr)
            return 1
        urls.append(entered)

    client = GitHubClient(token=args.token)
    results: list[RepoMetrics] = []

    for url in urls:
        try:
            metrics = collect_repo_metrics(url, client)
            results.append(metrics)
            print(json.dumps(asdict(metrics), indent=2, ensure_ascii=False))
        except Exception as exc:
            print(f"[ERROR] {url}: {exc}", file=sys.stderr)

    if args.output and results:
        save_results(results, args.output)
        print(f"\nResultados guardados en: {args.output}")

    return 0 if results else 1


if __name__ == "__main__":
    raise SystemExit(main())
