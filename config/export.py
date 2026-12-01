"""Generate, compile, validate and publish the project's Luban configuration."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from project_files import exclusive_lock, inspect_tree, require_path, tree_files


class RollbackError(RuntimeError):
    """Publication failed and some backups still need manual recovery."""


def fingerprint(tree):
    result = {}
    for path in tree_files(tree, ROOT):
        with path.open("rb") as source:
            result[path.relative_to(tree).as_posix()] = hashlib.file_digest(source, "sha256").digest()
    return result


def verify(tree, expected):
    actual = fingerprint(tree)
    for name in sorted(actual.keys() | expected.keys()):
        if actual.get(name) != expected.get(name):
            raise RuntimeError(f"Export file missing, unexpected or changed: {tree / name}")


def move_directory(source, destination, roots):
    for path in (source, destination):
        require_path(path, ROOT)
        if not any(path.is_relative_to(root) for root in roots):
            raise RuntimeError(f"Directory move outside export locations: {path}")
    inspect_tree(source, ROOT)
    if destination.exists():
        raise FileExistsError(f"Move destination already exists: {destination}")
    source.rename(destination)


def publish(stage, outputs):
    """Back up both old directories and undo all completed moves on failure."""
    backups = stage / "previous"
    backups.mkdir()
    roots = [stage] + [live for _, live in outputs]
    expected = []
    for candidate, live in outputs:
        require_path(candidate, stage)
        require_path(live, ROOT)
        if live.exists():
            inspect_tree(live, ROOT)
        expected.append(fingerprint(candidate))

    try:
        for _, live in outputs:
            if live.exists():
                move_directory(live, backups / live.name, roots)
        for candidate, live in outputs:
            move_directory(candidate, live, roots)
        for (_, live), contents in zip(outputs, expected):
            verify(live, contents)
    except BaseException as failure:
        # A signal may arrive after rename succeeds, before Python records the move.
        # The locked filesystem state tells us which atomic moves actually completed.
        errors = []
        for candidate, live in reversed(outputs):
            try:
                if not candidate.exists():
                    move_directory(live, candidate, roots)
            except BaseException as error:
                errors.append(f"{type(error).__name__}: {error}")
        for _, live in reversed(outputs):
            backup = backups / live.name
            try:
                if backup.exists():
                    move_directory(backup, live, roots)
            except BaseException as error:
                errors.append(f"{type(error).__name__}: {error}")
        if errors:
            raise RollbackError(
                f"{failure}\nAutomatic rollback needs attention. Backups retained in {backups}\n"
                + "\n".join(errors)
            ) from failure
        raise


def run(arguments, cwd, *, capture=False):
    try:
        result = subprocess.run(
            arguments, cwd=cwd, check=True, stdout=subprocess.PIPE if capture else None,
        )
    except subprocess.CalledProcessError as error:
        if error.stdout:
            sys.stderr.buffer.write(error.stdout)
        raise
    if capture:
        return result.stdout.decode("utf-8")


def stage_project(stage, code, project):
    """Compile the candidate against the same sources and local GAS dependency."""
    inspect_tree(code, ROOT)
    require_path(project, stage).mkdir()
    candidate = project / "config/generated"
    shutil.copytree(code / "cfg/src", candidate)
    if (candidate / "mod.rs").exists():
        raise FileExistsError("Generator unexpectedly produced both lib.rs and mod.rs")
    entry = candidate / "lib.rs"
    if not entry.is_file():
        raise FileNotFoundError("Generator did not produce the root Rust module")
    entry.rename(candidate / "mod.rs")

    for name in ("Cargo.toml", "Cargo.lock"):
        source = require_path(ROOT / name, ROOT)
        if not source.is_file():
            raise FileNotFoundError(f"Required export file is missing: {source}")
        shutil.copyfile(source, project / name)
    for name in ("src", "tests", "examples"):
        source = require_path(ROOT / name, ROOT)
        if name != "src" and not source.exists():
            continue
        inspect_tree(source, ROOT)
        shutil.copytree(source, project / name)

    manifest = require_path(project / "Cargo.toml", stage)
    metadata = json.loads(run([
        "cargo", "metadata", "--manifest-path", ROOT / "Cargo.toml", "--no-deps",
        "--format-version", "1", "--offline", "--locked",
    ], ROOT, capture=True))
    packages = [p for p in metadata["packages"] if Path(p["manifest_path"]) == ROOT / "Cargo.toml"]
    if len(packages) != 1:
        raise RuntimeError("Cargo must report exactly one game package")
    dependencies = packages[0]["dependencies"]
    gas = [d for d in dependencies if d["name"] == "bevy_gas"]
    if len(gas) != 1 or any(d.get("path") and d["name"] != "bevy_gas" for d in dependencies):
        raise RuntimeError("Expected a single bevy_gas dependency and no other local path dependencies")
    if gas[0].get("path"):
        dependency = Path(gas[0]["path"])
        if not (dependency / "Cargo.toml").is_file():
            raise FileNotFoundError(f"Local bevy_gas manifest is missing: {dependency}")
        pattern = r'''(?m)^([ \t]*bevy_gas[ \t]*=[ \t]*\{[ \t]*path[ \t]*=[ \t]*)(?:"[^"\n]*"|'[^'\n]*')([^\n]*\}[ \t]*)$'''
        content, count = re.subn(
            pattern, lambda match: match[1] + json.dumps(dependency.as_posix(), ensure_ascii=False) + match[2],
            manifest.read_text(encoding="utf-8"),
        )
        if count != 1:
            raise RuntimeError("Expected one inline bevy_gas dependency with path as its first field")
        manifest.write_text(content, encoding="utf-8")
    return candidate


def generate(stage):
    runner = require_path(ROOT / "tools/luban/run.py", ROOT)
    config = require_path(ROOT / "config/luban.conf", ROOT)
    templates = ROOT / "config/templates"
    inspect_tree(ROOT / "config", ROOT)
    for required in (runner, config, require_path(ROOT / "Cargo.lock", ROOT)):
        if not required.is_file():
            raise FileNotFoundError(f"Required export file is missing: {required}")
    if not templates.is_dir():
        raise FileNotFoundError(f"Missing Luban templates: {templates}")
    assets = require_path(ROOT / "assets", ROOT)
    assets.mkdir(exist_ok=True)
    generated = require_path(ROOT / "config/generated", ROOT)
    published = require_path(assets / "config", ROOT)
    if published.exists():
        inspect_tree(published, ROOT)
    target = require_path(ROOT / "target/config-export", ROOT)

    raw_code = stage / "luban-code"
    data = stage / "data"
    project = stage / "validation"
    print("Generating configuration in an isolated staging directory...", flush=True)
    run([
        sys.executable, runner, "--conf", config, "-t", "all", "-c", "rust-bin", "-d", "bin",
        "--strict", "--customTemplateDir", templates, "-x", f"outputCodeDir={raw_code}",
        "-x", f"outputDataDir={data}",
    ], ROOT)
    inspect_tree(data, ROOT)
    code = stage_project(stage, raw_code, project)

    print("Formatting and compiling the candidate configuration...", flush=True)
    manifest = project / "Cargo.toml"
    run(["cargo", "fmt", "--manifest-path", manifest], project)
    build = run([
        "cargo", "build", "--manifest-path", manifest, "--no-default-features", "--features",
        "config-validation", "--bin", "gas-config",
        "--offline", "--locked", "--target-dir", target, "--message-format=json-render-diagnostics",
    ], project, capture=True)
    executables = []
    for line in build.splitlines():
        message = json.loads(line)
        if (message["reason"] == "compiler-artifact" and message["target"]["name"] == "gas-config"
                and message.get("executable")):
            executables.append(require_path(Path(message["executable"]), target))
    if len(executables) != 1:
        raise RuntimeError("Cargo must report exactly one configuration validator executable")
    executable = executables[0]
    validator_dir = require_path(stage / "validator", stage)
    validator_dir.mkdir()
    validator = validator_dir / executable.name
    shutil.copy2(executable, validator)

    print("Writing the manifest and validating binary tables and GAS definitions...", flush=True)
    run([validator, "write-manifest", data], project)
    if not require_path(data / "manifest.json", stage).is_file():
        raise FileNotFoundError("The validator did not produce manifest.json")
    run([validator, "validate-config", data], project)

    # Match the template's ordinary checkout on each platform.
    for path in code.glob("*.rs"):
        require_path(path, stage)
        original = path.read_bytes()
        native = original.replace(b"\r\n", b"\n").replace(b"\n", os.linesep.encode("ascii"))
        if native != original:
            path.write_bytes(native)
    publish(stage, [(code, generated), (data, published)])
    print(f"Configuration export completed: {generated} and {published}")


def export():
    cache = require_path(ROOT / "tools/luban/.cache/export", ROOT)
    cache.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(cache / ".lock"):
        stage = require_path(cache / uuid4().hex, cache)
        stage.mkdir()
        preserve = False
        try:
            generate(stage)
        except RollbackError:
            preserve = True
            raise
        finally:
            if not preserve:
                try:
                    require_path(stage, cache)
                    inspect_tree(stage, ROOT)
                    shutil.rmtree(stage)
                except (OSError, RuntimeError, ValueError) as error:
                    print(f"Could not remove export staging directory {stage}: {error}", file=sys.stderr)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        export()
    except subprocess.CalledProcessError as error:
        print(error, file=sys.stderr)
        return error.returncode if error.returncode >= 0 else 128 - error.returncode
    except (OSError, RuntimeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
