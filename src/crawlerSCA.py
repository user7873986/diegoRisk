#!/usr/bin/env python3
"""
Recolector de métricas SCA (Software Composition Analysis) de repositorios de GitHub
a partir de sus ficheros manifest, la API de GitHub y las APIs de los registros de paquetes.

Uso:
    python crawlerSCA.py https://github.com/owner/repo
    python crawlerSCA.py https://github.com/owner/repo --token TU_TOKEN --output salida.csv
    python crawlerSCA.py --input repos.txt --output salida.json

Variables recolectadas:
    1. Lenguaje
    2. num deps
    3. edad_anios
    4. contributors
    5. edad_paquete_anios
"""

from __future__ import annotations

import argparse
import concurrent.futures
import configparser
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
USER_AGENT = "diegoRisk-github-sca-crawler/1.0"
SECONDS_PER_YEAR = 365.25 * 86400.0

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
    "third_party",
    "external",
}


@dataclass
class SCAMetrics:
    Lenguaje: str
    num_deps: int
    edad_anios: float
    contributors: int
    edad_paquete_anios: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "Lenguaje": self.Lenguaje,
            "num deps": self.num_deps,
            "edad_anios": self.edad_anios,
            "contributors": self.contributors,
            "edad_paquete_anios": self.edad_paquete_anios,
        }


class GitHubClient:
    """Cliente ligero para la API REST de GitHub usando solo la biblioteca estándar."""

    def __init__(self, token: str | None = None, timeout: int = 30) -> None:
        self.token = token or os.environ.get("GITHUB_TOKEN")
        self.timeout = timeout

    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "User-Agent": USER_AGENT,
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
            if e.code in (404, 409, 204):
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


def _parse_iso_datetime(value: str) -> datetime | None:
    if not value:
        return None
    try:
        cleaned = value.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _http_get_json(url: str, timeout: int = 12) -> Any | None:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return None


def _extract_req_name(spec: str) -> str | None:
    cleaned = spec.strip()
    if not cleaned or cleaned.startswith(("#", "-r", "-c", "-e", "--", "git+", "http://", "https://")):
        return None
    name = re.split(r"[=<>!~;\[\s@]", cleaned, maxsplit=1)[0].strip()
    return name.lower() if name else None


def extract_manifest_dependencies(zip_bytes: bytes) -> set[tuple[str, str]]:
    """
    Extrae dependencias únicas (ecosistema, nombre_paquete) leyendo los ficheros
    manifest del repositorio directamente desde el zip en memoria.
    """
    deps: set[tuple[str, str]] = set()

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir() or info.file_size == 0 or info.file_size > 2 * 1024 * 1024:
                continue

            parts = Path(info.filename).parts
            rel_parts = parts[1:] if len(parts) > 1 else parts
            if not rel_parts:
                continue
            if any(p in IGNORED_DIRS for p in rel_parts[:-1]):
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
                            for dep_name in pkg[key].keys():
                                if dep_name:
                                    deps.add(("npm", dep_name))
                except json.JSONDecodeError:
                    pass

            elif re.fullmatch(r"requirements.*\.txt", name):
                for line in content.splitlines():
                    pkg_name = _extract_req_name(line)
                    if pkg_name:
                        deps.add(("pypi", pkg_name))

            elif name == "pyproject.toml" and tomllib is not None:
                try:
                    data = tomllib.loads(content)
                    for d in data.get("project", {}).get("dependencies", []):
                        pkg_name = _extract_req_name(str(d))
                        if pkg_name:
                            deps.add(("pypi", pkg_name))
                    opt_deps = data.get("project", {}).get("optional-dependencies", {})
                    if isinstance(opt_deps, dict):
                        for group in opt_deps.values():
                            if isinstance(group, list):
                                for d in group:
                                    pkg_name = _extract_req_name(str(d))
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
                            pkg_name = _extract_req_name(line)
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
                for match in re.finditer(
                    r"<dependency>(.*?)</dependency>", content, re.DOTALL
                ):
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
                for match in re.finditer(
                    r"""^\s*gem\s+['"]([^'"]+)['"]""", content, re.MULTILINE
                ):
                    deps.add(("rubygems", match.group(1)))

            elif name.endswith(".csproj"):
                for match in re.finditer(r'PackageReference\s+Include="([^"]+)"', content):
                    deps.add(("nuget", match.group(1)))

    return deps


