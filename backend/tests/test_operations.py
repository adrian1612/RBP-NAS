import json
import os
import stat

import pytest

from app.services.operations import OperationJournal, OperationJournalError


def start(journal):
    return journal.start(
        actor="administrator",
        capability="storage.mount",
        operation="mount",
        target_type="filesystem",
        target_id="test-uuid",
    )


def test_operation_journal_persists_started_and_finished_records(tmp_path):
    path = tmp_path / "operations.json"
    journal = OperationJournal(path)
    record = start(journal)
    assert record["status"] == "running"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    finished = journal.finish(
        record["operation_id"], status="succeeded", outcome="verified"
    )
    assert finished["status"] == "succeeded"
    assert finished["outcome"] == "verified"
    assert finished["finished_at"]
    assert OperationJournal(path).list()[0]["operation_id"] == record["operation_id"]


def test_operation_journal_redacts_diagnostics_and_never_stores_secrets(tmp_path):
    journal = OperationJournal(tmp_path / "operations.json")
    record = start(journal)
    journal.finish(
        record["operation_id"], status="failed", outcome="helper-failed",
        diagnostic="privileged-helper-failed",
    )
    raw = (tmp_path / "operations.json").read_text(encoding="utf-8")
    assert "privileged-helper-failed" in raw
    assert "api_key" not in raw
    assert "password" not in raw
    assert "stdout" not in raw


def test_operation_journal_marks_running_records_interrupted_after_restart(tmp_path):
    path = tmp_path / "operations.json"
    first_process = OperationJournal(path)
    record = start(first_process)

    recovered = OperationJournal(path).recover_interrupted()
    assert recovered == 1
    result = OperationJournal(path).list()[0]
    assert result["operation_id"] == record["operation_id"]
    assert result["status"] == "interrupted"
    assert result["outcome"] == "unknown"
    assert "Process ended" in result["diagnostic"]
    assert OperationJournal(path).recover_interrupted() == 1


def test_operation_journal_rejects_finishing_unknown_or_already_finished_record(tmp_path):
    journal = OperationJournal(tmp_path / "operations.json")
    with pytest.raises(OperationJournalError):
        journal.finish("0" * 32, status="succeeded", outcome="verified")
    record = start(journal)
    journal.finish(record["operation_id"], status="succeeded", outcome="verified")
    with pytest.raises(OperationJournalError):
        journal.finish(record["operation_id"], status="failed", outcome="helper-failed")


def test_operation_journal_fails_closed_for_corrupt_or_unsafe_file(tmp_path):
    path = tmp_path / "operations.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(OperationJournalError):
        OperationJournal(path).start(
            actor="administrator", capability="storage.mount", operation="mount",
            target_type="filesystem", target_id="test-uuid",
        )

    path.unlink()
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"schema_version": 1, "operations": []}), encoding="utf-8")
    path.symlink_to(outside)
    with pytest.raises(OperationJournalError):
        OperationJournal(path).list()


def test_operation_journal_rejects_unbounded_history_limit(tmp_path):
    journal = OperationJournal(tmp_path / "operations.json")
    with pytest.raises(OperationJournalError):
        journal.list(10000)
    with pytest.raises(OperationJournalError):
        journal.list(True)


def test_operation_journal_history_is_newest_first_and_bounded(tmp_path):
    journal = OperationJournal(tmp_path / "operations.json")
    first = start(journal)
    second = journal.start(
        actor="administrator", capability="storage.unmount", operation="unmount",
        target_type="filesystem", target_id="test-uuid",
    )
    records = journal.list(1)
    assert len(records) == 1
    assert records[0]["operation_id"] == second["operation_id"]
    assert records[0]["operation_id"] != first["operation_id"]
