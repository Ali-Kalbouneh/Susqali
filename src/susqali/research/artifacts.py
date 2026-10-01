"""Content-addressed, append-only research summaries, without raw account data."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import cast

from susqali.research.replay import ReplayResearchReport

_MAXIMUM_BYTES = 5_000_000


class ResearchArtifactError(RuntimeError):
    """An artifact is malformed, changed, oversized, or not durably published."""


class ResearchArtifactStore:
    def __init__(self, directory: Path) -> None:
        if not isinstance(directory, Path):
            raise ResearchArtifactError("Artifact directory must be an explicit filesystem path")
        self.directory = directory

    def append(self, report: ReplayResearchReport) -> str:
        if not isinstance(report, ReplayResearchReport):
            raise ResearchArtifactError("Only validated research reports can be published")
        payload = report.artifact_json().encode()
        if len(payload) > _MAXIMUM_BYTES:
            raise ResearchArtifactError("Research artifact exceeds the bounded schema size")
        digest = hashlib.sha256(payload).hexdigest()
        target = self.directory / f"{digest}.json"
        if target.is_symlink():
            raise ResearchArtifactError("Refusing a symbolic-link artifact")
        temporary: Path | None = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=self.directory, prefix=".research-", delete=False
            ) as output:
                temporary = Path(output.name)
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            try:
                # Atomic creation without replacing an existing artifact.
                os.link(temporary, target)
            except FileExistsError:
                if target.is_symlink():
                    raise ResearchArtifactError("Refusing a symbolic-link artifact") from None
                with target.open("rb") as existing:
                    matches = existing.read(len(payload) + 1) == payload
                if not matches:
                    raise ResearchArtifactError(
                        "Existing research artifact conflicts with its identity"
                    ) from None
            descriptor = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError as exc:
            raise ResearchArtifactError("Unable to publish the research artifact") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return digest

    def read(self, digest: str) -> dict[str, object]:
        if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
            raise ResearchArtifactError("Artifact identity must be a SHA-256 digest")
        path = self.directory / f"{digest}.json"
        if path.is_symlink():
            raise ResearchArtifactError("Refusing a symbolic-link artifact")
        try:
            with path.open("rb") as source:
                payload = source.read(_MAXIMUM_BYTES + 1)
            if len(payload) > _MAXIMUM_BYTES or hashlib.sha256(payload).hexdigest() != digest:
                raise ResearchArtifactError("Artifact checksum or size validation failed")
            value = json.loads(payload)
        except (OSError, ValueError) as exc:
            raise ResearchArtifactError("Unable to read a valid research artifact") from exc
        if (
            not isinstance(value, dict)
            or type(value.get("schema_version")) is not int
            or value.get("schema_version") != 1
            or value.get("authority") != "research"
            or value.get("promotion_available") is not False
        ):
            raise ResearchArtifactError("Unsupported research artifact schema or authority")
        return cast(dict[str, object], value)
