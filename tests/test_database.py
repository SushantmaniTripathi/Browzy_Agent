"""Offline tests for SQLite persistence helpers using temporary databases.

Run from the project root:
    python tests/test_database.py
or with pytest:
    python -m pytest tests/test_database.py -q
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

# Redirect the default database location before importing the module: importing
# database runs init_db() at module load time.
_TEST_ROOT = tempfile.mkdtemp(prefix="browzy-database-tests-")
os.environ["LOCALAPPDATA"] = _TEST_ROOT
os.environ["HOME"] = _TEST_ROOT
os.environ["USERPROFILE"] = _TEST_ROOT
os.environ["BROWZY_DATA_DIR"] = str(Path(_TEST_ROOT) / "data")
atexit.register(shutil.rmtree, _TEST_ROOT, ignore_errors=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend import database as db  # noqa: E402


@contextmanager
def fresh_db():
    original = db.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        db.DB_PATH = Path(tmp) / "browzy-test.db"
        db.init_db()
        try:
            yield db
        finally:
            db.DB_PATH = original


def test_init_creates_tables_and_is_idempotent():
    with fresh_db() as database:
        database.init_db()
        with database.get_db() as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(chats)").fetchall()
            }
    assert {"chats", "sessions", "tasks", "vault_profiles", "vault_fields", "vault_documents"} <= tables
    assert "metadata" in columns


def test_messages_roundtrip_with_metadata_and_session_summary():
    with fresh_db() as database:
        first_id = database.save_message(
            "sess-1", "user", "hello", model="browzy-qwen3:4b", metadata={"choices": ["a"]}
        )
        second_id = database.save_message("sess-1", "assistant", "hi there", model="browzy-qwen3:4b")
        assert second_id > first_id

        messages = database.get_session_messages("sess-1")
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert messages[0]["metadata"] == {"choices": ["a"]}
        assert messages[1]["metadata"] is None
        assert messages[0]["content"] == "hello"

        sessions = database.get_recent_sessions()
        assert len(sessions) == 1
        session = sessions[0]
        assert session["id"] == "sess-1"
        assert session["title"] == "hello"
        assert session["message_count"] == 2
        assert session["last_message"] == "hi there"
        assert session["updated_at"].endswith("Z")


def test_corrupt_message_metadata_is_ignored():
    with fresh_db() as database:
        database.save_message("sess-1", "user", "hello")
        with database.get_db() as conn:
            conn.execute("UPDATE chats SET metadata = ? WHERE session_id = ?", ("{broken", "sess-1"))
            conn.commit()
        messages = database.get_session_messages("sess-1")
        assert messages[0]["metadata"] is None


def test_session_title_update_and_delete():
    with fresh_db() as database:
        database.save_message("sess-a", "user", "first")
        database.save_message("sess-b", "user", "second")
        database.update_session_title("sess-a", "Renamed")
        sessions = {s["id"]: s for s in database.get_recent_sessions()}
        assert sessions["sess-a"]["title"] == "Renamed"

        assert database.delete_session("sess-a") is True
        assert database.get_session_messages("sess-a") == []
        assert [s["id"] for s in database.get_recent_sessions()] == ["sess-b"]
        assert database.delete_session("missing") is False


def test_tasks_upsert_and_fetch():
    with fresh_db() as database:
        database.save_task("task-1", "open youtube", state="executing", current_step=1, total_steps=3)
        task = database.get_task("task-1")
        assert task is not None
        assert task["state"] == "executing"
        assert task["current_step"] == 1
        assert task["total_steps"] == 3
        assert task["result_data"] is None

        database.save_task(
            "task-1", "open youtube", state="done", current_step=3, total_steps=3,
            result_data={"url": "https://youtube.com"},
        )
        updated = database.get_task("task-1")
        assert updated is not None
        assert updated["state"] == "done"
        assert updated["result_data"] == {"url": "https://youtube.com"}
        assert database.get_task("missing") is None

        recent = database.get_recent_tasks(limit=5)
        assert [t["id"] for t in recent] == ["task-1"]


def test_default_db_path_honors_data_dir_override_and_platform_defaults():
    saved = {key: os.environ.get(key) for key in ("BROWZY_DATA_DIR", "LOCALAPPDATA", "HOME")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["BROWZY_DATA_DIR"] = tmp
            assert db._default_db_path() == Path(tmp) / "browzy.db"

            os.environ.pop("BROWZY_DATA_DIR", None)
            local = Path(tmp) / "local"
            home = Path(tmp) / "home"
            os.environ["LOCALAPPDATA"] = str(local)
            os.environ["HOME"] = str(home)
            if os.name == "nt":
                expected = local / "Browzy" / "browzy.db"
            else:
                expected = home / ".browzy" / "browzy.db"
            assert db._default_db_path() == expected
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_get_db_path_creates_parent_directory():
    original = db.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        db.DB_PATH = Path(tmp) / "nested" / "browzy.db"
        try:
            path = db.get_db_path()
            assert path == db.DB_PATH
            assert path.parent.is_dir()
        finally:
            db.DB_PATH = original


def test_messages_within_one_second_keep_insertion_order():
    with fresh_db() as database:
        for index in range(5):
            database.save_message("sess-order", "user", f"message-{index}")
        messages = database.get_session_messages("sess-order")
        assert [m["content"] for m in messages] == [f"message-{index}" for index in range(5)]
        session = database.get_recent_sessions()[0]
        assert session["last_message"] == "message-4"


def test_session_title_is_filled_when_first_message_is_from_assistant():
    with fresh_db() as database:
        database.save_message("sess-title", "assistant", "Welcome!")
        assert database.get_recent_sessions()[0]["title"] == "New Chat"
        database.save_message("sess-title", "user", "play lofi on youtube")
        assert database.get_recent_sessions()[0]["title"] == "play lofi on youtube"
        # A later user message must not overwrite the real title.
        database.save_message("sess-title", "user", "another command")
        assert database.get_recent_sessions()[0]["title"] == "play lofi on youtube"


def test_delete_session_also_removes_legacy_orphan_messages():
    with fresh_db() as database:
        with database.get_db() as conn:
            conn.execute(
                "INSERT INTO chats (session_id, role, content) VALUES (?, ?, ?)",
                ("ghost", "user", "orphan"),
            )
            conn.commit()
        assert database.delete_session("ghost") is True
        assert database.get_session_messages("ghost") == []


def test_task_and_message_json_columns_are_decoded_safely():
    with fresh_db() as database:
        database.save_task("task-empty", "noop", result_data={})
        assert database.get_task("task-empty")["result_data"] == {}

        database.save_task("task-1", "work", result_data={"ok": True})
        with database.get_db() as conn:
            conn.execute("UPDATE tasks SET result_data = ? WHERE id = ?", ("{broken", "task-1"))
            conn.commit()
        assert database.get_task("task-1")["result_data"] is None
        recent = {task["id"]: task for task in database.get_recent_tasks(limit=5)}
        assert recent["task-1"]["result_data"] is None

        database.save_message("sess-1", "user", "hello", metadata={})
        assert database.get_session_messages("sess-1")[0]["metadata"] == {}


def test_foreign_keys_are_enabled_on_every_connection():
    with fresh_db() as database:
        with database.get_db() as conn:
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_save_vault_field_inserts_and_updates_by_name():
    with fresh_db() as database:
        database.save_vault_profile("p1", "Personal")
        database.save_vault_field("p1", "full_name", "enc-1", "text")
        database.save_vault_field("p1", "email", "enc-2", "email")
        database.save_vault_field("p1", "full_name", "enc-3", "text")
        fields = {f["field_name"]: f for f in database.get_vault_fields("p1")}
        assert set(fields) == {"full_name", "email"}
        assert fields["full_name"]["encrypted_value"] == "enc-3"
        assert fields["email"]["encrypted_value"] == "enc-2"


def test_delete_vault_profile_removes_fields_and_detaches_documents():
    with fresh_db() as database:
        database.save_vault_profile("p1", "Personal")
        database.save_vault_field("p1", "full_name", "enc-1", "text")
        with database.get_db() as conn:
            conn.execute(
                "INSERT INTO vault_documents (id, profile_id, filename, encrypted_content) "
                "VALUES (?, ?, ?, ?)",
                ("doc-1", "p1", "resume.pdf", "ciphertext"),
            )
            conn.commit()
        database.delete_vault_profile("p1")
        assert database.get_vault_fields("p1") == []
        with database.get_db() as conn:
            row = conn.execute(
                "SELECT profile_id FROM vault_documents WHERE id = ?", ("doc-1",)
            ).fetchone()
        assert row is not None and row["profile_id"] is None


def test_vault_profiles_save_update_and_delete():
    with fresh_db() as database:
        database.save_vault_profile("p1", "Personal")
        database.save_vault_profile("p1", "Updated")
        profiles = database.get_vault_profiles()
        assert [(p["id"], p["label"]) for p in profiles] == [("p1", "Updated")]
        assert database.get_vault_fields("p1") == []
        database.delete_vault_profile("p1")
        assert database.get_vault_profiles() == []


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failed else 0)
