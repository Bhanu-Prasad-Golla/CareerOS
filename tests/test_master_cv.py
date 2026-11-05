from careerpilot.profile.master_cv import (
    find_master_cv_files,
    get_approved_master_cv,
    register_master_cv,
)


def test_finds_only_cv_files(settings):
    d = settings.master_cv_dir
    (d / "README.md").write_text("placeholder")
    (d / "notes.xlsx").write_text("ignored")
    (d / "cv.pdf").write_bytes(b"%PDF fake")
    assert [p.name for p in find_master_cv_files(d)] == ["cv.pdf"]


def test_missing_folder_returns_empty(tmp_path):
    assert find_master_cv_files(tmp_path / "nope") == []


def test_register_is_idempotent(settings, conn):
    cv = settings.master_cv_dir / "cv.txt"
    cv.write_text("test cv")
    first = register_master_cv(conn, cv, approved=True)
    second = register_master_cv(conn, cv, approved=True)
    assert first == second
    assert conn.execute("SELECT COUNT(*) FROM master_cv_documents").fetchone()[0] == 1


def test_unapproved_cv_is_not_used(settings, conn):
    cv = settings.master_cv_dir / "cv.txt"
    cv.write_text("test cv")
    register_master_cv(conn, cv, approved=False)
    assert get_approved_master_cv(conn) is None
