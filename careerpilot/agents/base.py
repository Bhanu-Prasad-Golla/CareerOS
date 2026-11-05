"""Shared foundation for all future agents.

Every agent (job search, matching, CV writer, tracker, LinkedIn assistant)
will subclass BaseAgent. Agents must not guess missing facts: they raise
MissingInformation, and the question is saved in the open_questions table so
it can be asked to the user.
"""

from __future__ import annotations

import sqlite3
from abc import ABC, abstractmethod


class MissingInformation(Exception):
    """Raised when an agent needs information that is not verified yet."""

    def __init__(self, question: str, context: str | None = None):
        super().__init__(question)
        self.question = question
        self.context = context


def record_open_question(conn: sqlite3.Connection, question: str, context: str | None = None) -> int:
    """Save a question for the user. Avoids duplicate open questions."""
    row = conn.execute(
        "SELECT id FROM open_questions WHERE question = ? AND status = 'open'", (question,)
    ).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO open_questions (question, context) VALUES (?, ?)", (question, context)
    )
    conn.commit()
    return cur.lastrowid


class BaseAgent(ABC):
    name: str = "base"

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    @abstractmethod
    def run(self, **kwargs):
        """Do the agent's work. Implemented by each concrete agent."""

    def execute(self, **kwargs):
        """Run the agent; any missing information becomes an open question."""
        try:
            return self.run(**kwargs)
        except MissingInformation as exc:
            record_open_question(self.conn, exc.question, exc.context or self.name)
            return None
