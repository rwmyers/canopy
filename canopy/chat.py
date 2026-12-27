"""The chat box: runs the user's own CLI once per message, and hands it canopy's tools."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from .scan import ScanError, write

# {mcp_config} and {session} are filled in. So is {message}. Without it, the message goes to
# the CLI's standard input, which also works for messages that start with a dash.
COMMAND = ["claude", "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
           "--mcp-config", "{mcp_config}", "--allowedTools", "mcp__canopy__*", "--setting-sources", "user"]
RESUME = ["--resume", "{session}"]
LONGEST = 600  # seconds


def settings_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "canopy" / "settings.json"


def settings() -> dict:
    """The user's settings. They're kept apart from any target, because a target may come from
    somewhere else, and this says which program to run."""
    out = {"on": True, "command": COMMAND, "resume": RESUME}
    path = settings_file()
    if path.exists():
        try:
            given = json.loads(path.read_text(encoding="utf-8"))["chat"]
            out |= {k: given[k] for k in out if k in given}
            lists = out["command"], out["resume"]
            if not isinstance(out["on"], bool) or not out["command"] or not all(
                    isinstance(words, list) and all(isinstance(w, str) for w in words) for words in lists):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise ScanError(f"canopy can't read the chat settings in {path}. `canopy cli --default` puts the default back.") from None
    return out


def save_settings(change: dict) -> None:
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, json.dumps({"chat": change}, indent=2, ensure_ascii=False) + "\n")


@dataclass
class Talk:
    """One conversation. The CLI runs in `work`, which stays empty, and keeps its session there."""
    home: Path
    session: str | None = None

    @property
    def work(self) -> Path:
        return self.home / "work"

    @property
    def proposals(self) -> Path:
        return self.home / "proposals.jsonl"


class ChatError(Exception):
    pass


class Chat:
    def __init__(self, target: Path):
        self.target = target
        self.home = tempfile.TemporaryDirectory(prefix="canopy-chat-")
        self.talks: dict[str, Talk] = {}
        self.busy = threading.Lock()
        self.running: subprocess.Popen | None = None
        self.stopped = False

    def state(self) -> dict:
        try:
            now = settings()
        except ScanError as error:
            return {"on": False, "problem": str(error)}
        return {"on": now["on"], "cli": Path(now["command"][0]).name, "command": now["command"],
                "found": shutil.which(now["command"][0]) is not None}

    def ask(self, message: str, talk_id: str | None) -> dict:
        if not self.busy.acquire(blocking=False):
            raise ChatError("The CLI is still answering the last message.")
        try:
            return self.run(message, talk_id)
        finally:
            self.running = None
            self.busy.release()

    def start(self) -> str:
        talk_id = secrets.token_urlsafe(12)
        talk = self.talks[talk_id] = Talk(Path(self.home.name) / f"talk-{len(self.talks) + 1}")
        talk.work.mkdir(parents=True)
        # -P: never import from the folder the CLI happens to run in
        args = ["-P", "-m", "canopy", "mcp", str(self.target), "--proposals", str(talk.proposals)]
        (talk.home / "mcp.json").write_text(json.dumps(
            {"mcpServers": {"canopy": {"type": "stdio", "command": sys.executable, "args": args}}}), encoding="utf-8")
        return talk_id

    def run(self, message: str, talk_id: str | None) -> dict:
        now = settings()
        if not now["on"]:
            raise ChatError("Chat is off. `canopy cli --on` turns it on.")
        if talk_id not in self.talks:
            talk_id = self.start()
        talk = self.talks[talk_id]
        talk.proposals.write_text("")
        command = now["command"] + (now["resume"] if talk.session else [])
        fill = {"{message}": message, "{mcp_config}": str(talk.home / "mcp.json"), "{session}": talk.session or ""}
        typed = "{message}" not in command
        # Only whole arguments are filled in, so a message can't become anything but one argument
        command = [fill.get(word, word) for word in command]
        self.stopped = False
        try:
            self.running = subprocess.Popen(command, cwd=talk.work, text=True, encoding="utf-8", errors="replace", start_new_session=True,
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as error:
            raise ChatError(f"canopy couldn't run {command[0]}: {error.strerror}. `canopy cli` shows the command.") from None
        try:
            out, err = self.running.communicate(message if typed else "", timeout=LONGEST)
        except subprocess.TimeoutExpired:
            self.stop()
            self.running.communicate()
            raise ChatError(f"The CLI took more than {LONGEST // 60} minutes, so canopy stopped it.") from None
        if self.stopped:
            raise ChatError("Stopped.")
        answer, session, failed = self.read(out)
        if self.running.returncode or failed:
            said = (answer or err or out).strip()[-1500:]
            raise ChatError(f"{Path(command[0]).name} failed" + (f": {said}" if said else f" with code {self.running.returncode}."))
        talk.session = session or talk.session
        proposals = [json.loads(row) for row in talk.proposals.read_text(encoding="utf-8").splitlines()]
        return {"talk": talk_id, "answer": answer.strip(), "proposals": proposals}

    @staticmethod
    def read(out: str) -> tuple[str, str | None, bool]:
        """The answer, from JSON like Claude Code's or else from plain text."""
        try:
            value = json.loads(out)
            if isinstance(value, dict) and isinstance(value.get("result"), str):
                session = value.get("session_id")
                return value["result"], session if isinstance(session, str) else None, bool(value.get("is_error"))
        except ValueError:
            pass
        return out, None, False

    def stop(self) -> None:
        """Stops the CLI and whatever it started, such as canopy's own tool server."""
        running = self.running
        if running and running.poll() is None:
            self.stopped = True
            try:
                os.killpg(running.pid, signal.SIGTERM)
                running.wait(3)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(running.pid, signal.SIGKILL)

    def close(self) -> None:
        self.stop()
        self.home.cleanup()
