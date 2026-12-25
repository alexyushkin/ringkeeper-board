"""A practice run of a whole project, about a minute long: one lead, two workers side by side, a question that goes to the
user, an approval, a test that fails, and a second round that fixes it. A test board, a made-up project in two folders,
the real worker and runner programs, and a stand-in for Claude Code. Nothing real is touched and no usage is spent.

What the lead tests is real: it takes the export that was published and the demo page, and looks whether the page's
Download link leads to a file that is there.

    uv run python scripts/round_practice.py          the whole run, then the throwaway board stays open to look at
    uv run python scripts/round_practice.py --close  the same, and closes by itself
    BOARD_URL and BOARD_PASSWORD point it at another local test board (`wrangler dev` in cloud/). Local addresses only."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runner_practice import Project
from worker_practice import local_board

PUBLISH = "git push origin HEAD:refs/heads/main"


def task(what: str, who: str, criteria: str, waits: str = "none") -> str:
    return f"## Task\n{what}\n\n## Acceptance criteria\n- {criteria}\n\n## For\n{who}\n\n## Waits for\n- {waits}\n"


FIRST = "\n".join([
    task("Write the menu export: a file with every item and its price. Commit it, and ask for the approval to publish it.",
         "Export", "every item has a price, and the file is published"),
    task("Build the demo page, with a Download link to the published export.", "Demo site", "the page has a Download link")])
QUESTION = ("## Question\nShould the prices in the export have cents?\n\n## Why it matters\nThe spreadsheet the bakery uses "
            "reads one of the two. I would write cents.\n")
PASS_ON = ("## Answers\ntask 1, question 1\n\n## Pass to the user\nThe brief doesn't say. I would suggest cents.\n")
WRITTEN = "## Result\nThe export is written with cents and committed.\n\n## Needs approval\n- publish export\n"
PUBLISHED = "## Result\nThe export is published, as the board says.\n\n## Needs approval\n- none\n"
PAGE = "## Result\nThe demo page is ready, with a Download link.\n\n## Needs approval\n- none\n"
FIXED = "## Result\nThe Download link now leads to the published file.\n\n## Needs approval\n- none\n"


class Rounds(Project):
    seat = "Export"

    def setup(self) -> None:
        """Two workers, brought in before the session joins its project: after that only the user changes its seats."""
        super().setup()
        added = self.lead("add_seat", debate_id=self.id, handle=self.handle, app="claude", label="Demo site",
                          job="build the demo page", users_words="Bring in a second Claude Code for the demo site: build the "
                          "demo page.")
        assert "Demo site" in added, added
        self.seats = [k for k in dict.fromkeys(re.findall(rf"/d/{self.id}/seat/([^/\"]+)/worker\"", self.page(f"/d/{self.id}")))]

    def prepare(self) -> None:
        super().prepare()
        self.demo = self.tmp / "demo-site"
        self.demo.mkdir()
        made = self.page(f"/d/{self.id}/seat/{self.seats[-1]}/worker", {})
        self.demo_key = re.search(r"rbw_[0-9a-f]{64}", made).group(0)
        one = json.loads((self.home / "worker.json").read_text("utf-8")) | {"name": "Export"}
        two = one | {"key": self.demo_key, "folder": str(self.demo), "commands": [], "name": "Demo site"}
        (self.home / "worker.json").write_text(json.dumps({"seats": [one, two], "at_once": 2}), "utf-8")
        runner = json.loads((self.runner_home / "runner.json").read_text("utf-8"))
        runner["projects"][0]["commands"] = {"publish export": PUBLISH}
        (self.runner_home / "runner.json").write_text(json.dumps(runner), "utf-8")
        # The export folder starts without the export: the worker writes and commits it.
        self.git("rm", "-q", "spring.md")
        self.git("commit", "-q", "-m", "Start")

    def plan(self, folder: Path, *actions: dict) -> None:
        (self.cc / f"script-{folder.name}.json").write_text(json.dumps(actions), "utf-8")

    def turn(self) -> str:
        return self.lead("wait_for_turn", debate_id=self.id, handle=self.handle)

    def post(self, text: str) -> str:
        said = self.lead("post_turn", debate_id=self.id, content=text, handle=self.handle)
        assert said.startswith("Posted"), said
        return said

    def next_turn(self, what: str, words: str, seconds: int = 60) -> str:
        got: list[str] = []

        def there() -> bool:
            got.append(self.turn())
            return words in got[-1]

        self.wait(what, there, seconds)
        return got[-1]

    def accept(self, turn: str) -> str:
        rev = re.search(r"## Reviewed\n(v\d+-[0-9a-f]+)", turn).group(1)
        return self.post(f"## Reviewed\n{rev}\n\n## Verdict\naccept\n\n## Notes\nChecked against the criteria.\n")

    def broken(self) -> list[str]:
        """The lead's own test: does the Download link lead to something that was published?"""
        there = subprocess.run(["git", "-C", str(self.remote), "ls-tree", "--name-only", "main"], capture_output=True,
                               text=True, check=True).stdout.split()
        link = re.search(r'href="([^"]+)"', (self.demo / "index.html").read_text("utf-8")).group(1)
        return [] if link in there else [f"The Download link opens {link}, and there is no such file. Published: "
                                         f"{', '.join(there)}."]

    def tested(self, failed: list[str], more: str = "") -> str:
        return self.post("## Tested\n- Opened the demo page and followed the Download link to the published files.\n\n"
                         "## Failed\n" + ("\n".join(f"- {x}" for x in failed) or "none")
                         + f"\n\n## Not tested\nnone\n\n{more}")

    def count(self, seat: str) -> int:
        return self.said().count(f"{seat}: The answer is on the board.")

    def go(self) -> None:
        print("\n1. The lead gives out two tasks. Two workers start side by side.")
        self.plan(self.folder, {"do": "ok", "seconds": 4, "text": QUESTION})
        self.plan(self.demo, {"do": "ok", "seconds": 4, "write": {"index.html": '<a href="menu.csv">Download</a>\n'},
                              "text": PAGE})
        self.turn()
        said = self.post(FIRST)
        assert "Task 1, for Export: started." in said and "Task 2, for Demo site: started." in said, said
        self.start_runner()
        self.start()
        self.wait("both are at work at the same moment", lambda: len(list((self.cc / "sessions").glob("*.busy"))) == 2)
        print("2. The export worker has a question. The brief has no answer, so it goes to the user.")
        self.wait("the question and the demo page are on the board", lambda: self.count("Export") == self.count("Demo site") == 1)
        seen = ""
        for _ in range(2):  # the question and the finished page, in whichever order they came
            turn = self.turn()
            if "## Answers\ntask 1, question 1" in turn:
                assert "have cents?" in turn
                self.post(PASS_ON)
                seen += "q"
            else:
                self.accept(turn)
                seen += "r"
        assert sorted(seen) == ["q", "r"], seen
        page = self.page(f"/d/{self.id}")
        assert "Export has a question for you" in page and not self.waiting()
        print("  ok  only the export waits; the demo page was accepted meanwhile")
        (self.folder / "export.csv").write_text("Croissant,3.50\nScone,3.00\n", "utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Menu export")
        ready = self.git("rev-parse", "HEAD")
        self.plan(self.folder, {"do": "ok", "text": WRITTEN}, {"do": "ok", "text": PUBLISHED})
        self.page(f"/d/{self.id}/answer", {"task": "1", "question": "1", "text": "Yes, with cents."})
        self.wait("the user answers, and the worker goes on with it", lambda: self.count("Export") == 2)
        assert any("Yes, with cents." in x for x in self.prompts()), "the answer never reached the worker"
        print("3. Publishing needs the user's approval.")
        self.accept(self.next_turn("the lead gets the export to review", "## Reviewed"))
        self.wait("the board asks the user, with the exact commit", lambda: self.waiting() and ready in self.page(f"/d/{self.id}"))
        time.sleep(2.5)
        assert not self.main_is(), "it was published without an approval"
        print("  ok  nothing was published before the approval")
        self.page(f"/grants/{self.waiting()[0]}/approve", {"back": f"/d/{self.id}", "note": ""})
        self.wait("after the approval the runner publishes exactly that commit", lambda: self.main_is() == ready)
        self.accept(self.next_turn("the export worker reports that it is published", "## Reviewed"))
        print("4. Round 1 is done. The lead tests the real thing.")
        self.next_turn("the board asks the lead to test", "## Tested")
        failed = self.broken()
        assert failed, "this test was meant to fail"
        print(f"  ok  it fails: {failed[0]}")
        self.plan(self.demo, {"do": "ok", "write": {"index.html": '<a href="export.csv">Download</a>\n'}, "text": FIXED})
        said = self.tested(failed, task("Make the Download link lead to the published export.", "Demo site",
                                        "the link opens the published file"))
        assert "Round 2 starts." in said, said
        print("5. Round 2: what failed is the next task.")
        self.accept(self.next_turn("the demo worker fixed the link", "## Reviewed"))
        self.next_turn("the board asks the lead to test again", "## Tested")
        assert not self.broken(), self.broken()
        said = self.tested([])
        assert "The collaboration is finished" in said, said
        print("  ok  nothing fails any more, and the session is done")
        self.wait("both workers end by themselves", lambda: self.worker.poll() == 0)
        self.check()

    def check(self) -> None:
        runs = [json.loads(x) for x in (self.cc / "calls.jsonl").read_text("utf-8").splitlines()]
        talks: dict[str, set[str]] = {}
        for r in runs:
            a = r["args"]
            talks.setdefault(Path(r["cwd"]).name, set()).add(a[a.index("--resume" if "--resume" in a else "--session-id") + 1])
        assert {k: len(v) for k, v in talks.items()} == {self.folder.name: 1, self.demo.name: 1}, talks
        assert not (self.cc / "two-at-once").exists()
        print("  ok  each worker stayed in its own folder and its own conversation")
        everything = self.said() + self.ran() + self.page(f"/d/{self.id}") + self.page(self.at)
        assert not any(k in everything for k in (self.key, self.demo_key, self.runner_key)), "a key was shown"
        print("  ok  no key showed up anywhere")


def main() -> int:
    logging.disable(logging.WARNING)
    with tempfile.TemporaryDirectory(prefix="round-practice-", ignore_cleanup_errors=True) as t:
        tmp = Path(t).resolve()
        base, password = os.environ.get("BOARD_URL", "").rstrip("/"), os.environ.get("BOARD_PASSWORD", "")
        mine = not base
        if mine:
            base, password = local_board(tmp)
        elif urlsplit(base).hostname not in ("localhost", "127.0.0.1"):
            print("Only a test board on this computer, please.", file=sys.stderr)
            return 2
        p = Rounds(base, password, tmp)
        try:
            p.prepare()
            p.go()
            print("\nEverything worked.")
            if mine and "--close" not in sys.argv:
                print(f"\nLook at the session: {base}/d/{p.id}\nPassword of this throwaway board: {password}\n")
                input("Press Enter to close it. The throwaway board and project go with it. ")
        finally:
            p.end()
    return 0


if __name__ == "__main__":
    sys.exit(main())
