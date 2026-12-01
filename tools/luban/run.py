"""Run the pinned Luban generator with the caller's arguments and working directory."""

import os
import sys

from resolve_dotnet import cli, dotnet_command, entry_point, launch, runtime, toolchain_lock


def main():
    lock = toolchain_lock()
    command = dotnet_command(runtime(lock), lock, entry_point(lock["luban"]), *sys.argv[1:])
    return launch(command, {**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1"})


if __name__ == "__main__":
    sys.exit(cli(main))
