"""Environment fingerprints and explicit tool-execution provenance."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Sequence

from .knowledge_state import scan_project

TOOL_PROBES: dict[str, tuple[list[str], list[str]]] = {
    "python": ([sys.executable], ["--version"]),
    "python3": (["python3"], ["--version"]), "python.exe": (["python.exe"], ["--version"]),
    "pip": (["pip"], ["--version"]), "pip3": (["pip3"], ["--version"]),
    "gcc": (["gcc"], ["--version"]), "g++": (["g++"], ["--version"]),
    "clang": (["clang"], ["--version"]), "clang++": (["clang++"], ["--version"]),
    "cl": (["cl"], []), "cmake": (["cmake"], ["--version"]),
    "make": (["make"], ["--version"]), "ninja": (["ninja"], ["--version"]),
    "cargo": (["cargo"], ["--version"]), "rustc": (["rustc"], ["--version"]),
    "java": (["java"], ["--version"]), "javac": (["javac"], ["--version"]),
    "gradle": (["gradle"], ["--version"]), "mvn": (["mvn"], ["--version"]),
    "node": (["node"], ["--version"]), "npm": (["npm"], ["--version"]),
    "git": (["git"], ["--version"]), "bash": (["bash"], ["--version"]),
    "pwsh": (["pwsh"], ["--version"]), "powershell": (["powershell"], ["-NoLogo", "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"]),
    "iverilog": (["iverilog"], ["-V"]), "verilator": (["verilator"], ["--version"]),
    "yosys": (["yosys"], ["-V"]), "gw_sh": (["gw_sh"], []), "gw_sh.exe": (["gw_sh.exe"], []),
}

SENSITIVE = re.compile(r"(?i)(token|password|passwd|secret|api[-_]?key|authorization|credential)")
ABSOLUTE_PATH = re.compile(r"(?<!\w)(?:[A-Za-z]:[\\/]|/|\\\\)[^\s,;]+")


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _first_line(data: bytes) -> str:
    for line in data.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if line:
            # Version commands such as `pip --version` can include installation
            # paths. Preserve version text while dropping host-specific paths.
            line = re.sub(r"(?<!\w)(?:[A-Za-z]:\\|/)[^\s,;]+", "<path>", line)
            return line[:240]
    return ""


def _probe_tool(name: str) -> dict[str, Any]:
    argv, flags = TOOL_PROBES[name]
    executable = shutil.which(argv[0])
    # The active Python executable is known even when its installation folder
    # is not on PATH under the generic name.
    if name == "python" and not executable:
        executable = sys.executable
    if not executable:
        return {"available": False, "version": None}
    if not flags:
        return {"available": True, "version": None, "version_probe": "not_run"}
    try:
        result = subprocess.run([executable, *flags], capture_output=True, timeout=1.5, check=False)
        version = _first_line(result.stdout) or _first_line(result.stderr)
        return {"available": True, "version": version or None,
                "version_probe": "ok" if result.returncode == 0 else f"exit_{result.returncode}"}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": True, "version": None, "version_probe": type(exc).__name__}


def _shell_name() -> str:
    value = os.environ.get("SHELL") or os.environ.get("COMSPEC")
    if value:
        return Path(value.replace("\\", "/")).name
    if os.environ.get("PSModulePath"):
        return "PowerShell"
    if os.environ.get("BASH_VERSION"):
        return "bash"
    if os.environ.get("ZSH_VERSION"):
        return "zsh"
    if os.environ.get("FISH_VERSION"):
        return "fish"
    return "unknown"


def _distribution() -> dict[str, str] | None:
    if platform.system() != "Linux":
        return None
    try:
        info = platform.freedesktop_os_release()
        return {"name": info.get("NAME", "Linux"), "version": info.get("VERSION_ID", "")}
    except (AttributeError, OSError):
        return {"name": "Linux", "version": ""}



def _parse_pyproject_fallback(raw_toml: str) -> dict[str, Any]:
    """Minimal zero-dependency parser for [project] section on Python 3.10."""
    section = ""
    project: dict[str, Any] = {}
    in_deps = False
    deps: list[str] = []
    for raw_line in raw_toml.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]") and not in_deps:
            section = line[1:-1].strip()
            continue
        if section != "project":
            continue
        if in_deps:
            deps.extend(re.findall(r"""['"]([^'"]+)['"]""", line))
            if "]" in line:
                in_deps = False
                project["dependencies"] = deps
            continue
        m_req = re.match(r"""^requires-python\s*=\s*['"]([^'"]+)['"]""", line)
        if m_req:
            project["requires-python"] = m_req.group(1)
            continue
        if re.match(r"^dependencies\s*=\s*\[", line):
            deps = re.findall(r"""['"]([^'"]+)['"]""", line)
            if "]" in line.split("[", 1)[1]:
                project["dependencies"] = deps
            else:
                in_deps = True
    return project


def _declared_project_constraints(root: Path) -> dict[str, Any]:
    found: dict[str, Any] = {}
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        raw_toml = pyproject.read_text(encoding="utf-8", errors="replace")
        project = None
        try:
            import tomllib
            data = tomllib.loads(raw_toml)
            project = data.get("project", {})
        except ImportError:
            project = _parse_pyproject_fallback(raw_toml)
        except (OSError, ValueError, TypeError):
            found["pyproject_parse"] = "unavailable"
        if isinstance(project, dict):
            if project.get("requires-python"):
                found["python_requires"] = project["requires-python"]
            dependencies = project.get("dependencies", [])
            packages = []
            for raw in dependencies:
                name = re.split(r"[<>=!~;\[]", raw, maxsplit=1)[0].strip()
                if not name:
                    continue
                try:
                    version = importlib.metadata.version(name)
                    installed = True
                except importlib.metadata.PackageNotFoundError:
                    version, installed = None, False
                packages.append({"name": name, "declared": raw, "installed": installed, "installed_version": version})
            if packages:
                found["python_dependencies"] = packages
    standards = set()
    java_releases = set()
    target_os = set()
    target_architecture = set()
    config_names = {"CMakeLists.txt", "meson.build", "Makefile", "makefile", "build.gradle", "build.gradle.kts", "pom.xml"}
    excluded_dirs = {".git", "node_modules", "ai", "ai_out", "ai_state", "build", "dist", "target", "out", ".venv", "venv", "env", "vendor"}
    try:
        for base, dirs, files in os.walk(root):
            dirs[:] = [name for name in dirs if name.casefold() not in excluded_dirs]
            for name in files:
                if name not in config_names:
                    continue
                path = Path(base) / name
                try:
                    if path.stat().st_size > 512_000:
                        continue
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                standards.update(re.findall(r"(?:-std=(?:gnu\+\+|c\+\+)|CMAKE_CXX_STANDARD\s*[=: ]+)\s*(\d{2,4})", text, re.I))
                java_releases.update(re.findall(r"(?:maven\.compiler\.(?:release|source)|sourceCompatibility)\s*[<>=:' ]+\s*([0-9.]+)", text, re.I))
                target_os.update(re.findall(r"CMAKE_SYSTEM_NAME\s*[=: ]+\s*[\"']?([A-Za-z0-9_.-]+)", text, re.I))
                target_architecture.update(re.findall(r"CMAKE_SYSTEM_PROCESSOR\s*[=: ]+\s*[\"']?([A-Za-z0-9_.-]+)", text, re.I))
    except OSError:
        pass
    if standards:
        found["cxx_standards_declared"] = sorted(standards)
    if java_releases:
        found["java_releases_declared"] = sorted(java_releases)
    if target_os:
        found["target_os_declared"] = sorted(target_os)
    if target_architecture:
        found["target_architecture_declared"] = sorted(target_architecture)
    return found


class EnvironmentProfiler:
    def __init__(self, root: str | Path, state_dir: str | Path | None = None):
        self.root = Path(root).resolve()
        self.state_dir = Path(state_dir).resolve() if state_dir else self.root / "AI_STATE" / "environment"
        self.latest_path = self.state_dir / "latest.json"
        self.actions_path = self.state_dir / "tool_actions.jsonl"

    def capture(self) -> dict[str, Any]:
        names = list(TOOL_PROBES)
        tools: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=10) as pool:
            future_map = {pool.submit(_probe_tool, name): name for name in names}
            for future in as_completed(future_map):
                name = future_map[future]
                tools[name] = future.result()
        tools = dict(sorted(tools.items()))
        host = {
            "os": platform.system() or "unknown",
            "os_release": platform.release(),
            "distribution": _distribution(),
            "architecture": platform.machine() or "unknown",
            "python": {"implementation": platform.python_implementation(),
                       "version": platform.python_version(),
                       "executable_name": Path(sys.executable).name,
                       "virtual_environment": sys.prefix != getattr(sys, "base_prefix", sys.prefix),
                       "conda": bool(os.environ.get("CONDA_PREFIX"))},
            "shell": _shell_name(),
        }
        constraints = _declared_project_constraints(self.root)
        identity = {"host": host, "tools": tools, "project_constraints": constraints}
        env_id = "env:" + _hash(json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())[:24]
        snapshot = {"schema_version": 1, "environment_id": env_id,
                    "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "host": host, "tools": tools, "project_constraints": constraints,
                    "privacy": {"environment_variables_dumped": False, "absolute_tool_paths_stored": False}}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        _atomic_json(self.state_dir / f"{env_id.replace(':','_')}.json", snapshot)
        _atomic_json(self.latest_path, snapshot)
        return snapshot

    def latest(self) -> dict[str, Any] | None:
        if not self.latest_path.is_file():
            return None
        return json.loads(self.latest_path.read_text(encoding="utf-8"))

    def write_context(self, output: str | Path, snapshot: dict[str, Any] | None = None) -> Path:
        snapshot = snapshot or self.latest()
        if snapshot is None:
            raise ValueError("No environment snapshot exists")
        host = snapshot["host"]
        os_text = host["os"] + (f" ({host['distribution']['name']} {host['distribution']['version']})" if host.get("distribution") else "")
        available = [f"{name} {value['version']}" if value.get("version") else name
                     for name, value in snapshot["tools"].items() if value.get("available")]
        lines = ["# LACA environment profile", "",
                 f"Environment ID: `{snapshot['environment_id']}`",
                 f"Host OS: {os_text}; architecture: {host['architecture']}; shell: {host['shell']}.",
                 f"Python: {host['python']['implementation']} {host['python']['version']}; virtualenv: {host['python']['virtual_environment']}; conda: {host['python']['conda']}.",
                 "Detected tools: " + (", ".join(available) if available else "none from the probe allowlist"),
                 "Project-declared constraints: " + json.dumps(snapshot["project_constraints"], ensure_ascii=False, sort_keys=True),
                 "",
                 "This records the current host and declared project requirements. It does not prove that a build ran successfully or identify its target unless a tool action is recorded.",
                 "Use `python AI/run.py env run -- <command> ...` to record an explicit command, exit code, environment ID, and output-file hashes.", ""]
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def run(self, command: Sequence[str], *, cwd: str = ".", tool: str = "",
            language: str = "", inputs: Sequence[str] = (), outputs: Sequence[str] = (),
            session_id: str = "env-run", guard_loops: bool = False) -> dict[str, Any]:
        if not command:
            raise ValueError("command is required after --")
        workdir = (self.root / cwd).resolve()
        if self.root != workdir and self.root not in workdir.parents:
            raise ValueError("working directory must stay inside the project")
        # Reuse the explicitly captured profile for this project session. Tool
        # probes can time out nondeterministically under load; silently minting
        # a different environment ID between capture() and run() would break
        # provenance. Call capture() explicitly when a refresh is required.
        snapshot = self.latest() or self.capture()
        def project_files(paths: Sequence[str]) -> list[Path]:
            resolved=[]
            for value in paths:
                item=(self.root/value).resolve()
                if self.root != item and self.root not in item.parents:
                    raise ValueError("input/output paths must stay inside the project")
                resolved.append(item)
            return resolved
        input_paths=project_files(inputs)
        output_paths=project_files(outputs)
        def file_state(path: Path) -> dict[str, Any]:
            if not path.is_file(): return {"path":path.relative_to(self.root).as_posix(),"exists":False,"sha256":None,"size_bytes":0}
            data=path.read_bytes()
            return {"path":path.relative_to(self.root).as_posix(),"exists":True,"sha256":_hash(data),"size_bytes":len(data)}
        in_records=[file_state(p) for p in input_paths]
        before=[file_state(p) for p in output_paths]
        sanitized=_redact_arguments(list(command))
        scope_key=workdir.relative_to(self.root).as_posix() or "."
        tool_label=tool or Path(command[0]).name
        from .economizer import TokenEconomizer
        econ = TokenEconomizer(self.root, self.state_dir.parent.joinpath("economizer.sqlite"))
        if guard_loops:
            gate = econ.check_command_allowed(scope_key, sanitized)
            if not gate["allowed"]:
                return {
                    "schema_version": 1,
                    "action_id": "act:" + uuid.uuid4().hex[:20],
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "environment_id": snapshot["environment_id"],
                    "tool": tool_label,
                    "language": language or _language_from_tool(Path(command[0]).name),
                    "command": sanitized,
                    "cwd": scope_key,
                    "inputs": in_records,
                    "outputs_before": before,
                    "outputs_after": before,
                    "stdout": {"sha256": None, "bytes": 0},
                    "stderr": {"sha256": gate.get("error_signature"), "bytes": 0},
                    "exit_code": 75,
                    "error": gate["directive"],
                    "loop_guard": gate,
                    "attribution": "blocked_by_loop_guard",
                }
        stderr_preview = ""
        with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
            try:
                result=subprocess.run(list(command),cwd=workdir,stdout=stdout_file,stderr=stderr_file,check=False)
                stdout_size=stdout_file.tell(); stderr_size=stderr_file.tell()
                stdout_hash=_read_stream(stdout_file); stderr_hash=_read_stream(stderr_file)
                stderr_file.seek(0)
                stderr_preview=stderr_file.read(8192).decode("utf-8", errors="replace")
                stdout_file.seek(0); shutil.copyfileobj(stdout_file, getattr(sys.stdout, "buffer", sys.stdout))
                stderr_file.seek(0); shutil.copyfileobj(stderr_file, getattr(sys.stderr, "buffer", sys.stderr))
                sys.stdout.flush(); sys.stderr.flush()
                exit_code=result.returncode
            except OSError as exc:
                stdout_size=stderr_size=0; stdout_hash=stderr_hash=None; exit_code=127
                error=f"{type(exc).__name__}: {exc}"
                stderr_preview=error
            else:
                error=None
        econ_report = econ.record_execution(
            session_id=session_id,
            scope=scope_key,
            command=sanitized,
            exit_code=exit_code,
            stderr_text=stderr_preview,
            stderr_sha256=stderr_hash,
            tool_name=tool_label,
        )
        after=[file_state(p) for p in output_paths]
        action={"schema_version":1,"action_id":"act:"+uuid.uuid4().hex[:20],
                "timestamp":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),
                "environment_id":snapshot["environment_id"],
                "tool":tool_label,"language":language or _language_from_tool(Path(command[0]).name),
                "command":sanitized,"cwd":scope_key,
                "inputs":in_records,"outputs_before":before,"outputs_after":after,
                "stdout":{"sha256":stdout_hash,"bytes":stdout_size},"stderr":{"sha256":stderr_hash,"bytes":stderr_size},
                "exit_code":exit_code,"error":error,"loop_guard":econ_report["loop_guard"],
                "micro_skill_update":econ_report["micro_skill_update"],"attribution":"declared_files_only"}
        self.actions_path.parent.mkdir(parents=True,exist_ok=True)
        with self.actions_path.open("a",encoding="utf-8") as stream:
            stream.write(json.dumps(action,ensure_ascii=False,separators=(",",":"))+"\n")
        return action


def _read_stream(stream) -> str:
    stream.seek(0); digest=hashlib.sha256()
    for chunk in iter(lambda:stream.read(1024*1024),b""): digest.update(chunk)
    return digest.hexdigest()


def _redact_arguments(args: list[str]) -> list[str]:
    redacted=[]; redact_next=False
    for arg in args:
        arg = " ".join(str(arg).split())[:512]
        if redact_next:
            redacted.append("<redacted>"); redact_next=False; continue
        if SENSITIVE.search(arg):
            if "=" in arg:
                redacted.append(arg.split("=",1)[0]+"=<redacted>")
            else:
                redacted.append(arg); redact_next=True
        else:
            # Keep project paths useful but avoid persisting host-specific absolute paths.
            if Path(arg).is_absolute() or re.fullmatch(r"[A-Za-z]:[\\/].*", arg) or arg.startswith("\\\\"):
                redacted.append("<absolute-path>")
            else:
                redacted.append(ABSOLUTE_PATH.sub("<path>", arg))
    return redacted


def _language_from_tool(name: str) -> str:
    base=name.casefold()
    if base.startswith("python") or base == "pip": return "python"
    if base in {"gcc","g++","clang","clang++","cl","cmake","make","ninja"}: return "c/c++ or native build"
    if base in {"java","javac","gradle","mvn"}: return "java/jvm"
    if base in {"cargo","rustc"}: return "rust"
    if base in {"node","npm"}: return "javascript/typescript"
    if base in {"iverilog","verilator","yosys","gw_sh","gw_sh.exe"}: return "hdl/fpga"
    if base in {"bash","pwsh","powershell"}: return "shell"
    return "unspecified"
