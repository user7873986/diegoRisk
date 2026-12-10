from __future__ import annotations

import concurrent.futures
import configparser
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ImportError:
    tomllib = None  # type: ignore[assignment]

GITHUB_API_BASE = "https://api.github.com"
USER_AGENT = "VeriRisk-SCA-Crawler/1.0"
SECONDS_PER_YEAR = 365.25 * 86400.0

IGNORED_DIRS = {
    ".git", ".github", ".idea", ".vscode", "node_modules", "vendor",
    "venv", ".venv", "env", "__pycache__", "dist", "build", "target",
    "out", "bin", "obj", ".tox", "third_party", "external",
}


class SCACrawler:
    """Recolector ligero de métricas SCA en memoria a partir de un enlace de GitHub."""

    def __init__(self, token: str | None = None, timeout: int = 30) -> None:
        self.token = token or os.environ.get("GITHUB_TOKEN")
        self.timeout = timeout

    def obtener_datos(self, url: str):
        """
        Recibe una URL de GitHub (ej. 'https://github.com/owner/repo') y devuelve
        un diccionario con las 5 variables de entrada para el modelo SCA.
        """
        owner, repo = self._parse_github_url(url)

        # 1. Metadatos principales del repositorio
        repo_data, _ = self._request_json(f"/repos/{owner}/{repo}")

        lenguaje: str | None = repo_data.get("language")
        if not lenguaje:
            langs_data, _ = self._request_json(f"/repos/{owner}/{repo}/languages")
            if langs_data:
                lenguaje = max(langs_data, key=langs_data.get)
        lenguaje = lenguaje or "Unknown"

        default_branch = repo_data.get("default_branch", "main")
        created_at = datetime.fromisoformat(repo_data["created_at"].replace("Z", "+00:00"))
        edad_anios = round(
            max(0.0, (datetime.now(timezone.utc) - created_at).total_seconds() / SECONDS_PER_YEAR),
            4,
        )

        # 2. Número de contribuidores
        contributors = self._get_paginated_count(
            f"/repos/{owner}/{repo}/contributors", {"anon": "true"}
        )

        # 3. Extracción de dependencias desde ficheros manifest (ZIP en memoria)
        deps: set[tuple[str, str]] = set()
        try:
            zip_bytes = self._request_bytes(f"/repos/{owner}/{repo}/zipball/{default_branch}")
            deps = self._extract_manifest_dependencies(zip_bytes)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise

        if not deps:
            deps = self._extract_sbom_dependencies(owner, repo)

        # 4. Edad media de las dependencias
        edad_paquete_anios = self._compute_average_package_age_years(deps)

        return lenguaje,len(deps),edad_anios,contributors, edad_paquete_anios

    # ==========================================================================
    # MÉTODOS INTERNOS DE RED Y PARSEO
    # ==========================================================================
    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request_json(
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
                    "Límite de peticiones de la API de GitHub alcanzado. Configura GITHUB_TOKEN."
                ) from e
            raise

    def _request_bytes(self, path: str) -> bytes:
        url = f"{GITHUB_API_BASE}{path}"
        req = urllib.request.Request(url, headers=self._headers())
        with urllib.request.urlopen(req, timeout=max(self.timeout, 120)) as resp:
            return resp.read()

    def _get_paginated_count(self, path: str, params: dict[str, Any] | None = None) -> int:
        query = dict(params or {})
        query["per_page"] = 1
        try:
            data, headers = self._request_json(path, query)
        except urllib.error.HTTPError as e:
            if e.code in (404, 409, 204):
                return 0
            raise

        link = headers.get("link", "")
        if link:
            match = re.search(r'[?&]page=(\d+)>;\s*rel="last"', link)
            if match:
                return int(match.group(1))
        return len(data) if isinstance(data, list) else 0

    @staticmethod
    def _parse_github_url(url: str) -> tuple[str, str]:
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

    @staticmethod
    def _parse_iso_datetime(value: str) -> datetime | None:
        if not value:
            return None
        try:
            cleaned = value.strip().replace("Z", "+00:00")
            dt = datetime.fromisoformat(cleaned)
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
        except ValueError:
            return None

    @staticmethod
    def _http_get_json(url: str, timeout: int = 12) -> Any | None:
        req = urllib.request.Request(
            url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception:
            return None

    @staticmethod
    def _extract_req_name(spec: str) -> str | None:
        cleaned = spec.strip()
        if not cleaned or cleaned.startswith(("#", "-r", "-c", "-e", "--", "git+", "http://", "https://")):
            return None
        name = re.split(r"[=<>!~;\[\s@]", cleaned, maxsplit=1)[0].strip()
        return name.lower() if name else None

    def _extract_manifest_dependencies(self, zip_bytes: bytes) -> set[tuple[str, str]]:
        deps: set[tuple[str, str]] = set()

        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir() or info.file_size == 0 or info.file_size > 2 * 1024 * 1024:
                    continue

                parts = Path(info.filename).parts
                rel_parts = parts[1:] if len(parts) > 1 else parts
                if not rel_parts or any(p in IGNORED_DIRS for p in rel_parts[:-1]):
                    continue

                name = rel_parts[-1].lower()
                try:
                    content = zf.read(info).decode("utf-8", errors="ignore")
                except Exception:
                    continue

                if name == "package.json":
                    try:
                        pkg = json.loads(content)
                        for key in ("dependencies", "devDependencies", "peerDependencies"):
                            if isinstance(pkg.get(key), dict):
                                for dep_name in pkg[key]:
                                    if dep_name:
                                        deps.add(("npm", dep_name))
                    except json.JSONDecodeError:
                        pass

                elif re.fullmatch(r"requirements.*\.txt", name):
                    for line in content.splitlines():
                        pkg_name = self._extract_req_name(line)
                        if pkg_name:
                            deps.add(("pypi", pkg_name))

                elif name == "pyproject.toml" and tomllib is not None:
                    try:
                        data = tomllib.loads(content)
                        for d in data.get("project", {}).get("dependencies", []):
                            pkg_name = self._extract_req_name(str(d))
                            if pkg_name:
                                deps.add(("pypi", pkg_name))
                        opt_deps = data.get("project", {}).get("optional-dependencies", {})
                        if isinstance(opt_deps, dict):
                            for group in opt_deps.values():
                                if isinstance(group, list):
                                    for d in group:
                                        pkg_name = self._extract_req_name(str(d))
                                        if pkg_name:
                                            deps.add(("pypi", pkg_name))
                        poetry_deps = data.get("tool", {}).get("poetry", {}).get("dependencies", {})
                        if isinstance(poetry_deps, dict):
                            for k in poetry_deps:
                                if k.lower() != "python":
                                    deps.add(("pypi", k.lower()))
                    except Exception:
                        pass

                elif name == "setup.cfg":
                    try:
                        cp = configparser.ConfigParser()
                        cp.read_string(content)
                        if cp.has_option("options", "install_requires"):
                            for line in cp.get("options", "install_requires").splitlines():
                                pkg_name = self._extract_req_name(line)
                                if pkg_name:
                                    deps.add(("pypi", pkg_name))
                    except Exception:
                        pass

                elif name == "pipfile" and tomllib is not None:
                    try:
                        data = tomllib.loads(content)
                        for section in ("packages", "dev-packages"):
                            if isinstance(data.get(section), dict):
                                for k in data[section]:
                                    deps.add(("pypi", k.lower()))
                    except Exception:
                        pass

                elif name == "cargo.toml" and tomllib is not None:
                    try:
                        data = tomllib.loads(content)
                        for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                            if isinstance(data.get(key), dict):
                                for k in data[key]:
                                    deps.add(("cargo", k))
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
                                deps.add(("go", stripped.split()[0]))
                        elif stripped.startswith("require "):
                            tokens = stripped.split()
                            if len(tokens) >= 2:
                                deps.add(("go", tokens[1]))

                elif name == "pom.xml":
                    for match in re.finditer(r"<dependency>(.*?)</dependency>", content, re.DOTALL):
                        block = match.group(1)
                        g = re.search(r"<groupId>\s*([^<\s$]+)\s*</groupId>", block)
                        a = re.search(r"<artifactId>\s*([^<\s$]+)\s*</artifactId>", block)
                        if g and a:
                            deps.add(("maven", f"{g.group(1)}:{a.group(1)}"))

                elif name in ("build.gradle", "build.gradle.kts"):
                    for match in re.finditer(
                        r"""(?:implementation|api|compile|testImplementation|runtimeOnly)\s*\(?\s*['"]([^:'"\s]+:[^:'"\s]+)(?::[^'"]*)?['"]""",
                        content,
                    ):
                        deps.add(("maven", match.group(1)))

                elif name == "composer.json":
                    try:
                        comp = json.loads(content)
                        for key in ("require", "require-dev"):
                            if isinstance(comp.get(key), dict):
                                for k in comp[key]:
                                    if k != "php" and not k.startswith("ext-") and "/" in k:
                                        deps.add(("packagist", k.lower()))
                    except json.JSONDecodeError:
                        pass

                elif name == "gemfile":
                    for match in re.finditer(r"""^\s*gem\s+['"]([^'"]+)['"]""", content, re.MULTILINE):
                        deps.add(("rubygems", match.group(1)))

                elif name.endswith(".csproj"):
                    for match in re.finditer(r'PackageReference\s+Include="([^"]+)"', content):
                        deps.add(("nuget", match.group(1)))

        return deps

    def _extract_sbom_dependencies(self, owner: str, repo: str) -> set[tuple[str, str]]:
        deps: set[tuple[str, str]] = set()
        try:
            data, _ = self._request_json(f"/repos/{owner}/{repo}/dependency-graph/sbom")
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 422):
                return deps
            raise

        purl_map = {
            "pypi": "pypi", "npm": "npm", "cargo": "cargo", "golang": "go",
            "maven": "maven", "gem": "rubygems", "composer": "packagist", "nuget": "nuget",
        }
        root_name = f"com.github.{owner}/{repo}".lower()

        for pkg in data.get("sbom", {}).get("packages", []):
            if str(pkg.get("name", "")).lower() == root_name:
                continue
            for ref in pkg.get("externalRefs", []):
                if ref.get("referenceType") == "purl":
                    purl = str(ref.get("referenceLocator", ""))
                    m = re.match(r"^pkg:([^/]+)/([^@?#]+)", purl)
                    if m:
                        eco = purl_map.get(m.group(1).lower())
                        raw_name = urllib.parse.unquote(m.group(2))
                        if eco == "maven" and "/" in raw_name:
                            raw_name = raw_name.replace("/", ":", 1)
                        if eco:
                            deps.add((eco, raw_name))
                    break
        return deps

    def _get_creation_date_deps_dev(self, system: str, name: str) -> datetime | None:
        encoded = urllib.parse.quote(name, safe="")
        data = self._http_get_json(f"https://api.deps.dev/v3/systems/{system}/packages/{encoded}")
        if not isinstance(data, dict):
            return None
        dates = [
            dt for ver in data.get("versions", [])
            if (dt := self._parse_iso_datetime(str(ver.get("publishedAt", "")))) is not None
        ]
        return min(dates) if dates else None

    def _get_package_creation_date(self, ecosystem: str, name: str) -> datetime | None:
        if ecosystem == "pypi":
            encoded = urllib.parse.quote(name, safe="")
            data = self._http_get_json(f"https://pypi.org/pypi/{encoded}/json")
            if isinstance(data, dict):
                dates = [
                    dt for files in data.get("releases", {}).values() if isinstance(files, list)
                    for f in files
                    if (ts := f.get("upload_time_iso_8601") or f.get("upload_time"))
                    and (dt := self._parse_iso_datetime(str(ts))) is not None
                ]
                if dates:
                    return min(dates)
            return self._get_creation_date_deps_dev("pypi", name)

        if ecosystem == "npm":
            encoded = urllib.parse.quote(name, safe="@")
            data = self._http_get_json(f"https://registry.npmjs.org/{encoded}")
            if isinstance(data, dict) and (created := data.get("time", {}).get("created")):
                if (dt := self._parse_iso_datetime(str(created))) is not None:
                    return dt
            return self._get_creation_date_deps_dev("npm", name)

        if ecosystem == "cargo":
            encoded = urllib.parse.quote(name, safe="")
            data = self._http_get_json(f"https://crates.io/api/v1/crates/{encoded}")
            if isinstance(data, dict) and (created := data.get("crate", {}).get("created_at")):
                if (dt := self._parse_iso_datetime(str(created))) is not None:
                    return dt
            return self._get_creation_date_deps_dev("cargo", name)

        if ecosystem == "rubygems":
            encoded = urllib.parse.quote(name, safe="")
            data = self._http_get_json(f"https://rubygems.org/api/v1/versions/{encoded}.json")
            if isinstance(data, list):
                dates = [
                    dt for ver in data if isinstance(ver, dict)
                    if (dt := self._parse_iso_datetime(str(ver.get("created_at", "")))) is not None
                ]
                if dates:
                    return min(dates)
            return None

        if ecosystem == "packagist":
            data = self._http_get_json(f"https://packagist.org/packages/{name}.json")
            if isinstance(data, dict) and (created := data.get("package", {}).get("time")):
                return self._parse_iso_datetime(str(created))
            return None

        if ecosystem == "maven":
            if (dt := self._get_creation_date_deps_dev("maven", name)) is not None:
                return dt
            if ":" in name:
                group_id, artifact_id = name.split(":", 1)
                q = urllib.parse.quote(f'g:"{group_id}" AND a:"{artifact_id}"')
                data = self._http_get_json(
                    f"https://search.maven.org/solrsearch/select?q={q}&core=gav&rows=200&wt=json"
                )
                if isinstance(data, dict):
                    timestamps = [
                        int(d["timestamp"])
                        for d in data.get("response", {}).get("docs", [])
                        if isinstance(d, dict) and "timestamp" in d
                    ]
                    if timestamps:
                        return datetime.fromtimestamp(min(timestamps) / 1000.0, tz=timezone.utc)
            return None

        if ecosystem == "go":
            return self._get_creation_date_deps_dev("go", name)

        if ecosystem == "nuget":
            if (dt := self._get_creation_date_deps_dev("nuget", name)) is not None:
                return dt
            encoded = urllib.parse.quote(name.lower(), safe="")
            data = self._http_get_json(
                f"https://api.nuget.org/v3/registration5-semver1/{encoded}/index.json"
            )
            if isinstance(data, dict):
                dates = [
                    dt for page in data.get("items", []) for item in page.get("items", [])
                    if (pub := item.get("catalogEntry", {}).get("published"))
                    and (dt := self._parse_iso_datetime(str(pub))) is not None and dt.year > 1970
                ]
                if dates:
                    return min(dates)
            return None

        return None

    def _compute_average_package_age_years(
        self, deps: set[tuple[str, str]], max_workers: int = 10
    ) -> float:
        if not deps:
            return 0.0

        now = datetime.now(timezone.utc)
        ages_years: list[float] = []

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [
                executor.submit(self._get_package_creation_date, eco, name)
                for eco, name in deps
            ]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    created_dt = fut.result()
                except Exception:
                    created_dt = None
                if created_dt is not None:
                    ages_years.append(max(0.0, (now - created_dt).total_seconds() / SECONDS_PER_YEAR))

        return round(sum(ages_years) / len(ages_years), 4) if ages_years else 0.0