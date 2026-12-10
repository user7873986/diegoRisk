import io
import json
import os
import re
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

GITHUB_API_BASE = "https://api.github.com"

COMMENT_STYLES = {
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
    ".css": ((), (("/*", "*/"),)),
    ".scss": (("//",), (("/*", "*/"),)),
    ".sass": (("//",), (("/*", "*/"),)),
    ".less": (("//",), (("/*", "*/"),)),
    ".html": ((), (("<!--", "-->"),)),
    ".htm": ((), (("<!--", "-->"),)),
    ".vue": (("//",), (("<!--", "-->"), ("/*", "*/"))),
    ".svelte": (("//",), (("<!--", "-->"), ("/*", "*/"))),
    ".sql": (("--",), (("/*", "*/"),)),
    ".lua": (("--",), (("--[[", "]]"),)),
    ".hs": (("--",), (("{-", "-}"),)),
    ".erl": (("%",), ()),
    ".tex": (("%",), ()),
    ".clj": ((";",), ()),
    ".cljs": ((";",), ()),
    ".lisp": ((";",), ()),
    ".el": ((";",), ()),
    ".vb": (("'",), ()),
    ".f90": (("!",), ()),
    ".f95": (("!",), ()),
}

IGNORED_DIRS = {
    ".git", ".github", ".idea", ".vscode", "node_modules", "vendor",
    "venv", ".venv", "env", "__pycache__", "dist", "build", "target",
    "out", "bin", "obj", ".tox", ".mypy_cache", ".pytest_cache",
    "coverage", "third_party", "external",
}

IGNORED_SUFFIXES = (".min.js", ".min.css", ".bundle.js", ".map")
LARGE_FILE_LOC_THRESHOLD = 1000
LONG_LINE_THRESHOLD = 120
TODO_PATTERN = re.compile(r"\b(?:TODO|FIXME)\b", re.IGNORECASE)
DEPRECATED_PATTERN = re.compile(r"\bdeprecated\b", re.IGNORECASE)


