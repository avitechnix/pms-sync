import rentlive_sync
import workflows
from dataclasses import fields
from datetime import datetime, timezone
from domain import models
from lakeside import client
from services.change_log import ChangeRecorder
from services import lease_store
from services import normalizer
from services.validation import property_today, validate_snapshot
from uuid import uuid4


class SyncService:
    """Service responsible for synchronizing data between Lakeside and RentLive."""

    def __init__(
        self,
        change_recorder: ChangeRecorder,
        lakeside_client: client.LakesideClient,
        lease_store_service: lease_store.LeaseStore,
        rentlive_sync_service: rentlive_sync.RentLiveSync,
        workflow_service: workflows.WorkflowService,
    ):
        self._change_recorder = change_recorder
        self._lakeside_client = lakeside_client
        self._lease_store = lease_store_service
        self._rentlive_sync_svc = rentlive_sync_service
        self._sync_runs: list[models.SyncRun] = []
        self._properties: dict[str, models.Property] = {}
        self._workflow_service = workflow_service

    def run(self, source: str) -> models.SyncRun:
        """Runs the synchronization process.

        Args:
            source (str): The source from which to fetch the snapshot.

        Returns:
            SyncRun: An object containing details about the synchronization run.
        """
        run_id = str(uuid4())
        snapshot_dict = self._lakeside_client.fetch_snapshot(source)
        normalization_issues = []
        snapshot = normalizer.normalize(snapshot_dict, normalization_issues)
        validate_snapshot(snapshot)
        self._properties[snapshot.property.remote_id] = snapshot.property

        self._rentlive_sync_svc.upsert_units(
            snapshot.property.remote_id, snapshot.units, run_id
        )

        filtered_residents = self._rentlive_sync_svc.prepare_residents(
            snapshot.property.remote_id,
            snapshot.residents,
            property_today(snapshot),
            normalization_issues,
        )

        self._rentlive_sync_svc.upsert_residents(
            snapshot.property.remote_id, filtered_residents, run_id
        )

        self._lease_store.store_leases_and_memberships(
            snapshot.property,
            snapshot.leases,
            snapshot.residents,
            run_id,
            normalization_issues,
        )

        count_move_outs = self._workflow_service.process_move_outs(
            snapshot.property.remote_id,
            snapshot.property,
            filtered_residents,
            property_today(snapshot),
            run_id,
        )

        conflicting_units = self._workflow_service.find_conflicting_move_ins(
            snapshot.property.remote_id,
            filtered_residents,
            property_today(snapshot),
            normalization_issues,
        )

        count_move_ins = self._workflow_service.process_move_ins(
            snapshot.property.remote_id,
            snapshot.property,
            filtered_residents,
            property_today(snapshot),
            run_id,
            conflicting_units,
        )

        self._change_recorder.record_flagged_issues(
            snapshot.property.remote_id,
            normalization_issues,
            run_id,
        )

        sync_run = models.SyncRun(
            id=run_id,
            source=source,
            generated_at=snapshot.generated_at,
            ran_at=datetime.now(timezone.utc),
            units_upserted=len(snapshot.units),
            residents_upserted=len(filtered_residents),
            move_ins=count_move_ins,
            move_outs=count_move_outs,
            skipped=len(snapshot.residents) - len(filtered_residents),
            flagged=len(normalization_issues),
        )
        self._finalize_run(sync_run)

        return sync_run

    def _finalize_run(self, sync_run: models.SyncRun) -> None:
        """Store the completed synchronization run."""
        self._sync_runs.append(sync_run)

    def get_sync_runs(self) -> list[models.SyncRun]:
        """Return synchronization runs newest first."""
        return list(reversed(self._sync_runs))

    def get_property(self, property_id: str) -> models.Property | None:
        """Return a normalized property by remote ID."""
        return self._properties.get(property_id)

    def get_properties(self) -> list[models.Property]:
        """Return normalized properties."""
        return list(self._properties.values())
