import json
import shutil
import subprocess
from pathlib import Path

import pytest

from pynth.datadir import prepare

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="braucht git")


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_migrates_old_repo_layout(tmp_path):
    repo = tmp_path / "repo"
    (repo / "presets").mkdir(parents=True)
    for n in ("Warm Pad", "Pluck"):
        (repo / "presets" / f"{n.lower().replace(' ', '_')}.json").write_text(json.dumps({"name": n}))
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    # alter Stand: Nutzerdaten im Repo, Start-Preset ueberschrieben, eins geloescht, eigenes dazu
    (repo / "state.json").write_text('{"name": "Init"}')
    (repo / "backups").mkdir()
    (repo / "presets" / "warm_pad.json").write_text(json.dumps({"name": "Warm Pad", "filter": {"cutoff": 123}}))
    (repo / "presets" / "pluck.json").unlink()
    (repo / "presets" / "mein.json").write_text(json.dumps({"name": "Mein"}))

    data = prepare(tmp_path / "data", repo)

    assert (data / "state.json").exists() and not (repo / "state.json").exists()
    assert (data / "backups").is_dir()
    assert (data / "presets" / "mein.json").exists()
    assert json.loads((data / "presets" / "warm_pad.json").read_text())["filter"]["cutoff"] == 123
    assert json.loads((data / "hidden_presets.json").read_text()) == ["Pluck"]
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True).stdout
    assert status == ""                                   # Repo wieder sauber: git pull klappt
    assert (data / ".migrated").exists()


def test_second_start_does_nothing(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    data = prepare(tmp_path / "data", repo)
    (repo / "state.json").write_text("{}")
    prepare(data, repo)
    assert (repo / "state.json").exists()                 # nur einmal umziehen
