"""A /v1 env with helpers for POST /v1/calls: the real API and worker over the fakes."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any

from earmark.fakes import FakeBackends, FakeTranscriber, make_fake_backends
from earmark.models import Job, Segment, content_key
from earmark.pipeline.stages import Backends
from tests.factories import T0
from tests.v1_env import V1Env, v1_env


def key(data: bytes) -> str:
    """The episode key of these audio bytes."""
    return content_key(sha256(data).hexdigest())


class CallEnv(V1Env):
    def post_call(
        self,
        near: bytes | None,
        far: bytes | None,
        *,
        near_name: str = "near.wav",
        far_name: str = "far.wav",
        content_type: str = "audio/wav",
        far_content_type: str | None = None,
        extra_files: Sequence[tuple[str, bytes]] = (),
        headers: dict[str, str] | None = None,
        **fields: Any,
    ) -> Any:
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        if near is not None:
            files.append(("near", (near_name, near, content_type)))
        if far is not None:
            files.append(("far", (far_name, far, far_content_type or content_type)))
        files.extend((name, ("x.wav", data, content_type)) for name, data in extra_files)
        return self.client.post("/v1/calls", files=files, data=fields, headers=headers)

    def submit_call(self, near: bytes, far: bytes, **kwargs: Any) -> str:
        response = self.post_call(near, far, **kwargs)
        assert response.status_code == 202, response.text
        return str(response.json()["job_id"])

    def files(self) -> list[str]:
        return sorted(
            str(p.relative_to(self.data_dir))
            for p in self.data_dir.rglob("*")
            if p.is_file() and not p.name.startswith("earmark.db")
        )


def scripted(
    data_dir: Path,
    *,
    near: tuple[bytes, Sequence[Segment]] | None = None,
    far: tuple[bytes, Sequence[Segment]] | None = None,
    languages: Mapping[bytes, str] | None = None,
) -> FakeBackends:
    """Fakes whose transcriber answers per audio: ``(bytes, segments)`` for each channel."""
    fakes = make_fake_backends(data_dir)
    scripts = {key(data): segs for data, segs in (c for c in (near, far) if c is not None)}
    fakes.transcriber = FakeTranscriber(
        fakes.artifacts,
        scripts=scripts,
        languages={key(data): lang for data, lang in (languages or {}).items()},
    )
    return fakes


@contextmanager
def call_env(
    tmp_path: Path,
    *,
    fakes: FakeBackends | None = None,
    backends_hook: Callable[[Backends], Backends] | None = None,
    **kwargs: Any,
) -> Iterator[CallEnv]:
    with v1_env(tmp_path, fakes=fakes, backends_hook=backends_hook, **kwargs) as base:
        yield CallEnv(base.env, base.client, base.data_dir)


def make_call_job(**overrides: Any) -> Job:
    """A queued call job with fixed ids and hashes."""
    fields: dict[str, Any] = {
        "id": "c" * 32,
        "kind": "call",
        "status": "queued",
        "source": "upload",
        "url": None,
        "delivery": "none",
        "upload_file": "1" * 32 + ".wav",
        "content_sha256": "a" * 64,
        "far_upload_file": "2" * 32 + ".wav",
        "far_content_sha256": "b" * 64,
        "harmonize": True,
        "run_after": T0,
        "shared_at": T0,
        "created_at": T0,
        "updated_at": T0,
    }
    return Job.model_validate(fields | overrides)
