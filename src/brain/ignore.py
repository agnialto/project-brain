"""A small gitignore-style matcher, used for .brainignore and for folders that are not git repositories."""
import re
from pathlib import Path


def _translate(pat: str) -> str:
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[" and "]" in pat[i + 1:]:
            j = pat.index("]", i + 1)
            out.append("[" + pat[i + 1:j].replace("\\", "\\\\") + "]")
            i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


class IgnoreRules:
    def __init__(self, lines):
        self.rules = []  # (regex, negated, dir_only)
        for raw in lines:
            line = raw.rstrip("\n").rstrip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            line = line[1:] if negated else line
            dir_only = line.endswith("/")
            body = line.rstrip("/")
            anchored = line.startswith("/") or "/" in body
            regex = ("^" if anchored else "^(?:.*/)?") + _translate(body.lstrip("/")) + "$"
            self.rules.append((re.compile(regex), negated, dir_only))

    @classmethod
    def from_file(cls, path: Path) -> "IgnoreRules":
        try:
            return cls(Path(path).read_text(encoding="utf-8", errors="ignore").splitlines())
        except OSError:
            return cls([])

    def _state(self, rel: str, is_dir: bool) -> bool:
        ignored = False
        for regex, negated, dir_only in self.rules:
            if dir_only and not is_dir:
                continue
            if regex.match(rel):
                ignored = not negated
        return ignored

    def ignored(self, rel: str, is_dir: bool = False) -> bool:
        """True if the path, or any folder above it, is ignored."""
        parts = rel.split("/")
        for i in range(1, len(parts) + 1):
            if self._state("/".join(parts[:i]), is_dir or i < len(parts)):
                return True
        return False
