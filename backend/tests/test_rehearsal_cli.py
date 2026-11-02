"""M4b: the rehearsal command line. It only ever works on a copy, needs explicit paths, refuses unsafe sources and never overwrites. Synthetic,
temporary databases only; no real data folder, backup or database is used."""

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from app.rehearsal import schema8
from app.rehearsal.__main__ import main
from app.rehearsal.schema8 import RehearsalError, rehearse
from tests.schema7_fixture import build_schema7


@pytest.fixture
def src(tmp_path) -> Path:
    path = tmp_path / "source" / "copy-of-database.db"
    path.parent.mkdir()
    build_schema7(path)
    return path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_command_writes_a_detailed_content_free_report_and_never_touches_the_source(src, tmp_path, capsys):
    before = sha(src)
    report = tmp_path / "out" / "report.json"
    assert main(["--source", str(src), "--report", str(report), "--rollback-drill"]) == 0
    assert "REHEARSAL OK" in capsys.readouterr().out and sha(src) == before
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["ok"] is True and data["source_schema_version"] == 7 and data["copy_schema_version"] == 8
    assert set(data["rollback_drills"]) == set(schema8.DRILL_STEPS) and all(data["rollback_drills"].values())
    assert data["differences"] == [] and data["idempotent"] and data["source_unchanged"] and data["integrity_ok"]
    assert data["foreign_key_violations"] == {"before": 0, "after": 0}
    assert data["tables_after"]["services"] == data["tables_before"]["services"] == 9 and data["tables_after"]["mailboxes"] == 1
    assert all(data["checks"].values()) and data["source_sha256"] == before
    text = report.read_text(encoding="utf-8")
    for content in ("Subject of", "google.com", "paypal", "check the app first", "no access to the old SIM", "0000000a"):
        assert content not in text  # counts and codes only: no row content of any kind


def test_existing_output_files_are_never_overwritten(src, tmp_path, capsys):
    report = tmp_path / "report.json"
    report.write_text("precious")
    assert main(["--source", str(src), "--report", str(report)]) == 2
    assert report.read_text() == "precious" and "output_exists" in capsys.readouterr().err
    keep = tmp_path / "kept.db"
    keep.write_text("precious")
    assert main(["--source", str(src), "--report", str(tmp_path / "r2.json"), "--keep-copy", str(keep)]) == 2
    assert keep.read_text() == "precious" and not (tmp_path / "r2.json").exists()


def test_the_migrated_copy_can_be_kept_at_a_new_path_and_is_schema_8(src, tmp_path):
    keep = tmp_path / "kept" / "migrated.db"
    assert main(["--source", str(src), "--report", str(tmp_path / "r.json"), "--keep-copy", str(keep)]) == 0
    conn = sqlite3.connect(keep)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 8 and conn.execute("SELECT COUNT(*) FROM mailboxes").fetchone() == (1,)
    assert not list(Path(keep.parent).glob("copy.db")) and sha(src) != sha(keep)


@pytest.mark.parametrize("sidecar", ["-wal", "-journal", "-shm"])
def test_a_source_with_a_pending_journal_is_refused(src, tmp_path, capsys, sidecar):
    src.with_name(src.name + sidecar).write_bytes(b"x")
    assert main(["--source", str(src), "--report", str(tmp_path / "r.json")]) == 2
    assert "source_has_pending_journal" in capsys.readouterr().err and not (tmp_path / "r.json").exists()


def test_a_source_inside_the_real_data_folder_is_refused_without_a_separate_authorization(src, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(schema8, "_real_data_folders", lambda: [src.parent.resolve()])
    assert main(["--source", str(src), "--report", str(tmp_path / "r.json")]) == 2
    assert "real_data_folder_refused" in capsys.readouterr().err
    assert main(["--source", str(src), "--report", str(tmp_path / "r.json"), "--allow-live-data-dir"]) == 0  # only with the explicit flag
    with pytest.raises(RehearsalError):
        rehearse(src)


def test_missing_wrong_version_damaged_and_unreadable_sources_are_refused(src, tmp_path, capsys):
    assert main(["--source", str(tmp_path / "nope.db"), "--report", str(tmp_path / "a.json")]) == 2
    assert "source_missing" in capsys.readouterr().err
    conn = sqlite3.connect(src)
    conn.execute("PRAGMA user_version = 6")
    conn.close()
    assert main(["--source", str(src), "--report", str(tmp_path / "b.json")]) == 2
    assert "unsupported_schema_version" in capsys.readouterr().err
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database" * 100)
    assert main(["--source", str(broken), "--report", str(tmp_path / "c.json")]) == 2
    assert "source_unreadable" in capsys.readouterr().err
    assert not [p for p in tmp_path.glob("*.json")]  # a refusal writes no report


def test_an_already_migrated_source_is_refused_not_migrated_again(src, tmp_path, capsys):
    kept = tmp_path / "v8.db"
    assert main(["--source", str(src), "--report", str(tmp_path / "r.json"), "--keep-copy", str(kept)]) == 0
    capsys.readouterr()
    assert main(["--source", str(kept), "--report", str(tmp_path / "r2.json")]) == 2
    assert "unsupported_schema_version" in capsys.readouterr().err


def test_inconsistent_content_is_refused_with_a_code_and_nothing_else(src, tmp_path, capsys):
    conn = sqlite3.connect(src)
    conn.execute("INSERT INTO message_failures (message_id, stage, code, attempts, updated_at) VALUES ('looks:namespaced', 'full', 'x', 1, 't')")
    conn.commit()
    conn.close()
    before = sha(src)
    assert main(["--source", str(src), "--report", str(tmp_path / "r.json")]) == 2
    err = capsys.readouterr().err
    assert "message_id_contains_separator" in err and "looks:namespaced" not in err and sha(src) == before


def test_the_command_needs_explicit_paths(capsys):
    with pytest.raises(SystemExit):
        main([])
    with pytest.raises(SystemExit):
        main(["--source", "x.db"])  # no default report location, and no default source
