"""Revision ids: the shared cases in shared/revision_vectors.json must give the same payload, hash and id here as on
the cloud board (cloud/test/revision.test.ts), so the same result has the same id on both boards."""
import json
from pathlib import Path

import pytest

from board.revision import (REVISION_RE, FileRef, content_of, normalize_text, revision_hash, revision_id,
                            revision_payload, version_of)

CASES = json.loads((Path(__file__).resolve().parent.parent / "shared" / "revision_vectors.json")
                   .read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_revision_ids_match_the_shared_cases(case):
    files = [FileRef(**f) for f in case["files"]]
    assert revision_payload(case["text"], files) == case["payload"]
    assert revision_hash(case["text"], files) == case["hash"]
    assert revision_id(case["version"], revision_hash(case["text"], files)) == case["id"]


def test_only_spaces_tabs_and_line_breaks_are_trimmed_and_windows_line_endings_become_newlines():
    assert normalize_text(" \r\nA\r\nB\t\n") == "A\nB"
    assert normalize_text("\u00a0A") == "\u00a0A"


def test_the_version_number_and_the_content_part_read_back():
    rid = revision_id(4, "0123456789abcdef")
    assert rid == "v4-0123456789ab"
    assert version_of(rid) == 4 and content_of(rid) == "0123456789ab"
    assert REVISION_RE.search(f"Checked: {rid} (keep it)").group(0) == rid
