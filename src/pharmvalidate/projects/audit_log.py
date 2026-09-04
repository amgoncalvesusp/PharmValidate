from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import cast

from pydantic import Field, field_serializer, field_validator, model_validator

from pharmvalidate.domain.ids import FrozenDomainModel

from .schema import validate_relative_locator

AUDIT_LOG_FILENAME = "audit.ndjson"
_ACTION_CODE = re.compile(r"^[a-z][a-z0-9_.-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class AuditLogError(RuntimeError):
    pass


class WarningSetReview(FrozenDomainModel):
    input_digest: str
    warning_ids: tuple[str, ...]
    reviewed_by: str
    run_id: str

    @field_validator("input_digest")
    @classmethod
    def _digest(cls, value: str) -> str:
        normalized = value.lower()
        if not _SHA256.fullmatch(normalized):
            raise ValueError("input_digest must be a lowercase SHA-256 digest.")
        return normalized

    @field_validator("warning_ids")
    @classmethod
    def _warning_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or tuple(sorted(set(value))) != value:
            raise ValueError("warning_ids must be nonempty, sorted, and unique.")
        return value

    @field_validator("reviewed_by", "run_id")
    @classmethod
    def _text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Review metadata must not be blank.")
        return normalized


class AuditEntry(FrozenDomainModel):
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    action_code: str
    run_id: str
    summary: str
    related_artifact: str | None = None
    warning_id: str | None = None
    input_digest: str | None = None
    warning_ids: tuple[str, ...] = ()
    warning_set_digest: str | None = None
    reviewed_by: str | None = None

    @field_validator("timestamp")
    @classmethod
    def _require_utc(cls, value: datetime) -> datetime:
        offset = value.utcoffset()
        if value.tzinfo is None or offset is None or offset.total_seconds() != 0:
            raise ValueError("audit timestamp must be timezone-aware UTC.")
        return value

    @field_validator("action_code")
    @classmethod
    def _validate_action_code(cls, value: str) -> str:
        normalized = value.strip()
        if not _ACTION_CODE.fullmatch(normalized):
            raise ValueError("action_code must use a stable lowercase dotted code.")
        return normalized

    @field_validator("run_id", "summary")
    @classmethod
    def _validate_required_text(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        return normalized

    @field_validator("related_artifact")
    @classmethod
    def _validate_artifact(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_relative_locator(value)

    @field_validator("warning_id")
    @classmethod
    def _validate_warning_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("warning_id must not be empty.")
        return normalized

    @field_validator("input_digest", "warning_set_digest")
    @classmethod
    def _validate_digest(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.lower()
        if not _SHA256.fullmatch(normalized):
            raise ValueError("Review digests must be lowercase SHA-256 digests.")
        return normalized

    @field_validator("warning_ids")
    @classmethod
    def _validate_warning_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(sorted(set(value))) != value or any(not item.strip() for item in value):
            raise ValueError("warning_ids must be sorted, unique, and nonblank.")
        return value

    @field_validator("reviewed_by")
    @classmethod
    def _validate_reviewer(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("reviewed_by must not be blank.")
        return normalized

    @model_validator(mode="after")
    def _validate_warning_set_review(self) -> AuditEntry:
        fields = (self.input_digest, self.warning_set_digest, self.reviewed_by)
        if not any(fields) and not self.warning_ids:
            return self
        if not all(fields) or not self.warning_ids or self.action_code != "warning.reviewed":
            raise ValueError("Structured warning reviews require complete review metadata.")
        if self.warning_set_digest != _warning_set_digest(self.warning_ids):
            raise ValueError("warning_set_digest must match warning_ids.")
        return self

    @field_serializer("timestamp")
    def _serialize_timestamp(self, value: datetime) -> str:
        return value.isoformat().replace("+00:00", "Z")


class AuditLog:
    def __init__(self, project_root: Path) -> None:
        self.project_root = Path(project_root).resolve()
        self.path = self.project_root / AUDIT_LOG_FILENAME

    def append(
        self,
        *,
        action_code: str,
        run_id: str,
        summary: str,
        related_artifact: str | None = None,
        warning_id: str | None = None,
        input_digest: str | None = None,
        warning_ids: tuple[str, ...] = (),
        warning_set_digest: str | None = None,
        reviewed_by: str | None = None,
    ) -> AuditEntry:
        self._reject_symlink_path()
        self._validate_existing_history()
        entry = AuditEntry(
            action_code=action_code,
            run_id=run_id,
            summary=summary,
            related_artifact=related_artifact,
            warning_id=warning_id,
            input_digest=input_digest,
            warning_ids=warning_ids,
            warning_set_digest=warning_set_digest,
            reviewed_by=reviewed_by,
        )
        payload = (
            json.dumps(
                entry.model_dump(mode="json"),
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.path.open("ab") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise AuditLogError(f"Failed to append audit entry to '{self.path}': {exc}") from exc
        return entry

    def mark_warning_reviewed(
        self,
        *,
        warning_id: str,
        run_id: str,
        summary: str,
    ) -> AuditEntry:
        return self.append(
            action_code="warning.reviewed",
            run_id=run_id,
            summary=summary,
            warning_id=warning_id,
        )

    def mark_warning_set_reviewed(
        self,
        *,
        input_digest: str,
        warning_ids: tuple[str, ...],
        reviewed_by: str,
        run_id: str,
    ) -> AuditEntry:
        stable_ids = tuple(sorted(set(warning_ids)))
        warning_set_digest = _warning_set_digest(stable_ids)
        return self.append(
            action_code="warning.reviewed",
            run_id=run_id,
            summary=f"Data quality warning set {warning_set_digest} reviewed by {reviewed_by}.",
            warning_id=f"warning-set.{warning_set_digest}",
            input_digest=input_digest,
            warning_ids=stable_ids,
            warning_set_digest=warning_set_digest,
            reviewed_by=reviewed_by,
        )

    def warning_set_review_state(
        self,
        *,
        input_digest: str,
        warning_ids: tuple[str, ...],
        run_id: str,
    ) -> tuple[AuditEntry | None, bool]:
        structured = tuple(
            entry
            for entry in self.read_entries()
            if entry.action_code == "warning.reviewed"
            and entry.run_id == run_id
            and entry.input_digest is not None
        )
        matching = next(
            (
                entry
                for entry in reversed(structured)
                if entry.input_digest == input_digest and entry.warning_ids == warning_ids
            ),
            None,
        )
        return matching, bool(structured and matching is None)

    def read_entries(self) -> tuple[AuditEntry, ...]:
        self._reject_symlink_path()
        if not self.path.exists():
            return ()
        try:
            return _parse_history(self.path.read_bytes())
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise AuditLogError(f"Audit log '{self.path}' is invalid: {exc}") from exc

    def _reject_symlink_path(self) -> None:
        if self.path.is_symlink():
            raise AuditLogError("Audit log must not be a symbolic link.")

    def _validate_existing_history(self) -> None:
        if not self.path.exists():
            return
        try:
            _parse_history(self.path.read_bytes())
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise AuditLogError(f"Audit log '{self.path}' is invalid: {exc}") from exc


def _parse_history(payload: bytes) -> tuple[AuditEntry, ...]:
    if not payload:
        return ()
    if not payload.endswith(b"\n"):
        raise ValueError("non-empty audit history must end with a final LF")
    text = payload.decode("utf-8", errors="strict")
    lines = text.splitlines()
    return tuple(_parse_entry(line, line_number=index) for index, line in enumerate(lines, 1))


def _warning_set_digest(warning_ids: tuple[str, ...]) -> str:
    encoded = json.dumps(warning_ids, separators=(",", ":")).encode("utf-8")
    return sha256(b"pharmvalidate.warning-set\0" + encoded).hexdigest()


def _parse_entry(line: str, *, line_number: int) -> AuditEntry:
    if not line:
        raise ValueError(f"empty audit entry at line {line_number}")

    def _reject_constant(value: str) -> object:
        raise ValueError(f"non-standard JSON constant '{value}' at line {line_number}")

    def _reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key '{key}' at line {line_number}")
            result[key] = value
        return result

    payload = json.loads(
        line,
        parse_constant=_reject_constant,
        object_pairs_hook=_reject_duplicates,
    )
    if not isinstance(payload, Mapping):
        raise ValueError(f"audit entry at line {line_number} must be a JSON object")
    return AuditEntry.model_validate(cast(dict[str, object], payload))


__all__ = [
    "AUDIT_LOG_FILENAME",
    "AuditEntry",
    "AuditLog",
    "AuditLogError",
    "WarningSetReview",
]
