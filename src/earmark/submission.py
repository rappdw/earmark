"""Turn a validated request into a queued job. Shared by the API and the CLI.

Replaces the old ingest module. The recipient is checked before anything is enqueued, and an
upload's staged file is owned by ``submit_upload`` from the moment it is called.
"""

import logging
from dataclasses import dataclass

from earmark.jobs import Enqueued, JobStore, NewJob
from earmark.models import (
    OPERATOR_OWNER,
    OPERATOR_PRINCIPAL,
    CallFields,
    LinkFields,
    Principal,
    SummaryFields,
    TranscriptionRequest,
    UploadFields,
    V1UploadFields,
    summary_input_bytes,
)
from earmark.recipients import RecipientPolicy, mask_address
from earmark.sources import link_subject, parse_source_url
from earmark.staging import StagedUpload, Staging

logger = logging.getLogger(__name__)


def _for(principal: Principal) -> str:
    """The enqueue line's ending: nothing for the operator, else the person's label."""
    return "" if principal.owner == OPERATOR_OWNER else f" for {principal.label}"


@dataclass(frozen=True, slots=True)
class Intake:
    store: JobStore
    policy: RecipientPolicy
    staging: Staging

    def check_recipient(self, to: str, /) -> None:
        """Raise ``RecipientRefused`` unless the normalised address is allowed."""
        self.policy.check(to)

    def submit_url(self, request: TranscriptionRequest, /) -> Enqueued:
        """Check the recipient, classify the URL, enqueue. Raises ``UnsupportedUrlError``."""
        self.check_recipient(request.to)
        parsed = parse_source_url(request.url)
        enqueued = self.store.enqueue(
            NewJob(
                source=parsed.source,
                to=request.to,
                instructions=request.instructions,
                title=request.title,
                url=parsed.url,
                shared_at=request.timestamp,
            )
        )
        self._log(enqueued, link_subject(parsed), request.to, request.instructions)
        return enqueued

    def submit_link(
        self, fields: LinkFields, /, *, principal: Principal = OPERATOR_PRINCIPAL
    ) -> Enqueued:
        """Classify the link and enqueue a delivery-free link job. Raises
        ``UnsupportedUrlError``. No recipient check: nothing is sent."""
        parsed = parse_source_url(fields.url)
        enqueued = self.store.enqueue(
            NewJob(
                source=parsed.source,
                to=None,
                url=parsed.url,
                delivery="none",
                initial_prompt=fields.initial_prompt,
                language=fields.language,
                owner=principal.owner,
            )
        )
        logger.info(
            "enqueued job %s: link: %s, no delivery (created=%s)%s",
            enqueued.job.id,
            link_subject(parsed),
            enqueued.created,
            _for(principal),
        )
        return enqueued

    def submit_upload(
        self, fields: UploadFields, staged: StagedUpload, *, upload_name: str | None
    ) -> Enqueued:
        """Enqueue an upload. Deletes ``staged`` when this raises or finds an existing job."""
        try:
            self.check_recipient(fields.to)
            enqueued = self.store.enqueue(
                NewJob(
                    source="upload",
                    to=fields.to,
                    instructions=fields.instructions,
                    title=fields.title,
                    upload_file=staged.name,
                    upload_name=upload_name,
                    content_sha256=staged.sha256,
                    shared_at=fields.timestamp,
                )
            )
        except BaseException:
            self.staging.release_staged(staged)
            raise
        if not enqueued.created:
            self.staging.release_staged(staged)
        self._log(enqueued, f"upload of {staged.size} bytes", fields.to, fields.instructions)
        return enqueued

    def submit_v1(
        self,
        fields: V1UploadFields,
        staged: StagedUpload,
        /,
        *,
        principal: Principal = OPERATOR_PRINCIPAL,
    ) -> Enqueued:
        """Enqueue a delivery-free upload. Deletes ``staged`` when this raises or finds an
        existing job. No recipient check: nothing is sent."""
        try:
            enqueued = self.store.enqueue(
                NewJob(
                    source="upload",
                    to=None,
                    upload_file=staged.name,
                    upload_name=None,
                    content_sha256=staged.sha256,
                    delivery="none",
                    initial_prompt=fields.initial_prompt,
                    language=fields.language,
                    owner=principal.owner,
                )
            )
        except BaseException:
            self.staging.release_staged(staged)
            raise
        if not enqueued.created:
            self.staging.release_staged(staged)
        logger.info(
            "enqueued job %s: upload of %d bytes, no delivery (created=%s)%s",
            enqueued.job.id,
            staged.size,
            enqueued.created,
            _for(principal),
        )
        return enqueued

    def submit_call(
        self,
        fields: CallFields,
        near: StagedUpload,
        far: StagedUpload,
        /,
        *,
        principal: Principal = OPERATOR_PRINCIPAL,
    ) -> Enqueued:
        """Enqueue a call. Deletes both staged files when this raises or finds an existing
        job. No recipient check: nothing is sent."""
        try:
            enqueued = self.store.enqueue(
                NewJob(
                    kind="call",
                    source="upload",
                    to=None,
                    upload_file=near.name,
                    upload_name=None,
                    content_sha256=near.sha256,
                    far_upload_file=far.name,
                    far_content_sha256=far.sha256,
                    harmonize=fields.harmonize,
                    delivery="none",
                    initial_prompt=fields.initial_prompt,
                    language=fields.language,
                    owner=principal.owner,
                )
            )
        except BaseException:
            self.staging.release_staged(near)
            self.staging.release_staged(far)
            raise
        if not enqueued.created:
            self.staging.release_staged(near)
            self.staging.release_staged(far)
        logger.info(
            "enqueued job %s: call of %d and %d bytes, harmonize %s, no delivery (created=%s)%s",
            enqueued.job.id,
            near.size,
            far.size,
            "on" if fields.harmonize else "off",
            enqueued.created,
            _for(principal),
        )
        return enqueued

    def submit_summary(
        self, fields: SummaryFields, /, *, principal: Principal = OPERATOR_PRINCIPAL
    ) -> Enqueued:
        """Stage the input and enqueue a summary job. Deletes the staged file when this
        raises or finds an existing job. No recipient check: nothing is sent."""
        staged = self.staging.stage_document(summary_input_bytes(fields), "json")
        try:
            enqueued = self.store.enqueue(
                NewJob(
                    kind="summary",
                    source="upload",
                    to=None,
                    upload_file=staged.name,
                    upload_name=None,
                    content_sha256=staged.sha256,
                    delivery="none",
                    owner=principal.owner,
                )
            )
        except BaseException:
            self.staging.release_staged(staged)
            raise
        if not enqueued.created:
            self.staging.release_staged(staged)
        logger.info(
            "enqueued job %s: summary of %d transcript and %d instructions characters, "
            "no delivery (created=%s)%s",
            enqueued.job.id,
            len(fields.transcript),
            len(fields.instructions),
            enqueued.created,
            _for(principal),
        )
        return enqueued

    @staticmethod
    def _log(enqueued: Enqueued, subject: str, to: str, instructions: str) -> None:
        logger.info(
            "enqueued job %s: %s, to %s, instructions %s (created=%s)",
            enqueued.job.id,
            subject,
            mask_address(to),
            "given" if instructions else "none",
            enqueued.created,
        )
