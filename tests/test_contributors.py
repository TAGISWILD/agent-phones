import json

from scripts.contributors import END, START, contributors, update


def test_contributors(tmp_path):
    owner = {"type": "User", "id": 1, "login": "Owner"}
    new = {"type": "User", "id": 2, "login": "Alice"}
    names = contributors(
        owner,
        [
            None,
            owner,
            new,
            new,
            dict(new, id=3, type="Bot"),
            dict(new, id=4, login='bad">'),
        ],
    )
    assert names == ["Owner", "Alice"]
    (tmp_path / "docs").mkdir()
    readme = tmp_path / "README.md"
    readme.write_text(f"Before{START}old{END}After")
    update(tmp_path, names)
    first = readme.read_text()
    assert first.startswith("Before") and first.endswith("After")
    assert first.count('alt="@Alice"') == 1
    assert json.loads((tmp_path / "docs/contributors.json").read_text()) == names
    update(tmp_path, names)
    assert readme.read_text() == first
