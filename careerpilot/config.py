"""Central configuration: where private files, data, and the database live.

By default everything lives inside the project folder, in sub-folders that
.gitignore excludes. You can move private data elsewhere (for example a folder
that is not synced to the cloud) with environment variables:

    CAREERPILOT_PRIVATE_DIR  - folder holding the Master CV and generated documents
    CAREERPILOT_DATA_DIR     - folder holding the SQLite database
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_FILENAME = "careerpilot.db"


@dataclass(frozen=True)
class Settings:
    project_root: Path
    private_dir: Path
    data_dir: Path

    @property
    def master_cv_dir(self) -> Path:
        return self.private_dir / "master_cv"

    @property
    def generated_dir(self) -> Path:
        """Job-specific CVs and cover letters will be written here (Phase 3+)."""
        return self.private_dir / "generated"

    @property
    def db_path(self) -> Path:
        return self.data_dir / DB_FILENAME

    @property
    def search_config(self) -> Path:
        return self.project_root / "config" / "search.toml"


def load_settings(project_root: Path | None = None) -> Settings:
    root = Path(project_root) if project_root else PROJECT_ROOT
    private_dir = Path(os.environ.get("CAREERPILOT_PRIVATE_DIR", root / "private"))
    data_dir = Path(os.environ.get("CAREERPILOT_DATA_DIR", root / "data"))
    return Settings(project_root=root, private_dir=private_dir, data_dir=data_dir)


def ensure_directories(settings: Settings) -> None:
    for folder in (settings.master_cv_dir, settings.generated_dir, settings.data_dir):
        folder.mkdir(parents=True, exist_ok=True)
