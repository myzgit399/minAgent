"""Artifact management (PAF §6.5).

Small payloads stay inline on the artifact row so the SSE stream and the API
are self-sufficient.  Anything above :data:`INLINE_LIMIT` is spilled to
``<HERMES_HOME>/engines/artifacts/<task_id>/`` and referenced by ``path`` —
a 5 MB diff or a build log must never travel through the Gateway twice.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import List, Optional

from engines.protocol.models import Artifact, ArtifactKind

#: 64 KiB.  Above this the body goes to disk and only the reference is stored.
INLINE_LIMIT = 64 * 1024

_EXTENSIONS = {
    ArtifactKind.TASK_PLAN: ".plan.md",
    ArtifactKind.CODE_DIFF: ".diff",
    ArtifactKind.MODIFIED_FILES: ".files.json",
    ArtifactKind.BUILD_LOG: ".build.log",
    ArtifactKind.TEST_REPORT: ".test.json",
    ArtifactKind.ERROR_REPORT: ".error.json",
    ArtifactKind.REVIEW_REPORT: ".review.md",
    ArtifactKind.FINAL_REPORT: ".report.md",
    ArtifactKind.LOG: ".log",
    ArtifactKind.FILE: ".txt",
}


def default_artifacts_root() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / "engines" / "artifacts"


class ArtifactStore:
    """Persist artifacts, spilling large bodies to disk."""

    def __init__(self, store, *, root: Optional[Path] = None) -> None:
        self._store = store
        self.root = Path(root) if root is not None else default_artifacts_root()

    def record(self, artifact: Artifact) -> Artifact:
        """Persist an artifact an *engine* built, filling hash/size and spilling if large.

        Engines should not have to compute a digest or know the spill threshold;
        the Gateway owns artifact storage (PAF §6.5).
        """
        data = artifact.content.encode("utf-8")
        artifact.sha256 = hashlib.sha256(data).hexdigest()
        artifact.size = len(data)
        if len(data) > INLINE_LIMIT and not artifact.path:
            directory = self.root / artifact.task_id
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{artifact.artifact_id}{_EXTENSIONS.get(artifact.kind, '.txt')}"
            path.write_text(artifact.content, encoding="utf-8")
            artifact.path = str(path)
            artifact.content = ""
            artifact.metadata.setdefault("spilled", True)
        self._store.add_artifact(artifact)
        return artifact

    def save(
        self,
        *,
        task_id: str,
        kind: ArtifactKind,
        content: str,
        media_type: str = "text/plain",
        title: str = "",
        metadata: Optional[dict] = None,
    ) -> Artifact:
        """Record one artifact, with ``sha256``/``size`` always filled in."""
        data = content.encode("utf-8")
        artifact = Artifact(
            task_id=task_id,
            kind=kind,
            media_type=media_type,
            title=title or kind.value,
            sha256=hashlib.sha256(data).hexdigest(),
            size=len(data),
            metadata=dict(metadata or {}),
        )

        if len(data) <= INLINE_LIMIT:
            artifact.content = content
        else:
            directory = self.root / task_id
            directory.mkdir(parents=True, exist_ok=True)
            suffix = _EXTENSIONS.get(kind, ".txt")
            path = directory / f"{artifact.artifact_id}{suffix}"
            path.write_text(content, encoding="utf-8")
            artifact.path = str(path)
            artifact.metadata.setdefault("spilled", True)

        self._store.add_artifact(artifact)
        return artifact

    def get(self, artifact_id: str) -> Optional[Artifact]:
        return self._store.get_artifact(artifact_id)

    def list_for_task(self, task_id: str) -> List[Artifact]:
        return self._store.list_artifacts(task_id)

    def read_body(self, artifact: Artifact) -> str:
        """Inline content, or the spilled file's text.

        A missing spill file is a *store* bug, not a client error, so it raises
        instead of pretending the artifact is empty.
        """
        if artifact.content:
            return artifact.content
        if not artifact.path:
            return ""
        path = Path(artifact.path)
        if not path.exists():
            raise FileNotFoundError(f"artifact body missing on disk: {artifact.path}")
        return path.read_text(encoding="utf-8")
