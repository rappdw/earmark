"""The /v1 routes: transcription for programs, with no delivery.

``build_router`` includes this router, so every path is behind the bearer middleware. A
/v1 job never sends mail or a push, and /v1 shows only its own jobs: a mail job's id is 404.
"""

import logging
from collections.abc import Mapping, Sequence
from functools import partial
from typing import Annotated, Any, Final

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from earmark.api.auth import UNAUTHORIZED_DETAIL, WWW_AUTHENTICATE, token_principal
from earmark.api.schemas import V1Accepted, V1JobView, V1Warm, V1Whoami, v1_job_view
from earmark.api.upload import UploadRejected, log_rejection, receive_files, receive_upload
from earmark.artifacts import ArtifactStore
from earmark.fetch import limit_text, media_type
from earmark.jobs import Enqueued, JobActiveError, JobNotFoundError
from earmark.models import (
    CALL_FILE_FIELDS,
    CALL_FORM_FIELDS,
    LINK_FIELDS,
    SUMMARY_FIELDS,
    V1_FORM_FIELDS,
    CallFields,
    LinkFields,
    Principal,
    SummaryFields,
    V1UploadFields,
)
from earmark.resolve.apple import UnsupportedUrlError
from earmark.staging import StagedUpload, Staging
from earmark.submission import Intake
from earmark.summarize.base import Warmer
from earmark.transcripts import JOB_NOT_FOUND, JSON_MEDIA_TYPE, TranscriptUnavailable
from earmark.v1_jobs import (
    CALL_ONLY_MULTIPART,
    LINK_BODY_TOO_LARGE,
    LINK_MAX_BODY_BYTES,
    LINK_MISSING_BODY,
    LINK_ONLY_JSON,
    STILL_ACTIVE,
    SUMMARIES_OFF,
    SUMMARY_BODY_TOO_LARGE,
    SUMMARY_MISSING_BODY,
    SUMMARY_ONLY_JSON,
    TRANSCRIPT_TOO_LONG,
    V1_ONLY_MULTIPART,
    SummaryLimits,
    V1TranscriptFormat,
    delete_message,
    purge_job,
    read_v1_summary,
    read_v1_transcript,
    v1_job,
)

logger = logging.getLogger(__name__)

API_V1_VERSION: Final = "1.5"
_UNAVAILABLE_STATUS: Final = {"not_ready": 409, "gone": 410, "unreadable": 500}
_NO_STORE: Final = {"Cache-Control": "no-store"}


def _validation_detail(
    exc: ValidationError, body_fields: Sequence[str], missing_body: str | None = None
) -> str:
    from earmark.api.app import describe_validation_errors

    errors: list[Mapping[str, Any]] = [
        {**e, "loc": ("body", *e.get("loc", ()))}
        for e in exc.errors(include_input=False, include_url=False)
    ]
    if missing_body is None:
        return describe_validation_errors(errors, body_fields=body_fields)
    return describe_validation_errors(errors, body_fields=body_fields, missing_body=missing_body)


def _principal(request: Request) -> Principal:
    principal = token_principal(request)
    if principal is None:  # unreachable behind the middleware
        raise HTTPException(
            status_code=401,
            detail=UNAUTHORIZED_DETAIL,
            headers={"WWW-Authenticate": WWW_AUTHENTICATE},
        )
    return principal


def build_v1_router(
    intake: Intake,
    *,
    artifacts: ArtifactStore,
    max_upload_bytes: int,
    summaries: SummaryLimits | None = None,
    warmer: Warmer | None = None,
) -> APIRouter:
    """A standalone router holding the /v1 routes (full paths, ``/v1/...``)."""
    router = APIRouter()
    add_v1_routes(
        router,
        intake,
        artifacts=artifacts,
        max_upload_bytes=max_upload_bytes,
        summaries=summaries,
        warmer=warmer,
    )
    return router


