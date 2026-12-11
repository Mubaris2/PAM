"""The confirmation that follows a reconnect.

The spec is explicit about this scenario, and it is a specific request from
the user rather than a general principle: when a device comes back and
verification restores some copies to healthy, some sources may have become
eligible for deletion. The user asked for **one** Yes/No confirmation for
that batch — not one prompt per file.

So this module collects everything that became eligible and presents a
single decision. It deliberately does *not* delete anything on its own: a
reconnect that restores copies is not the same as authorisation to wipe the
originals.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from pam.deletion.eligibility import DeletionCandidate, EligibilityCalculator
from pam.deletion.workflow import (
    ConfirmationRequired,
    DeletionOutcome,
    DeletionStatus,
    DeletionWorkflow,
)

logger = logging.getLogger(__name__)


@dataclass
class ReconnectDecision:
    """What the user is being asked, in one decision."""

    prompt: str
    candidates: list[DeletionCandidate] = field(default_factory=list)
    storage_ids: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.candidates

    @property
    def count(self) -> int:
        return len(self.candidates)


class ReconnectWorkflow:
    """Turns a reconnect into one clear Yes/No question."""

    def __init__(
        self,
        connection,
        deletion: DeletionWorkflow | None = None,
        calculator: EligibilityCalculator | None = None,
    ):
        self.connection = connection
        self.calculator = calculator or EligibilityCalculator(connection)
        self.deletion = deletion or DeletionWorkflow(
            connection, calculator=self.calculator
        )

    # -- building the question -------------------------------------------

    def prepare(
        self, storage_ids: list[str], before: set[str] | None = None
    ) -> ReconnectDecision:
        """Work out what became eligible after storage came back.

        ``before`` is the set of media ids that were eligible *before* the
        reconnect, so the question is about what is **newly** eligible. A
        source that was already a candidate is not re-offered.
        """
        if before is None:
            before = self._eligible_ids()

        candidates = [
            candidate
            for candidate in self.deletion.candidates()
            if candidate.media_id not in before
        ]

        if not candidates:
            return ReconnectDecision(
                prompt=(
                    "No source files became newly eligible for deletion "
                    "after reconnecting."
                ),
                candidates=[],
                storage_ids=list(storage_ids),
            )

        lines = [
            f"Reconnecting {len(storage_ids)} storage space(s) restored "
            f"{len(candidates)} verified independent cop"
            f"{'y' if len(candidates) == 1 else 'ies'}.",
            "",
            f"The following {len(candidates)} source file(s) now have two "
            "verified copies on independent devices:",
            "",
        ]
        for candidate in candidates:
            lines.append(f"  - {candidate.source_path}")

        lines += [
            "",
            "Delete all of these source files now?",
        ]

        return ReconnectDecision(
            prompt="\n".join(lines),
            candidates=candidates,
            storage_ids=list(storage_ids),
        )

    # -- answering it ----------------------------------------------------

    def confirm(
        self, decision: ReconnectDecision, confirmed: bool
    ) -> DeletionOutcome | None:
        """Carry out the one decision.

        ``confirmed=False`` deletes nothing and returns nothing. There is
        one answer for the whole batch, so there is no way to approve some
        files and not others here — the Deletion section handles that case.
        """
        if not confirmed:
            logger.info(
                "The user declined the reconnect-triggered deletion of %d "
                "file(s); nothing was deleted",
                decision.count,
            )
            return None

        if decision.is_empty:
            return None

        outcome = self.deletion.delete(
            candidates=decision.candidates, confirmed=True,
            reason="User confirmed deletion after reconnecting storage",
        )
        logger.info(outcome.summary())
        return outcome

    # -- convenience -----------------------------------------------------

    def _eligible_ids(self) -> set[str]:
        """The media ids that are currently eligible."""
        return {c.media_id for c in self.deletion.candidates()}

    def newly_eligible(
        self, storage_ids: list[str], before: set[str] | None = None
    ) -> list[DeletionCandidate]:
        """The sources that became eligible after the reconnect."""
        return self.prepare(storage_ids, before).candidates


__all__ = [
    "ConfirmationRequired",
    "DeletionOutcome",
    "DeletionStatus",
    "ReconnectDecision",
    "ReconnectWorkflow",
]