class SASTCrawler:
    def __init__(self, token: str | None = None):
        self.token = token or os.environ.get("GITHUB_TOKEN")

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "diegoRisk-sast-crawler/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request_json(self, path: str, params: dict | None = None):
        url = f"{GITHUB_API_BASE}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers=self._headers())
        with urllib.request.urlopen(req, timeout=30) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return json.loads(resp.read().decode("utf-8")), headers

    def _request_bytes(self, path: str) -> bytes:
        req = urllib.request.Request(f"{GITHUB_API_BASE}{path}", headers=self._headers())
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.read()

    def _paginated_count(self, path: str, params: dict | None = None) -> int:
        query = dict(params or {})
        query["per_page"] = 1
        try:
            data, headers = self._request_json(path, query)
        except urllib.error.HTTPError:
            return 0

        link = headers.get("link", "")
        match = re.search(r'[?&]page=(\d+)>;\s*rel="last"', link)
        if match:
            return int(match.group(1))
        return len(data) if isinstance(data, list) else 0

    def _parse_url(self, url: str) -> tuple[str, str]:
        cleaned = url.strip().rstrip("/").removesuffix(".git")
        if "://" not in cleaned and cleaned.count("/") == 1:
            owner, repo = cleaned.split("/", 1)
            return owner, repo
        parts = [p for p in urllib.parse.urlparse(cleaned).path.split("/") if p]
        return parts[0], parts[1]

    def _analizar_archivo(self, text: str, ext: str) -> dict[str, int]:
        line_prefixes, block_delimiters = COMMENT_STYLES.get(ext, ((), ()))
        code_lines = comment_lines = blank_lines = long_lines = todo_count = deprecated_count = 0
        active_block_end = None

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

            matched_block = False
            for start_tok, end_tok in block_delimiters:
                if line.startswith(start_tok):
                    comment_lines += 1
                    if end_tok not in line[len(start_tok):]:
                        active_block_end = end_tok
                    matched_block = True
                    break
            if matched_block:
                continue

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

    def _extraer_imports(self, text: str, ext: str) -> set[str]:
        libs = set()
        ext_l = ext.lower()

        if ext_l in (".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".m", ".mm"):
            for m in re.finditer(r'^\s*#\s*(?:include|import)\s*[<"]([^>"]+)[>"]', text, re.MULTILINE):
                libs.add(m.group(1).strip())
        elif ext_l in (".py", ".pyw"):
            for m in re.finditer(r"^\s*import\s+([^\n#;]+)", text, re.MULTILINE):
                for part in m.group(1).split(","):
                    mod = part.strip().split()[0].split(".")[0]
                    if mod:
                        libs.add(mod)
            for m in re.finditer(r"^\s*from\s+([A-Za-z_][A-Za-z0-9_]*)(?:\.[A-Za-z0-9_]+)*\s+import\b", text, re.MULTILINE):
                libs.add(m.group(1))
        elif ext_l in (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte"):
            for pat in (
                r"""import\s+.*?\s+from\s+['"]([^'"]+)['"]""",
                r"""^\s*import\s+['"]([^'"]+)['"]""",
                r"""\brequire\s*\(\s*['"]([^'"]+)['"]\s*\)""",
            ):
                for m in re.finditer(pat, text, re.MULTILINE):
                    target = m.group(1).strip()
                    if target and not target.startswith((".", "/")):
                        libs.add(target)
        elif ext_l in (".java", ".kt", ".kts", ".scala", ".groovy", ".dart"):
            for m in re.finditer(r"""^\s*import\s+(?:static\s+)?['"]?([A-Za-z0-9_.:/-]+)['"]?""", text, re.MULTILINE):
                libs.add(m.group(1).strip())
        elif ext_l == ".cs":
            for m in re.finditer(r"^\s*using\s+(?:static\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*;", text, re.MULTILINE):
                libs.add(m.group(1))
        elif ext_l == ".go":
            in_block = False
            for line in text.splitlines():
                stripped = line.strip()
                if re.match(r"^import\s*\(", stripped):
                    in_block = True
                elif in_block:
                    if stripped.startswith(")"):
                        in_block = False
                    elif m := re.search(r'"([^"]+)"', stripped):
                        libs.add(m.group(1))
                elif m := re.match(r'^import\s+(?:[A-Za-z0-9_.]+\s+)?"([^"]+)"', stripped):
                    libs.add(m.group(1))
        elif ext_l == ".rs":
            for m in re.finditer(r"^\s*(?:pub\s+)?use\s+([A-Za-z_][A-Za-z0-9_]*)(?:::|;)", text, re.MULTILINE):
                if m.group(1) not in ("self", "super", "crate"):
                    libs.add(m.group(1))
            for m in re.finditer(r"^\s*extern\s+crate\s+([A-Za-z_][A-Za-z0-9_]*)", text, re.MULTILINE):
                libs.add(m.group(1))
        elif ext_l == ".php":
            for m in re.finditer(r"^\s*use\s+([A-Za-z_\\][A-Za-z0-9_\\]*)", text, re.MULTILINE):
                libs.add(m.group(1).lstrip("\\"))
            for m in re.finditer(r"""\b(?:require|include)(?:_once)?\s*\(?\s*['"]([^'"]+)['"]""", text):
                libs.add(m.group(1))
        elif ext_l == ".rb":
            for m in re.finditer(r"""^\s*require\s+['"]([^'"]+)['"]""", text, re.MULTILINE):
                libs.add(m.group(1))
        elif ext_l == ".swift":
            for m in re.finditer(r"^\s*import\s+(?:(?:typealias|struct|class|enum|protocol|let|var|func)\s+)?([A-Za-z_][A-Za-z0-9_]*)", text, re.MULTILINE):
                libs.add(m.group(1))
        elif ext_l == ".r":
            for m in re.finditer(r"""\b(?:library|require)\s*\(\s*['"]?([A-Za-z0-9_.]+)['"]?\s*\)""", text):
                libs.add(m.group(1))
        elif ext_l == ".lua":
            for m in re.finditer(r"""\brequire\s*\(?\s*['"]([^'"]+)['"]\s*\)?""", text):
                libs.add(m.group(1))
        elif ext_l in (".pl", ".pm"):
            for m in re.finditer(r"^\s*(?:use|require)\s+([A-Za-z_][A-Za-z0-9_:]*)", text, re.MULTILINE):
                libs.add(m.group(1))
        elif ext_l == ".hs":
            for m in re.finditer(r"^\s*import\s+(?:qualified\s+)?([A-Za-z_][A-Za-z0-9_.]*)", text, re.MULTILINE):
                libs.add(m.group(1))
        elif ext_l in (".ex", ".exs"):
            for m in re.finditer(r"^\s*(?:import|use|alias|require)\s+([A-Za-z_][A-Za-z0-9_.]*)", text, re.MULTILINE):
                libs.add(m.group(1))
        elif ext_l == ".jl":
            for m in re.finditer(r"^\s*(?:using|import)\s+([^\n#]+)", text, re.MULTILINE):
                for part in m.group(1).split(","):
                    pkg = part.strip().split(":")[0].split(".")[0].strip()
                    if pkg:
                        libs.add(pkg)
        elif ext_l in (".sh", ".bash", ".zsh"):
            for m in re.finditer(r"^\s*(?:source|\.)\s+([^\s;#]+)", text, re.MULTILINE):
                libs.add(m.group(1).strip("'\""))

        return libs

    def _contar_deps_zip(self, zf: zipfile.ZipFile) -> int:
        deps = set()
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = Path(info.filename).parts
            rel_parts = parts[1:] if len(parts) > 1 else parts
            if not rel_parts or any(p in IGNORED_DIRS for p in rel_parts[:-1]):
                continue

            name = rel_parts[-1].lower()
            content = zf.read(info).decode("utf-8", errors="ignore")

            if name == "package.json":
                try:
                    pkg = json.loads(content)
                    for key in ("dependencies", "devDependencies", "peerDependencies"):
                        if isinstance(pkg.get(key), dict):
                            deps.update(f"npm:{k}" for k in pkg[key])
                except json.JSONDecodeError:
                    pass
            elif re.fullmatch(r"requirements.*\.txt", name):
                for line in content.splitlines():
                    line = line.strip()
                    if line and not line.startswith(("#", "-r", "-c", "-e", "--")):
                        pkg_name = re.split(r"[=<>!~;\[\s]", line, maxsplit=1)[0].strip()
                        if pkg_name:
                            deps.add(f"pypi:{pkg_name.lower()}")
            elif name == "pyproject.toml":
                try:
                    data = tomllib.loads(content)
                    for d in data.get("project", {}).get("dependencies", []):
                        deps.add(f"pypi:{re.split(r'[=<>!~;\[\s]', str(d), maxsplit=1)[0].strip().lower()}")
                    for group in data.get("project", {}).get("optional-dependencies", {}).values():
                        for d in group:
                            deps.add(f"pypi:{re.split(r'[=<>!~;\[\s]', str(d), maxsplit=1)[0].strip().lower()}")
                    for k in data.get("tool", {}).get("poetry", {}).get("dependencies", {}):
                        if k.lower() != "python":
                            deps.add(f"pypi:{k.lower()}")
                except Exception:
                    pass
            elif name == "cargo.toml":
                try:
                    data = tomllib.loads(content)
                    for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                        deps.update(f"cargo:{k}" for k in data.get(key, {}))
                except Exception:
                    pass
            elif name == "go.mod":
                in_require = False
                for line in content.splitlines():
                    s = line.strip()
                    if s.startswith("require ("):
                        in_require = True
                    elif in_require:
                        if s == ")":
                            in_require = False
                        elif s and not s.startswith("//"):
                            deps.add(f"go:{s.split()[0]}")
                    elif s.startswith("require ") and len(s.split()) >= 2:
                        deps.add(f"go:{s.split()[1]}")
            elif name == "pom.xml":
                for m in re.finditer(r"<dependency>.*?<artifactId>\s*([^<\s]+)\s*</artifactId>.*?</dependency>", content, re.DOTALL):
                    deps.add(f"maven:{m.group(1)}")
            elif name in ("build.gradle", "build.gradle.kts"):
                for m in re.finditer(r"""(?:implementation|api|compile|testImplementation|runtimeOnly)\s*\(?\s*['"]([^'"]+)['"]""", content):
                    deps.add(f"gradle:{m.group(1)}")
            elif name == "composer.json":
                try:
                    comp = json.loads(content)
                    for key in ("require", "require-dev"):
                        if isinstance(comp.get(key), dict):
                            deps.update(f"composer:{k}" for k in comp[key] if k != "php" and not k.startswith("ext-"))
                except json.JSONDecodeError:
                    pass
            elif name == "gemfile":
                for m in re.finditer(r"""^\s*gem\s+['"]([^'"]+)['"]""", content, re.MULTILINE):
                    deps.add(f"gem:{m.group(1)}")
            elif name.endswith(".csproj"):
                for m in re.finditer(r'PackageReference\s+Include="([^"]+)"', content):
                    deps.add(f"nuget:{m.group(1)}")

        return len(deps)

    def _sbom_deps(self, owner: str, repo: str) -> int | None:
        try:
            data, _ = self._request_json(f"/repos/{owner}/{repo}/dependency-graph/sbom")
            packages = data.get("sbom", {}).get("packages", [])
            root_name = f"com.github.{owner}/{repo}".lower()
            return len([p for p in packages if str(p.get("name", "")).lower() != root_name])
        except urllib.error.HTTPError:
            return None

    def obtener_datos(self, url: str) -> dict:
        owner, repo = self._parse_url(url)
        repo_data, _ = self._request_json(f"/repos/{owner}/{repo}")

        language = repo_data.get("language")
        if not language:
            langs_data, _ = self._request_json(f"/repos/{owner}/{repo}/languages")
            language = max(langs_data, key=langs_data.get) if langs_data else "Unknown"

        tamano_mb = round(int(repo_data.get("size", 0)) / 1024.0, 4)
        estrellas = int(repo_data.get("stargazers_count", 0))
        forks = int(repo_data.get("forks_count", 0))
        default_branch = repo_data.get("default_branch", "main")

        created_at = datetime.fromisoformat(repo_data["created_at"].replace("Z", "+00:00"))
        dias_vida = max(1.0, (datetime.now(timezone.utc) - created_at).total_seconds() / 86400.0)

        total_commits = self._paginated_count(f"/repos/{owner}/{repo}/commits", {"sha": default_branch})
        num_colaboradores = self._paginated_count(f"/repos/{owner}/{repo}/contributors", {"anon": "true"})
        branches = self._paginated_count(f"/repos/{owner}/{repo}/branches")

        total_loc = total_comments = total_blank_lines = total_long_lines = 0
        todo_count = deprecated_count = source_files_count = large_file_count = 0
        imported_libs = set()

        zip_bytes = self._request_bytes(f"/repos/{owner}/{repo}/zipball/{default_branch}")
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir() or info.file_size == 0 or info.file_size > 5 * 1024 * 1024:
                    continue

                parts = Path(info.filename).parts
                rel_parts = parts[1:] if len(parts) > 1 else parts
                if not rel_parts or any(p in IGNORED_DIRS for p in rel_parts[:-1]):
                    continue

                filename = rel_parts[-1]
                if filename.lower().endswith(IGNORED_SUFFIXES):
                    continue

                ext = Path(filename).suffix
                if ext not in COMMENT_STYLES:
                    ext = ext.lower()
                    if ext not in COMMENT_STYLES:
                        continue

                raw = zf.read(info)
                if b"\x00" in raw[:4096]:
                    continue

                text = raw.decode("utf-8", errors="ignore")
                imported_libs.update(self._extraer_imports(text, ext))

                stats = self._analizar_archivo(text, ext)
                if stats["code_lines"] == 0 and stats["comment_lines"] == 0:
                    continue

                source_files_count += 1
                total_loc += stats["code_lines"]
                total_comments += stats["comment_lines"]
                total_blank_lines += stats["blank_lines"]
                total_long_lines += stats["long_lines"]
                todo_count += stats["todo_count"]
                deprecated_count += stats["deprecated_count"]
                if stats["code_lines"] > LARGE_FILE_LOC_THRESHOLD:
                    large_file_count += 1

            fallback_deps = self._contar_deps_zip(zf)

        if len(imported_libs) > 0:
            num_dependencias = len(imported_libs)
        else:
            sbom_deps = self._sbom_deps(owner, repo)
            num_dependencias = sbom_deps if sbom_deps is not None else fallback_deps

        if total_loc > 0:
            bloques_10k_loc = max(1, round(total_loc / 10_000))
            todo_10k_loc = round(todo_count / bloques_10k_loc, 4)
            colab_10k_loc = round(num_colaboradores / bloques_10k_loc, 4)
            large_files_10k_loc = round(large_file_count / bloques_10k_loc, 4)
            deprecated_10k_loc = round(deprecated_count / bloques_10k_loc, 4)
            long_lines_10k_loc = round(total_long_lines / bloques_10k_loc, 4)
            blank_lines_10k_loc = round(total_blank_lines / bloques_10k_loc, 4)
        else:
            todo_10k_loc = colab_10k_loc = large_files_10k_loc = 0.0
            deprecated_10k_loc = long_lines_10k_loc = blank_lines_10k_loc = 0.0

        commits_dia = round(total_commits / dias_vida, 4)
        total_non_blank = total_loc + total_comments
        pct_comentarios = round((total_comments / total_non_blank) * 100.0, 2) if total_non_blank > 0 else 0.0
        avg_loc_file = round(total_loc / source_files_count, 2) if source_files_count > 0 else 0.0
        ratio_forks_estrellas = round(forks / estrellas, 4) if estrellas > 0 else 0.0
        ratio_colab_estrellas = round(num_colaboradores / estrellas, 4) if estrellas > 0 else 0.0

        return {
            "language": language,
            "large_file_count": large_file_count,
            "todo_count": todo_count,
            "deprecated_count": deprecated_count,
            "pct_comentarios": pct_comentarios,
            "tamano_mb": tamano_mb,
            "todo_10k_loc": todo_10k_loc,
            "colab_10k_loc": colab_10k_loc,
            "large_files_10k_loc": large_files_10k_loc,
            "deprecated_10k_loc": deprecated_10k_loc,
            "long_lines_10k_loc": long_lines_10k_loc,
            "commits_dia": commits_dia,
            "blank_lines_10k_loc": blank_lines_10k_loc,
            "avg_loc_file": avg_loc_file,
            "num_dependencias": num_dependencias,
            "estrellas": estrellas,
            "ratio_forks_estrellas": ratio_forks_estrellas,
            "ratio_colab_estrellas": ratio_colab_estrellas,
            "branches": branches,
        }