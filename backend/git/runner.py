from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import shutil
import subprocess
from typing import Sequence

from backend.core.cancel import cancel_scope as _cancel_scope  # noqa: F401 (re-exported for the web layer)
from backend.core.cancel import current_token as _current_token
from backend.core.cancel import register as _register
from backend.core.cancel import unregister as _unregister


class GitError(RuntimeError):
    def __init__(self, message: str, *, argv: Sequence[str] | None = None, code: int | None = None, stderr: str = ""):
        super().__init__(message)
        self.argv = list(argv or [])
        self.code = code
        self.stderr = stderr


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


class GitRunner:
    def __init__(self, executable: str | None = None):
        self.executable = executable or shutil.which("git") or "git"

    def run(self, cwd: Path, args: Sequence[str], *, timeout: float = 60.0, check: bool = True, stdin: str | None = None) -> CommandResult:
        argv = [self.executable, *[str(x) for x in args]]
        token = _current_token()
        if token:
            return self._run_cancellable(argv, cwd, timeout=timeout, check=check, stdin=stdin, token=token)
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd),
                input=stdin,
                # Git always speaks UTF-8 to a pipe. Without an explicit encoding
                # Python decodes with the system ANSI codepage under strict error
                # handling, so a non-ASCII commit message, author name or filename
                # in `git log` output raised UnicodeDecodeError and surfaced to the
                # user as "internal error: UnicodeDecodeError".
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            # subprocess.run kills only git.exe; a spawned git-lfs, ssh or
            # credential-helper child can outlive it, so say plainly what timed
            # out instead of leaking a bare exception name to the UI.
            raise GitError(
                f"This git command took longer than {int(timeout)} seconds and was stopped: "
                f"git {' '.join(str(a) for a in args[:4])}",
                argv=argv,
                stderr=str(exc.stderr or ""),
            ) from exc
        except FileNotFoundError as exc:
            raise GitError(
                "Git is not installed, or `git` is not on this system's PATH. "
                "Install Git for Windows (https://git-scm.com/download/win) and reopen the app.",
                argv=argv,
            ) from exc
        except OSError as exc:
            # WinError 206: a single argv element exceeded the Windows
            # 32767-character command-line limit.
            if getattr(exc, "winerror", None) == 206:
                raise GitError(
                    "This command was too long for Windows to pass to git. "
                    "Shorten the text and try again.",
                    argv=argv,
                ) from exc
            raise
        result = CommandResult(tuple(argv), proc.returncode, proc.stdout, proc.stderr)
        if check and proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "git command failed").strip()
            raise GitError(msg, argv=argv, code=proc.returncode, stderr=proc.stderr)
        return result

    def _run_cancellable(self, argv: list[str], cwd: Path, *, timeout: float, check: bool,
                         stdin: str | None, token: str) -> CommandResult:
        """Same contract as run(), but the process can be killed mid-flight.

        A cancel request that arrives while git is running terminates the
        process; the wait below then ends with a nonzero code and the usual
        GitError path, so callers need no new handling. The only new outcome
        the UI must distinguish is "we stopped it ourselves", reported through
        the return code -9/1 plus the cancelled flag the web layer sets.
        """
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd),
                stdin=subprocess.PIPE if stdin is not None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError as exc:
            raise GitError(
                "Git is not installed, or `git` is not on this system's PATH. "
                "Install Git for Windows (https://git-scm.com/download/win) and reopen the app.",
                argv=argv,
            ) from exc
        except OSError as exc:
            if getattr(exc, "winerror", None) == 206:
                raise GitError(
                    "This command was too long for Windows to pass to git. "
                    "Shorten the text and try again.",
                    argv=argv,
                ) from exc
            raise
        _register(token, proc)
        try:
            try:
                stdout, stderr = proc.communicate(input=stdin, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                proc.kill()
                try:
                    stdout, stderr = proc.communicate(timeout=5.0)
                except subprocess.TimeoutExpired:
                    stdout, stderr = "", str(exc.stderr or "")
                raise GitError(
                    f"This git command took longer than {int(timeout)} seconds and was stopped: "
                    f"git {' '.join(str(a) for a in argv[1:5])}",
                    argv=argv,
                    stderr=str(stderr or ""),
                ) from exc
        finally:
            _unregister(token)
        result = CommandResult(tuple(argv), proc.returncode, stdout or "", stderr or "")
        if check and proc.returncode != 0:
            # -9/SIGKILL (or 1 after TerminateProcess on Windows) with no other
            # explanation most likely means /api/cancel got there first.
            msg = (result.stderr or result.stdout or "git command failed").strip()
            raise GitError(msg, argv=argv, code=proc.returncode, stderr=result.stderr)
        return result
