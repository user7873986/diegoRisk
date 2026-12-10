import concurrent.futures
import configparser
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
SECONDS_PER_YEAR = 365.25 * 86400.0

IGNORED_DIRS = {
    ".git", ".github", ".idea", ".vscode", "node_modules", "vendor",
    "venv", ".venv", "env", "__pycache__", "dist", "build", "target",
    "out", "bin", "obj", ".tox", "third_party", "external",
}


class SCACrawler:
    def __init__(self, token: str | None = None):
        self.token = token or os.environ.get("GITHUB_TOKEN")

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "diegoRisk-sca-crawler/1.0",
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

    def _parse_iso(self, value: str) -> datetime | None:
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
        except ValueError:
            return None

    def _get_json_public(self, url: str):
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "diegoRisk-sca-crawler/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                return json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception:
            return None

    def _extract_req_name(self, spec: str) -> str | None:
        cleaned = spec.strip()
        if not cleaned or cleaned.startswith(("#", "-r", "-c", "-e", "--", "git+", "http://", "https://")):
            return None
        name = re.split(r"[=<>!~;\[\s@]", cleaned, maxsplit=1)[0].strip()
        return name.lower() if name else None

    def _extraer_deps_manifest(self, zip_bytes: bytes) -> set[tuple[str, str]]:
        deps = set()
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir() or info.file_size == 0 or info.file_size > 2 * 1024 * 1024:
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
                                deps.update(("npm", k) for k in pkg[key] if k)
                    except json.JSONDecodeError:
                        pass
                elif re.fullmatch(r"requirements.*\.txt", name):
                    for line in content.splitlines():
                        if pkg_name := self._extract_req_name(line):
                            deps.add(("pypi", pkg_name))
                elif name == "pyproject.toml":
                    try:
                        data = tomllib.loads(content)
                        for d in data.get("project", {}).get("dependencies", []):
                            if pkg_name := self._extract_req_name(str(d)):
                                deps.add(("pypi", pkg_name))
                        for group in data.get("project", {}).get("optional-dependencies", {}).values():
                            if isinstance(group, list):
                                for d in group:
                                    if pkg_name := self._extract_req_name(str(d)):
                                        deps.add(("pypi", pkg_name))
                        for k in data.get("tool", {}).get("poetry", {}).get("dependencies", {}):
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
                                if pkg_name := self._extract_req_name(line):
                                    deps.add(("pypi", pkg_name))
                    except Exception:
                        pass
                elif name == "pipfile":
                    try:
                        data = tomllib.loads(content)
                        for section in ("packages", "dev-packages"):
                            if isinstance(data.get(section), dict):
                                deps.update(("pypi", k.lower()) for k in data[section])
                    except Exception:
                        pass
                elif name == "cargo.toml":
                    try:
                        data = tomllib.loads(content)
                        for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                            if isinstance(data.get(key), dict):
                                deps.update(("cargo", k) for k in data[key])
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
                                deps.add(("go", s.split()[0]))
                        elif s.startswith("require ") and len(s.split()) >= 2:
                            deps.add(("go", s.split()[1]))
                elif name == "pom.xml":
                    for m in re.finditer(r"<dependency>(.*?)</dependency>", content, re.DOTALL):
                        g = re.search(r"<groupId>\s*([^<\s$]+)\s*</groupId>", m.group(1))
                        a = re.search(r"<artifactId>\s*([^<\s$]+)\s*</artifactId>", m.group(1))
                        if g and a:
                            deps.add(("maven", f"{g.group(1)}:{a.group(1)}"))
                elif name in ("build.gradle", "build.gradle.kts"):
                    for m in re.finditer(r"""(?:implementation|api|compile|testImplementation|runtimeOnly)\s*\(?\s*['"]([^:'"\s]+:[^:'"\s]+)(?::[^'"]*)?['"]""", content):
                        deps.add(("maven", m.group(1)))
                elif name == "composer.json":
                    try:
                        comp = json.loads(content)
                        for key in ("require", "require-dev"):
                            if isinstance(comp.get(key), dict):
                                deps.update(("packagist", k.lower()) for k in comp[key] if k != "php" and not k.startswith("ext-") and "/" in k)
                    except json.JSONDecodeError:
                        pass
                elif name == "gemfile":
                    for m in re.finditer(r"""^\s*gem\s+['"]([^'"]+)['"]""", content, re.MULTILINE):
                        deps.add(("rubygems", m.group(1)))
                elif name.endswith(".csproj"):
                    for m in re.finditer(r'PackageReference\s+Include="([^"]+)"', content):
                        deps.add(("nuget", m.group(1)))

        return deps

    def _extraer_deps_sbom(self, owner: str, repo: str) -> set[tuple[str, str]]:
        deps = set()
        try:
            data, _ = self._request_json(f"/repos/{owner}/{repo}/dependency-graph/sbom")
        except urllib.error.HTTPError:
            return deps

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
                    m = re.match(r"^pkg:([^/]+)/([^@?#]+)", str(ref.get("referenceLocator", "")))
                    if m:
                        eco = purl_map.get(m.group(1).lower())
                        raw_name = urllib.parse.unquote(m.group(2))
                        if eco == "maven" and "/" in raw_name:
                            raw_name = raw_name.replace("/", ":", 1)
                        if eco:
                            deps.add((eco, raw_name))
                    break
        return deps

    def _fecha_deps_dev(self, system: str, name: str) -> datetime | None:
        encoded = urllib.parse.quote(name, safe="")
        data = self._get_json_public(f"https://api.deps.dev/v3/systems/{system}/packages/{encoded}")
        if not isinstance(data, dict):
            return None
        dates = [
            dt for ver in data.get("versions", [])
            if (dt := self._parse_iso(str(ver.get("publishedAt", "")))) is not None
        ]
        return min(dates) if dates else None

    def _fecha_creacion_paquete(self, ecosystem: str, name: str) -> datetime | None:
        if ecosystem == "pypi":
            data = self._get_json_public(f"https://pypi.org/pypi/{urllib.parse.quote(name, safe='')}/json")
            if isinstance(data, dict):
                dates = [
                    dt for files in data.get("releases", {}).values() if isinstance(files, list)
                    for f in files
                    if (ts := f.get("upload_time_iso_8601") or f.get("upload_time"))
                    and (dt := self._parse_iso(str(ts))) is not None
                ]
                if dates:
                    return min(dates)
            return self._fecha_deps_dev("pypi", name)

        if ecosystem == "npm":
            data = self._get_json_public(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}")
            if isinstance(data, dict) and (created := data.get("time", {}).get("created")):
                if dt := self._parse_iso(str(created)):
                    return dt
            return self._fecha_deps_dev("npm", name)

        if ecosystem == "cargo":
            data = self._get_json_public(f"https://crates.io/api/v1/crates/{urllib.parse.quote(name, safe='')}")
            if isinstance(data, dict) and (created := data.get("crate", {}).get("created_at")):
                if dt := self._parse_iso(str(created)):
                    return dt
            return self._fecha_deps_dev("cargo", name)

        if ecosystem == "rubygems":
            data = self._get_json_public(f"https://rubygems.org/api/v1/versions/{urllib.parse.quote(name, safe='')}.json")
            if isinstance(data, list):
                dates = [dt for v in data if isinstance(v, dict) and (dt := self._parse_iso(str(v.get("created_at", ""))))]
                if dates:
                    return min(dates)
            return None

        if ecosystem == "packagist":
            data = self._get_json_public(f"https://packagist.org/packages/{name}.json")
            if isinstance(data, dict) and (created := data.get("package", {}).get("time")):
                return self._parse_iso(str(created))
            return None

        if ecosystem == "maven":
            if dt := self._fecha_deps_dev("maven", name):
                return dt
            if ":" in name:
                g, a = name.split(":", 1)
                q = urllib.parse.quote(f'g:"{g}" AND a:"{a}"')
                data = self._get_json_public(f"https://search.maven.org/solrsearch/select?q={q}&core=gav&rows=200&wt=json")
                if isinstance(data, dict):
                    ts = [int(d["timestamp"]) for d in data.get("response", {}).get("docs", []) if isinstance(d, dict) and "timestamp" in d]
                    if ts:
                        return datetime.fromtimestamp(min(ts) / 1000.0, tz=timezone.utc)
            return None

        if ecosystem == "go":
            return self._fecha_deps_dev("go", name)

        if ecosystem == "nuget":
            if dt := self._fecha_deps_dev("nuget", name):
                return dt
            data = self._get_json_public(f"https://api.nuget.org/v3/registration5-semver1/{urllib.parse.quote(name.lower(), safe='')}/index.json")
            if isinstance(data, dict):
                dates = [
                    dt for page in data.get("items", []) for item in page.get("items", [])
                    if (pub := item.get("catalogEntry", {}).get("published"))
                    and (dt := self._parse_iso(str(pub))) is not None and dt.year > 1970
                ]
                if dates:
                    return min(dates)
            return None

        return None

    def _edad_media_paquetes(self, deps: set[tuple[str, str]]) -> float:
        if not deps:
            return 0.0

        now = datetime.now(timezone.utc)
        edades = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(self._fecha_creacion_paquete, eco, name) for eco, name in deps]
            for fut in concurrent.futures.as_completed(futures):
                created_dt = fut.result()
                if created_dt is not None:
                    edades.append(max(0.0, (now - created_dt).total_seconds() / SECONDS_PER_YEAR))

        return round(sum(edades) / len(edades), 4) if edades else 0.0

    def obtener_datos(self, url: str) -> dict:
        owner, repo = self._parse_url(url)
        repo_data, _ = self._request_json(f"/repos/{owner}/{repo}")

        lenguaje = repo_data.get("language")
        if not lenguaje:
            langs_data, _ = self._request_json(f"/repos/{owner}/{repo}/languages")
            lenguaje = max(langs_data, key=langs_data.get) if langs_data else "Unknown"

        default_branch = repo_data.get("default_branch", "main")
        created_at = datetime.fromisoformat(repo_data["created_at"].replace("Z", "+00:00"))
        antiguedad_repo_anos = round(
            max(0.0, (datetime.now(timezone.utc) - created_at).total_seconds() / SECONDS_PER_YEAR),
            4,
        )

        contribuidores = self._paginated_count(f"/repos/{owner}/{repo}/contributors", {"anon": "true"})

        deps = set()
        try:
            zip_bytes = self._request_bytes(f"/repos/{owner}/{repo}/zipball/{default_branch}")
            deps = self._extraer_deps_manifest(zip_bytes)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise

        if not deps:
            deps = self._extraer_deps_sbom(owner, repo)

        edad_paquete_anos = self._edad_media_paquetes(deps)

        return {
            "Lenguaje": lenguaje,
            "num_deps": len(deps),
            "edad_anios": antiguedad_repo_anos,
            "contributors": contribuidores,
            "edad_paquete_anios": edad_paquete_anos,
        }