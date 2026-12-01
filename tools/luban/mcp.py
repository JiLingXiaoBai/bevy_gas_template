"""Start the pinned Luban MCP stdio server from the project root."""

import os
from pathlib import Path
import sys

from resolve_dotnet import ROOT, cli, dotnet_command, entry_point, launch, runtime, toolchain_lock


def main():
    lock = toolchain_lock()
    dotnet = runtime(lock)
    # The server launches both tools via dotnet. Its stdout belongs to the MCP protocol.
    env = {
        **os.environ,
        "PATH": os.pathsep.join((str(Path(dotnet).parent), os.environ.get("PATH", ""))),
        "DOTNET_ROLL_FORWARD": lock["dotnet"]["rollForward"],
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "LUBAN_AGENT_DLL": str(entry_point(lock["agent"])),
        "LUBAN_DLL": str(entry_point(lock["luban"])),
    }
    return launch(dotnet_command(dotnet, lock, entry_point(lock["mcp"])), env, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(cli(main))
