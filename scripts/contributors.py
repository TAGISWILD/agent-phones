"""Refresh the README and public contributor feed from merged GitHub PRs."""

import json
import re
import subprocess
from pathlib import Path

START = "<!-- contributors:start -->"
END = "<!-- contributors:end -->"


def contributors(owner, authors):
    people = {}
    for user in [owner, *authors]:
        if not user or user.get("type") != "User":
            continue
        login = user["login"]
        if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login):
            continue
        people[user["id"]] = login
    return sorted(
        people.values(), key=lambda name: (name != owner["login"], name.lower())
    )


def update(root, names):
    readme = root / "README.md"
    text = readme.read_text(encoding="utf-8")
    if not names or text.count(START) != 1 or text.count(END) != 1:
        raise ValueError("Expected contributors and one pair of README markers")
    before, rest = text.split(START)
    _, after = rest.split(END)
    links = [
        f'<a href="https://github.com/{name}"><img src="https://github.com/{name}.png?size=128" '
        f'width="58" height="58" alt="@{name}" title="@{name}"></a>'
        for name in names
    ]
    readme.write_text(
        before + START + "\n" + "\n".join(links) + "\n" + END + after, encoding="utf-8"
    )
    (root / "docs/contributors.json").write_text(
        json.dumps(names, indent=2) + "\n", encoding="utf-8"
    )


def api(*args):
    return subprocess.check_output(["gh", "api", *args], text=True)


if __name__ == "__main__":
    repo = "repos/TAGISWILD/agent-phones"
    owner = json.loads(api(repo, "--jq", ".owner"))
    rows = api(
        repo + "/pulls?state=closed&base=main&per_page=100",
        "--paginate",
        "--jq",
        ".[] | select(.merged_at != null) | .user | @json",
    )
    update(
        Path(__file__).resolve().parents[1],
        contributors(owner, [json.loads(row) for row in rows.splitlines()]),
    )
