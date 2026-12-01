"""Resolve the project's host .NET runtime and launch its pinned Luban tools."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

TOOLS = Path(__file__).absolute().parent
ROOT = TOOLS.parent.parent
CACHE = TOOLS / ".cache"

sys.path.insert(0, str(TOOLS.parent))
from project_files import require_path


def toolchain_lock():
    lock = json.loads((TOOLS / "toolchain.lock.json").read_text(encoding="utf-8"))
    if lock["dotnet"]["source"] != "system":
        raise ValueError("This toolchain requires a system-provided dotnet runtime.")
    return lock


def resolve_dotnet(minimum_version, framework):
    executable = shutil.which("dotnet")
    if not executable:
        raise RuntimeError(f"Install {framework} {minimum_version} or later and add dotnet to PATH.")

    dotnet = os.path.abspath(executable)
    listing = subprocess.run([dotnet, "--list-runtimes"], check=True, stdout=subprocess.PIPE)
    minimum = tuple(map(int, minimum_version.split(".")))
    pattern = re.compile(rf"^{re.escape(framework)}\s+(\d+\.\d+\.\d+)\s+\[")
    for line in listing.stdout.decode("utf-8", errors="replace").splitlines():
        match = pattern.match(line)
        if match and tuple(map(int, match[1].split("."))) >= minimum:
            return dotnet
    raise RuntimeError(f"{framework} {minimum_version} or later is missing for {dotnet}.")


def cache_path(relative):
    require_path(CACHE, ROOT)
    return require_path(CACHE / relative, CACHE)


def entry_point(artifact):
    entry = cache_path(Path(artifact["installDirectory"]) / artifact["entryPoint"])
    if not entry.is_file():
        raise RuntimeError(f"{artifact['name']} is missing. Run tools/luban/setup.py first.")
    return entry


def runtime(lock):
    settings = lock["dotnet"]
    return resolve_dotnet(settings["minimumVersion"], settings["framework"])


def dotnet_command(dotnet, lock, entry, *arguments):
    return [dotnet, "exec", "--roll-forward", lock["dotnet"]["rollForward"], str(entry), *arguments]


def launch(command, env, cwd=None):
    # On Unix a stdio server should receive termination signals directly from its client.
    if os.name == "posix":
        if cwd is not None:
            os.chdir(cwd)
        os.execve(command[0], command, env)
    return subprocess.run(command, env=env, cwd=cwd).returncode


def cli(main):
    try:
        return main()
    except subprocess.CalledProcessError as error:
        print(error, file=sys.stderr)
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except (OSError, RuntimeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


def main():
    settings = toolchain_lock()["dotnet"]
    parser = argparse.ArgumentParser(description="Print the path to a compatible dotnet host.")
    parser.add_argument("--minimum-version", default=settings["minimumVersion"])
    parser.add_argument("--framework", default=settings["framework"])
    args = parser.parse_args()
    print(resolve_dotnet(args.minimum_version, args.framework))
    return 0


if __name__ == "__main__":
    sys.exit(cli(main))
