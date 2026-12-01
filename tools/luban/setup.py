"""Install and verify the locked, framework-dependent Luban release archives."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from urllib.request import urlopen
import zipfile

from resolve_dotnet import CACHE, cache_path, cli, dotnet_command, entry_point, runtime, toolchain_lock
from project_files import exclusive_lock, inspect_tree, require_path


def verify_archive(path, artifact):
    expected = artifact["checksum"]
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, expected["algorithm"].lower()).hexdigest()
    if actual != expected["value"]:
        raise ValueError(f"Checksum mismatch for {path.name}: expected {expected['value']}, got {actual}.")


def download_archive(artifact):
    archive = cache_path(Path("downloads") / artifact["archiveName"])
    archive.parent.mkdir(exist_ok=True)
    if archive.exists():
        verify_archive(archive, artifact)
        return archive

    print(f"Downloading {artifact['archiveName']}...", flush=True)
    with tempfile.TemporaryDirectory(dir=archive.parent) as staging:
        partial = Path(staging) / "download"
        with urlopen(artifact["url"], timeout=240) as source, partial.open("xb") as output:
            shutil.copyfileobj(source, output)
        verify_archive(partial, artifact)
        partial.replace(archive)
    return archive


def unpack(archive, destination, archive_format):
    if archive_format == "zip":
        with zipfile.ZipFile(archive) as package:
            package.extractall(destination)
    elif archive_format == "7z":
        extractor = shutil.which("7zz") or shutil.which("7z") or shutil.which("7za")
        if not extractor:
            raise RuntimeError("Install 7-Zip and put 7zz, 7z, or 7za on PATH.")
        subprocess.run([extractor, "x", str(archive), f"-o{destination}", "-y", "-bso0", "-bsp0"],
                       check=True)
    else:
        raise ValueError(f"Unsupported archive format: {archive_format}")


def install(artifact):
    archive = download_archive(artifact)
    destination = cache_path(artifact["installDirectory"])
    receipt = require_path(destination / ".archive-checksum", CACHE)
    digest = artifact["checksum"]["value"]
    if destination.exists():
        inspect_tree(destination, CACHE)
        if not receipt.is_file() or receipt.read_text(encoding="ascii").strip() != digest:
            raise ValueError(f"Incomplete or mismatched installation at {destination}. Move it aside and retry.")
        entry_point(artifact)
        print(f"Verified cached {artifact['name']}.")
        return

    with tempfile.TemporaryDirectory(prefix="staging-", dir=CACHE) as staging:
        extracted = Path(staging) / "extracted"
        extracted.mkdir()
        unpack(archive, extracted, artifact["format"])
        inspect_tree(extracted, CACHE)
        if not require_path(extracted / artifact["entryPoint"], extracted).is_file():
            raise ValueError(f"Archive does not contain {artifact['entryPoint']}.")
        (extracted / ".archive-checksum").write_text(digest + "\n", encoding="ascii")
        extracted.rename(destination)
    print(f"Installed {artifact['name']}.")


def verify_product_version(artifact):
    data = entry_point(artifact).read_bytes()
    # Managed assemblies carry PE version resources on every host. Each String entry
    # has three WORDs, a UTF-16LE key, DWORD padding, and a null-terminated value.
    key = "ProductVersion\0".encode("utf-16-le")
    offset = data.find(key)
    if offset >= 6:
        size, characters, kind = struct.unpack_from("<HHH", data, offset - 6)
        start = (offset + len(key) + 3) & ~3
        end = start + characters * 2
        if kind == 1 and end <= offset - 6 + size <= len(data):
            version = artifact.get("assemblyVersion", artifact["version"])
            if data[start:end] == f"{version}+{artifact['sourceCommit']}\0".encode("utf-16-le"):
                return
    raise ValueError(f"{artifact['name']} DLL product version does not match the toolchain lock.")


def verify_tools(dotnet, lock):
    env = {**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1"}
    luban = lock["luban"]
    probe = subprocess.run(dotnet_command(dotnet, lock, entry_point(luban), "--version"),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    version = probe.stdout.decode("utf-8", errors="replace").strip()
    # Luban 5.0.0 uses exit code 1 for informational requests.
    if probe.returncode not in (0, 1) or version != f"Luban {luban['version']}+{luban['sourceCommit']}":
        raise ValueError(f"Luban version check failed (exit {probe.returncode}): {version}")

    verify_product_version(lock["agent"])
    verify_product_version(lock["mcp"])
    probe = subprocess.run(dotnet_command(dotnet, lock, entry_point(lock["agent"]), "capabilities"),
                           stdout=subprocess.PIPE, check=True, env=env)
    capabilities = json.loads(probe.stdout)
    result = capabilities.get("result", {})
    modes = {"capabilities", "list-tables", "describe", "schema", "validate"}
    if (capabilities.get("ok") is not True or capabilities.get("exitCode") != 0
            or capabilities.get("command") != "capabilities" or result.get("tool") != "Luban.Agent"
            or not modes.issubset(result.get("modes", []))):
        raise ValueError("Luban.Agent returned unexpected capabilities.")


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    lock = toolchain_lock()
    dotnet = runtime(lock)
    print(f"Using {dotnet} (roll-forward {lock['dotnet']['rollForward']}).")
    cache_path(".").mkdir(exist_ok=True)
    with exclusive_lock(cache_path(".setup.lock")):
        for component in ("luban", "agent", "mcp"):
            install(lock[component])
        verify_tools(dotnet, lock)
    print("Luban, Luban.Agent and Luban.Mcp are ready.")
    return 0


if __name__ == "__main__":
    sys.exit(cli(main))