def add_v1_routes(
    router: APIRouter,
    intake: Intake,
    *,
    artifacts: ArtifactStore,
    max_upload_bytes: int,
    summaries: SummaryLimits | None = None,
    warmer: Warmer | None = None,
) -> None:
    """Register the /v1 routes on ``router`` itself. FastAPI's ``include_router`` keeps a
    nested router as one lazy entry, which hides the routes from ``router.routes``."""
    store = intake.store
    staging: Staging = intake.staging

    async def submit(request: Request) -> Enqueued:
        try:
            received = await receive_upload(
                request.headers,
                request.stream(),
                staging,
                max_file_bytes=max_upload_bytes,
                text_fields=V1_FORM_FIELDS,
            )
        except UploadRejected as exc:
            log_rejection(exc)
            raise HTTPException(status_code=exc.status, detail=exc.detail) from None
        writer = received.writer
        try:
            try:
                fields = V1UploadFields.model_validate(received.fields)
            except ValidationError as exc:
                raise HTTPException(
                    status_code=422, detail=_validation_detail(exc, ("file", *V1_FORM_FIELDS))
                ) from None
            staged = await run_in_threadpool(writer.commit)
        except BaseException:
            await run_in_threadpool(writer.abort)
            raise
        return await run_in_threadpool(
            partial(intake.submit_v1, fields, staged, principal=_principal(request))
        )

    @router.post("/v1/transcriptions", status_code=202)
    async def transcriptions(request: Request) -> Response:
        if media_type(request.headers.get("content-type")) != "multipart/form-data":
            raise HTTPException(status_code=415, detail=V1_ONLY_MULTIPART)
        try:
            enqueued = await submit(request)
        except ClientDisconnect:
            logger.info("client disconnected during the request")
            return Response(status_code=400)  # nobody is listening
        job = enqueued.job
        body = V1Accepted(job_id=job.id, status=job.status)
        return JSONResponse(
            body.model_dump(mode="json"),
            status_code=202,
            headers={"Location": f"/v1/jobs/{job.id}"},
        )

    async def submit_call(request: Request) -> Enqueued:
        try:
            received = await receive_files(
                request.headers,
                request.stream(),
                staging,
                max_file_bytes=max_upload_bytes,
                file_fields=CALL_FILE_FIELDS,
                text_fields=CALL_FORM_FIELDS,
            )
        except UploadRejected as exc:
            log_rejection(exc)
            raise HTTPException(status_code=exc.status, detail=exc.detail) from None
        committed: list[StagedUpload] = []
        try:
            try:
                fields = CallFields.model_validate(received.fields)
            except ValidationError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=_validation_detail(exc, (*CALL_FILE_FIELDS, *CALL_FORM_FIELDS)),
                ) from None
            near = await run_in_threadpool(received.writers["near"].commit)
            committed.append(near)
            far = await run_in_threadpool(received.writers["far"].commit)
            committed.append(far)
        except BaseException:
            for writer in received.writers.values():
                await run_in_threadpool(writer.abort)
            for staged in committed:
                await run_in_threadpool(staging.release_staged, staged)
            raise
        return await run_in_threadpool(
            partial(intake.submit_call, fields, near, far, principal=_principal(request))
        )

    @router.post("/v1/calls", status_code=202)
    async def calls(request: Request) -> Response:
        if media_type(request.headers.get("content-type")) != "multipart/form-data":
            raise HTTPException(status_code=415, detail=CALL_ONLY_MULTIPART)
        try:
            enqueued = await submit_call(request)
        except ClientDisconnect:
            logger.info("client disconnected during the request")
            return Response(status_code=400)  # nobody is listening
        job = enqueued.job
        body = V1Accepted(job_id=job.id, status=job.status)
        return JSONResponse(
            body.model_dump(mode="json"),
            status_code=202,
            headers={"Location": f"/v1/jobs/{job.id}"},
        )

    async def read_link_body(request: Request) -> LinkFields:
        too_large = HTTPException(status_code=413, detail=LINK_BODY_TOO_LARGE)
        declared = request.headers.get("content-length", "").strip()
        if declared.isascii() and declared.isdigit() and int(declared) > LINK_MAX_BODY_BYTES:
            raise too_large
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > LINK_MAX_BODY_BYTES:
                raise too_large
        if not body:
            raise HTTPException(status_code=422, detail=LINK_MISSING_BODY)
        try:
            return LinkFields.model_validate_json(bytes(body))
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail=_validation_detail(exc, LINK_FIELDS, LINK_MISSING_BODY)
            ) from None

    @router.post("/v1/links", status_code=202)
    async def links(request: Request) -> Response:
        # No outbound request here: the worker resolves and downloads.
        if media_type(request.headers.get("content-type")) != "application/json":
            raise HTTPException(status_code=415, detail=LINK_ONLY_JSON)
        try:
            fields = await read_link_body(request)
            principal = _principal(request)
            try:
                enqueued = await run_in_threadpool(
                    partial(intake.submit_link, fields, principal=principal)
                )
            except UnsupportedUrlError as exc:
                raise HTTPException(status_code=422, detail=exc.message) from None
        except ClientDisconnect:
            logger.info("client disconnected during the request")
            return Response(status_code=400)  # nobody is listening
        job = enqueued.job
        body = V1Accepted(job_id=job.id, status=job.status)
        return JSONResponse(
            body.model_dump(mode="json"),
            status_code=202,
            headers={"Location": f"/v1/jobs/{job.id}"},
        )

    @router.get("/v1/whoami")
    def whoami(request: Request) -> JSONResponse:
        body = V1Whoami(label=_principal(request).label, api_version=API_V1_VERSION)
        return JSONResponse(body.model_dump(mode="json"), headers=_NO_STORE)

    async def read_summary_body(request: Request, limits: SummaryLimits) -> SummaryFields:
        limit = limits.max_body_bytes
        too_large = HTTPException(
            status_code=413, detail=SUMMARY_BODY_TOO_LARGE.format(limit=limit_text(limit))
        )
        declared = request.headers.get("content-length", "").strip()
        if declared.isascii() and declared.isdigit() and int(declared) > limit:
            raise too_large
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                raise too_large
        if not body:
            raise HTTPException(status_code=422, detail=SUMMARY_MISSING_BODY)
        try:
            fields = SummaryFields.model_validate_json(bytes(body))
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=_validation_detail(exc, SUMMARY_FIELDS, SUMMARY_MISSING_BODY),
            ) from None
        if len(fields.transcript) > limits.max_transcript_chars:
            raise HTTPException(
                status_code=422,
                detail=TRANSCRIPT_TOO_LONG.format(n=limits.max_transcript_chars),
            )
        return fields

    @router.post("/v1/summaries", status_code=202)
    async def post_summary(request: Request) -> Response:
        if summaries is None:
            raise HTTPException(status_code=503, detail=SUMMARIES_OFF)
        if media_type(request.headers.get("content-type")) != "application/json":
            raise HTTPException(status_code=415, detail=SUMMARY_ONLY_JSON)
        try:
            fields = await read_summary_body(request, summaries)
            principal = _principal(request)
            enqueued = await run_in_threadpool(
                partial(intake.submit_summary, fields, principal=principal)
            )
        except ClientDisconnect:
            logger.info("client disconnected during the request")
            return Response(status_code=400)  # nobody is listening
        job = enqueued.job
        body = V1Accepted(job_id=job.id, status=job.status)
        return JSONResponse(
            body.model_dump(mode="json"),
            status_code=202,
            headers={"Location": f"/v1/jobs/{job.id}"},
        )

    @router.post("/v1/summaries/warm", status_code=202)
    async def warm_summaries(request: Request) -> Response:
        # The body is never read, at any status. The answer is a constant of the warmer: it
        # does not depend on whether a load is under way or on how the last one went.
        if warmer is None:
            raise HTTPException(status_code=503, detail=SUMMARIES_OFF)
        label = _principal(request).label
        state = warmer.state
        logger.info("summary model warm-up for %s: %s", label, state)
        background = BackgroundTask(warmer.start, label) if state == "loading" else None
        return JSONResponse(
            V1Warm(state=state).model_dump(mode="json"),
            status_code=202,
            headers=_NO_STORE,
            background=background,
        )

    @router.get("/v1/jobs/{job_id}/summary")
    def get_summary(job_id: str, request: Request) -> Response:
        job = v1_job(store, job_id, owner=_principal(request).owner)
        if job is None:
            raise HTTPException(status_code=404, detail=JOB_NOT_FOUND)
        try:
            data = read_v1_summary(job, artifacts)
        except TranscriptUnavailable as exc:
            logger.info("job %s: no /v1 summary: %s", job.id, exc.reason)
            raise HTTPException(
                status_code=_UNAVAILABLE_STATUS[exc.reason], detail=exc.detail
            ) from None
        logger.info("job %s: /v1 summary served", job.id)
        return Response(content=data, media_type=JSON_MEDIA_TYPE, headers=_NO_STORE)

    @router.get("/v1/jobs/{job_id}")
    def get_job(job_id: str, request: Request) -> JSONResponse:
        job = v1_job(store, job_id, owner=_principal(request).owner)
        if job is None:
            raise HTTPException(status_code=404, detail=JOB_NOT_FOUND)
        return JSONResponse(v1_job_view(job).model_dump(mode="json"), headers=_NO_STORE)

    @router.get("/v1/jobs/{job_id}/transcript")
    def get_transcript(
        job_id: str,
        request: Request,
        fmt: Annotated[V1TranscriptFormat, Query(alias="format")] = "json",
    ) -> Response:
        job = v1_job(store, job_id, owner=_principal(request).owner)
        if job is None:
            raise HTTPException(status_code=404, detail=JOB_NOT_FOUND)
        try:
            found = read_v1_transcript(job, artifacts, fmt)
        except TranscriptUnavailable as exc:
            logger.info("job %s: no /v1 transcript as %s: %s", job.id, fmt, exc.reason)
            raise HTTPException(
                status_code=_UNAVAILABLE_STATUS[exc.reason], detail=exc.detail
            ) from None
        logger.info("job %s: /v1 transcript served as %s", job.id, fmt)
        return Response(content=found.data, media_type=found.media_type, headers=_NO_STORE)

    @router.delete("/v1/jobs/{job_id}")
    def delete_job(job_id: str, request: Request) -> JSONResponse:
        owner = _principal(request).owner
        try:
            purged = purge_job(store, artifacts, staging, job_id, owner=owner)
        except JobNotFoundError:
            raise HTTPException(status_code=404, detail=JOB_NOT_FOUND) from None
        except JobActiveError as exc:
            raise HTTPException(
                status_code=409, detail=STILL_ACTIVE.format(status=exc.job.status)
            ) from None
        except OSError as exc:
            job = v1_job(store, job_id, owner=owner)
            logger.error("job %s: could not delete the files: %s", job_id, type(exc).__name__)
            raise HTTPException(status_code=500, detail=delete_message(job)) from None
        view: V1JobView = v1_job_view(purged)
        return JSONResponse(view.model_dump(mode="json"), headers=_NO_STORE)
