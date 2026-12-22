"""Revision ids: each version of a result gets "v3-1a2b3c4d5e6f", its version number in the task plus a short hash
of its text and the files it covers. The cloud board computes the same id in cloud/src/revision.ts; the shared test
cases in shared/revision_vectors.json keep the two the same. Change both together."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass

TAG = "rk-rev-1"
REVISION_RE = re.compile(r"\bv(\d+)-([0-9a-f]{12})\b")


@dataclass(frozen=True)
class FileRef:
    """One file a result version covers: the file's key (its name in lower case), name, version and content hash."""

    key: str
    name: str
    version: int
    sha256: str

    def as_dict(self) -> dict:
        return asdict(self)


def sha256_hex(data: str | bytes) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def normalize_text(text: str) -> str:
    """The result text as it is hashed: line endings as \\n, and spaces, tabs and line breaks trimmed from both ends."""
    return re.sub(r"^[ \t\n]+|[ \t\n]+$", "", text.replace("\r\n", "\n").replace("\r", "\n"))


def _field(s: str) -> str:
    """Each field is its length in UTF-8 bytes, a colon, the field and a line break, so no two inputs read the same."""
    return f"{len(s.encode('utf-8'))}:{s}\n"


def revision_payload(text: str, files: list[FileRef]) -> str:
    """The exact text that is hashed (exported for the shared test cases)."""
    ordered = sorted(files, key=lambda f: (f.key, f.version))
    return (f"{TAG}\n" + _field(normalize_text(text))
            + "".join(_field(f.key) + _field(f.name) + _field(str(f.version)) + _field(f.sha256) for f in ordered))


def revision_hash(text: str, files: list[FileRef]) -> str:
    return sha256_hex(revision_payload(text, files))


def revision_id(version: int, hash_: str) -> str:
    return f"v{version}-{hash_[:12]}"


def version_of(rev: str) -> int:
    """The version number in a revision id ("v3-..." gives 3)."""
    m = REVISION_RE.search(rev or "")
    return int(m.group(1)) if m else 0


def content_of(rev: str) -> str:
    """The content part of a revision id: two versions with the same one have the same text and files."""
    m = REVISION_RE.search(rev or "")
    return m.group(2) if m else ""


def short_rev(rev: str) -> str:
    """"v3" for texts."""
    return f"v{version_of(rev)}" if version_of(rev) else rev
