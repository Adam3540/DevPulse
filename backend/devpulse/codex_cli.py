import asyncio
import json
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from .domain import Problem


class CodexCLI:
    def __init__(self, executable: str):
        self.executable = shutil.which(executable)

    async def run(self, instructions: str, packet: str, schema: dict) -> str:
        if not self.executable:
            raise Problem(503, "codex_missing", "Set CODEX_EXECUTABLE to the Codex CLI path.")

        prompt = (
            f"{instructions}\nUse only the supplied evidence. Do not use tools.\n"
            f"Evidence:\n{packet}"
        )
        env = os.environ.copy()
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "GITHUB_TOKEN", "GH_TOKEN"):
            env.pop(key, None)
        with TemporaryDirectory(prefix="devpulse-codex-") as directory:
            schema_path = Path(directory, "schema.json")
            output_path = Path(directory, "result.json")
            schema_path.write_text(json.dumps(schema), encoding="utf-8")
            try:
                process = await asyncio.create_subprocess_exec(
                    self.executable,
                    "-c", 'approval_policy="never"',
                    "exec", "--sandbox", "read-only", "--skip-git-repo-check",
                    "--ephemeral", "--ignore-user-config",
                    "--output-schema", str(schema_path),
                    "--output-last-message", str(output_path), "-",
                    cwd=directory,
                    env=env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            except (OSError, NotImplementedError) as exc:
                raise Problem(503, "codex_unavailable", "Could not start the local Codex CLI.") from exc
            try:
                await process.communicate(prompt.encode("utf-8"))
            finally:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()
            if process.returncode:
                raise Problem(502, "codex_failed", "Codex failed. Check your local Codex login and CLI version.")
            return output_path.read_text(encoding="utf-8") if output_path.exists() else ""
