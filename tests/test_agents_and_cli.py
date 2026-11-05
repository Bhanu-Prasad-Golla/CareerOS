from pathlib import Path

from careerpilot.agents.base import BaseAgent, MissingInformation
from careerpilot.cli import main
from careerpilot.config import PROJECT_ROOT


class _NeedsInfoAgent(BaseAgent):
    name = "test_agent"

    def run(self, **kwargs):
        raise MissingInformation("What is your earliest start date?")


def test_missing_information_becomes_open_question(conn):
    agent = _NeedsInfoAgent(conn)
    assert agent.execute() is None
    agent.execute()  # same question twice -> stored once
    rows = conn.execute("SELECT question, context, status FROM open_questions").fetchall()
    assert len(rows) == 1
    assert rows[0]["context"] == "test_agent" and rows[0]["status"] == "open"


def test_cli_questions_lists_only_open(settings, capsys):
    from careerpilot.agents.base import record_open_question
    from careerpilot.database import connect

    main(["init"], settings=settings)
    c = connect(settings.db_path)
    record_open_question(c, "Open one?", "ctx")
    qid = record_open_question(c, "Answered one?", "ctx")
    c.execute("UPDATE open_questions SET status = 'answered' WHERE id = ?", (qid,))
    c.commit()
    c.close()
    capsys.readouterr()
    assert main(["questions"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "Open one?" in out and "Answered one?" not in out


def test_cli_init_and_status(settings, capsys):
    assert main(["init"], settings=settings) == 0
    assert settings.db_path.exists()
    assert main(["status"], settings=settings) == 0
    assert "none registered yet" in capsys.readouterr().out


def test_cli_register_cv(settings, capsys):
    main(["init"], settings=settings)
    (settings.master_cv_dir / "cv.md").write_text("# test")
    assert main(["register-cv", "--yes"], settings=settings) == 0
    main(["status"], settings=settings)
    assert "Approved Master CV: cv.md" in capsys.readouterr().out


def test_cli_register_cv_rejects_file_outside_private_folder(settings, tmp_path):
    main(["init"], settings=settings)
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("x")
    assert main(["register-cv", "--yes", "--file", str(outside)], settings=settings) == 1


def test_gitignore_protects_private_data():
    text = (Path(PROJECT_ROOT) / ".gitignore").read_text()
    for pattern in ("private/*", "*.db", ".env", "*.pdf", "*.docx", "data/"):
        assert pattern in text
