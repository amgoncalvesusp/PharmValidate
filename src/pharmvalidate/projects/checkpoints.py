from __future__ import annotations

import json
import os
import tempfile
from hashlib import sha256
from pathlib import Path

from pharmvalidate.jobs.models import (
    CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION,
    CONFORMER_BATCH_SEED_RULE_VERSION,
    ConformerBatchCheckpoint,
    ConformerBatchCheckpointMismatchError,
    ConformerBatchConfig,
    ConformerBatchIOError,
    ConformerBatchParent,
    ConformerShardEvidence,
)


def canonical_json_sha256(payload: object) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256(serialized.encode("utf-8")).hexdigest()


def hash_conformer_batch_inputs(records: tuple[ConformerBatchParent, ...]) -> str:
    payload = [record.model_dump(mode="json") for record in records]
    return canonical_json_sha256(payload)


def hash_conformer_batch_config(config: ConformerBatchConfig) -> str:
    return canonical_json_sha256(config.model_dump(mode="json"))


def build_conformer_batch_checkpoint(
    *,
    records: tuple[ConformerBatchParent, ...],
    config: ConformerBatchConfig,
    completed_parent_uuids: tuple,
    shard_evidence: dict[str, ConformerShardEvidence] | None = None,
) -> ConformerBatchCheckpoint:
    return ConformerBatchCheckpoint(
        schema_version=CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION,
        seed_rule_version=CONFORMER_BATCH_SEED_RULE_VERSION,
        input_sha256=hash_conformer_batch_inputs(records),
        config_sha256=hash_conformer_batch_config(config),
        completed_parent_uuids=completed_parent_uuids,
        shard_evidence=shard_evidence or {},
    )


def read_conformer_batch_checkpoint(path: Path) -> ConformerBatchCheckpoint:
    checkpoint_path = path.resolve()
    try:
        payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConformerBatchIOError(
            f"Failed to read checkpoint '{checkpoint_path}'.",
            details={"path": str(checkpoint_path), "operation": "read"},
        ) from exc
    except json.JSONDecodeError as exc:
        raise ConformerBatchIOError(
            f"Checkpoint '{checkpoint_path}' is not valid JSON.",
            details={"path": str(checkpoint_path), "operation": "decode"},
        ) from exc

    if not isinstance(payload, dict):
        raise ConformerBatchIOError(
            f"Checkpoint '{checkpoint_path}' must be a JSON object.",
            details={"path": str(checkpoint_path), "operation": "validate"},
        )

    observed_schema = payload.get("schema_version")
    if observed_schema != CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION:
        raise ConformerBatchCheckpointMismatchError(
            "Checkpoint schema version does not match the current resumable shard format.",
            details={
                "expected": CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION,
                "observed": observed_schema,
            },
        )

    completed_parent_uuids = payload.get("completed_parent_uuids")
    if completed_parent_uuids and "shard_evidence" not in payload:
        raise ConformerBatchCheckpointMismatchError(
            "Checkpoint does not contain shard evidence required by the current resume policy.",
            details={"path": str(checkpoint_path), "schema_version": observed_schema},
        )

    try:
        return ConformerBatchCheckpoint.model_validate(payload)
    except Exception as exc:
        raise ConformerBatchIOError(
            f"Checkpoint '{checkpoint_path}' is invalid.",
            details={"path": str(checkpoint_path), "operation": "validate"},
        ) from exc


def write_conformer_batch_checkpoint(path: Path, checkpoint: ConformerBatchCheckpoint) -> Path:
    checkpoint_path = path.resolve()
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    payload = checkpoint.model_dump_json(indent=2).encode("utf-8")
    return atomic_write_bytes(checkpoint_path, payload)


def ensure_checkpoint_matches_inputs(
    checkpoint: ConformerBatchCheckpoint,
    *,
    records: tuple[ConformerBatchParent, ...],
    config: ConformerBatchConfig,
) -> None:
    expected_input_hash = hash_conformer_batch_inputs(records)
    expected_config_hash = hash_conformer_batch_config(config)
    if checkpoint.schema_version != CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION:
        raise ConformerBatchCheckpointMismatchError(
            "Checkpoint schema version does not match the current resumable shard format.",
            details={
                "expected": CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION,
                "observed": checkpoint.schema_version,
            },
        )
    if checkpoint.seed_rule_version != CONFORMER_BATCH_SEED_RULE_VERSION:
        raise ConformerBatchCheckpointMismatchError(
            "Checkpoint seed-rule version does not match the current batch implementation.",
            details={
                "expected": CONFORMER_BATCH_SEED_RULE_VERSION,
                "observed": checkpoint.seed_rule_version,
            },
        )
    if checkpoint.input_sha256 != expected_input_hash:
        raise ConformerBatchCheckpointMismatchError(
            "Checkpoint input hash does not match the current input records.",
            details={"expected": expected_input_hash, "observed": checkpoint.input_sha256},
        )
    if checkpoint.config_sha256 != expected_config_hash:
        raise ConformerBatchCheckpointMismatchError(
            "Checkpoint config hash does not match the current conformer settings.",
            details={"expected": expected_config_hash, "observed": checkpoint.config_sha256},
        )
    if len(checkpoint.shard_evidence) != len(checkpoint.completed_parent_uuids):
        raise ConformerBatchCheckpointMismatchError(
            "Checkpoint shard evidence is missing or incomplete for completed parents.",
            details={
                "completed_parent_count": len(checkpoint.completed_parent_uuids),
                "shard_evidence_count": len(checkpoint.shard_evidence),
            },
        )


def atomic_write_bytes(destination: Path, payload: bytes) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w+b",
        delete=False,
        dir=destination.parent,
        prefix=f".{destination.stem}_",
        suffix=destination.suffix,
    ) as handle:
        temp_path = Path(handle.name)

    try:
        with temp_path.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(destination)
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise ConformerBatchIOError(
            f"Failed to write '{destination}'.",
            details={"path": str(destination), "operation": "write"},
        ) from exc
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise

    return destination


__all__ = [
    "atomic_write_bytes",
    "build_conformer_batch_checkpoint",
    "canonical_json_sha256",
    "ensure_checkpoint_matches_inputs",
    "hash_conformer_batch_config",
    "hash_conformer_batch_inputs",
    "read_conformer_batch_checkpoint",
    "write_conformer_batch_checkpoint",
]