def extract_sbom_dependencies(
    client: GitHubClient, owner: str, repo: str
) -> set[tuple[str, str]]:
    """Respaldo: extrae dependencias desde la API SBOM de GitHub usando sus PURLs."""
    deps: set[tuple[str, str]] = set()
    try:
        data, _ = client.request_json(f"/repos/{owner}/{repo}/dependency-graph/sbom")
    except urllib.error.HTTPError as e:
        if e.code in (403, 404, 422):
            return deps
        raise

    purl_map = {
        "pypi": "pypi",
        "npm": "npm",
        "cargo": "cargo",
        "golang": "go",
        "maven": "maven",
        "gem": "rubygems",
        "composer": "packagist",
        "nuget": "nuget",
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


def _get_creation_date_deps_dev(system: str, name: str) -> datetime | None:
    """Consulta la API pública de deps.dev para obtener la fecha de primera publicación."""
    encoded = urllib.parse.quote(name, safe="")
    url = f"https://api.deps.dev/v3/systems/{system}/packages/{encoded}"
    data = _http_get_json(url)
    if not isinstance(data, dict):
        return None
    dates: list[datetime] = []
    for ver in data.get("versions", []):
        dt = _parse_iso_datetime(str(ver.get("publishedAt", "")))
        if dt is not None:
            dates.append(dt)
    return min(dates) if dates else None


def get_package_creation_date(ecosystem: str, name: str) -> datetime | None:
    """Consulta la API del registro correspondiente para obtener la fecha de creación del paquete."""
    if ecosystem == "pypi":
        encoded = urllib.parse.quote(name, safe="")
        data = _http_get_json(f"https://pypi.org/pypi/{encoded}/json")
        if isinstance(data, dict):
            dates: list[datetime] = []
            for files in data.get("releases", {}).values():
                if not isinstance(files, list):
                    continue
                for f in files:
                    ts = f.get("upload_time_iso_8601") or f.get("upload_time")
                    dt = _parse_iso_datetime(str(ts)) if ts else None
                    if dt is not None:
                        dates.append(dt)
            if dates:
                return min(dates)
        return _get_creation_date_deps_dev("pypi", name)

    if ecosystem == "npm":
        encoded = urllib.parse.quote(name, safe="@")
        data = _http_get_json(f"https://registry.npmjs.org/{encoded}")
        if isinstance(data, dict):
            created = data.get("time", {}).get("created")
            dt = _parse_iso_datetime(str(created)) if created else None
            if dt is not None:
                return dt
        return _get_creation_date_deps_dev("npm", name)

    if ecosystem == "cargo":
        encoded = urllib.parse.quote(name, safe="")
        data = _http_get_json(f"https://crates.io/api/v1/crates/{encoded}")
        if isinstance(data, dict):
            created = data.get("crate", {}).get("created_at")
            dt = _parse_iso_datetime(str(created)) if created else None
            if dt is not None:
                return dt
        return _get_creation_date_deps_dev("cargo", name)

    if ecosystem == "rubygems":
        encoded = urllib.parse.quote(name, safe="")
        data = _http_get_json(f"https://rubygems.org/api/v1/versions/{encoded}.json")
        if isinstance(data, list):
            dates = []
            for ver in data:
                if isinstance(ver, dict):
                    dt = _parse_iso_datetime(str(ver.get("created_at", "")))
                    if dt is not None:
                        dates.append(dt)
            if dates:
                return min(dates)
        return None

    if ecosystem == "packagist":
        data = _http_get_json(f"https://packagist.org/packages/{name}.json")
        if isinstance(data, dict):
            created = data.get("package", {}).get("time")
            dt = _parse_iso_datetime(str(created)) if created else None
            if dt is not None:
                return dt
        return None

    if ecosystem == "maven":
        dt = _get_creation_date_deps_dev("maven", name)
        if dt is not None:
            return dt
        if ":" in name:
            group_id, artifact_id = name.split(":", 1)
            q = urllib.parse.quote(f'g:"{group_id}" AND a:"{artifact_id}"')
            data = _http_get_json(
                f"https://search.maven.org/solrsearch/select?q={q}&core=gav&rows=200&wt=json"
            )
            if isinstance(data, dict):
                docs = data.get("response", {}).get("docs", [])
                timestamps = [
                    int(d["timestamp"])
                    for d in docs
                    if isinstance(d, dict) and "timestamp" in d
                ]
                if timestamps:
                    return datetime.fromtimestamp(min(timestamps) / 1000.0, tz=timezone.utc)
        return None

    if ecosystem == "go":
        return _get_creation_date_deps_dev("go", name)

    if ecosystem == "nuget":
        dt = _get_creation_date_deps_dev("nuget", name)
        if dt is not None:
            return dt
        encoded = urllib.parse.quote(name.lower(), safe="")
        data = _http_get_json(
            f"https://api.nuget.org/v3/registration5-semver1/{encoded}/index.json"
        )
        if isinstance(data, dict):
            dates = []
            for page in data.get("items", []):
                for item in page.get("items", []):
                    pub = item.get("catalogEntry", {}).get("published")
                    dt_item = _parse_iso_datetime(str(pub)) if pub else None
                    if dt_item is not None and dt_item.year > 1970:
                        dates.append(dt_item)
            if dates:
                return min(dates)
        return None

    return None


def compute_average_package_age_years(
    deps: set[tuple[str, str]], max_workers: int = 10
) -> float:
    """Calcula la edad media en años de todas las dependencias resueltas en paralelo."""
    if not deps:
        return 0.0

    now = datetime.now(timezone.utc)
    ages_years: list[float] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [
            executor.submit(get_package_creation_date, eco, name)
            for eco, name in deps
        ]
        for fut in concurrent.futures.as_completed(futures):
            try:
                created_dt = fut.result()
            except Exception:
                created_dt = None
            if created_dt is not None:
                age = max(0.0, (now - created_dt).total_seconds() / SECONDS_PER_YEAR)
                ages_years.append(age)

    if not ages_years:
        return 0.0
    return round(sum(ages_years) / len(ages_years), 4)


def collect_sca_metrics(url: str, client: GitHubClient) -> SCAMetrics:
    """Recolecta las 5 métricas SCA solicitadas para un repositorio de GitHub."""
    owner, repo = parse_github_url(url)

    # 1. Metadatos principales del repositorio
    repo_data, _ = client.request_json(f"/repos/{owner}/{repo}")

    lenguaje: str | None = repo_data.get("language")
    if not lenguaje:
        langs_data, _ = client.request_json(f"/repos/{owner}/{repo}/languages")
        if langs_data:
            lenguaje = max(langs_data, key=langs_data.get)
    lenguaje = lenguaje or "Unknown"

    default_branch = repo_data.get("default_branch", "main")
    created_at_str = repo_data.get("created_at")
    created_at = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
    antiguedad_repo_anos = round(
        max(0.0, (datetime.now(timezone.utc) - created_at).total_seconds() / SECONDS_PER_YEAR),
        4,
    )

    # 2. Número de contribuidores
    contribuidores = client.get_paginated_count(
        f"/repos/{owner}/{repo}/contributors", {"anon": "true"}
    )

    # 3. Extracción de dependencias desde ficheros manifest (zipball en memoria)
    deps: set[tuple[str, str]] = set()
    try:
        zip_bytes = client.request_bytes(f"/repos/{owner}/{repo}/zipball/{default_branch}")
        deps = extract_manifest_dependencies(zip_bytes)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise

    # Respaldo con SBOM si no se encontraron ficheros manifest
    if not deps:
        deps = extract_sbom_dependencies(client, owner, repo)

    # 4. Edad media de las dependencias consultando las APIs de los registros
    edad_paquete_anos = compute_average_package_age_years(deps)

    return SCAMetrics(
        Lenguaje=lenguaje,
        num_deps=len(deps),
        edad_anios=antiguedad_repo_anos,
        contributors=contribuidores,
        edad_paquete_anios=edad_paquete_anos,
    )


def save_results(results: list[SCAMetrics], output_path: str) -> None:
    """Guarda los resultados en formato JSON o CSV según la extensión."""
    path = Path(output_path)
    rows = [r.to_dict() for r in results]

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
        description="Recolecta métricas SCA de repositorios de GitHub a partir de sus manifiestos."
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
    results: list[SCAMetrics] = []

    for url in urls:
        try:
            metrics = collect_sca_metrics(url, client)
            results.append(metrics)
            print(json.dumps(metrics.to_dict(), indent=2, ensure_ascii=False))
        except Exception as exc:
            print(f"[ERROR] {url}: {exc}", file=sys.stderr)

    if args.output and results:
        save_results(results, args.output)
        print(f"\nResultados guardados en: {args.output}")

    return 0 if results else 1


if __name__ == "__main__":
    raise SystemExit(main())
