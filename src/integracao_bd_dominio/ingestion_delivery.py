"""Entrega persistente: estado indeterminado exige reconciliação."""
import asyncio
import hashlib
from uuid import uuid4

from integracao_bd_dominio import atomic_inbox, sync
from integracao_bd_dominio.ingestion_state import IngestionRejected


class IngestionDelivery:
    def __init__(self, state, inbox, *, allow_v3=False, receipt_directory=None, importer_uid=None):
        self.state, self.inbox, self.allow_v3 = state, inbox, allow_v3
        self.receipt_directory, self.importer_uid = receipt_directory, importer_uid

    def _deliver(self, payload, sender, nonce, request_timestamp=None):
        status = self.state.reserve(sender, nonce, payload.snapshot_id,
                                    hashlib.sha256(payload.snapshot).hexdigest(),
                                    hashlib.sha256(payload.manifest).hexdigest(),
                                    request_timestamp=request_timestamp)
        if status == 'pending':
            if self.state.is_published(payload.snapshot_id):
                return 'duplicate'
            if self._reconcile_visible(payload):
                return 'duplicate'
            raise IngestionRejected('Resultado anterior indeterminado')
        attempt = 'attempt-' + uuid4().hex
        self.state.commit_publication(payload.snapshot_id, attempt)
        atomic_inbox.publish(self.inbox, payload, allow_v3=self.allow_v3, attempt=attempt)
        self.state.confirm_publication(payload.snapshot_id, attempt)
        return 'published'

    def _reconcile_visible(self, payload):
        """Confirma somente se a tentativa completa ainda estiver disponível."""
        import os
        from pathlib import Path
        state = self.state.publication_status(payload.snapshot_id)
        if state is None or state[0] != 'committed':
            return False
        inbox = Path(self.inbox)
        info = inbox.stat()
        layout = sync.ReceiverLayout(inbox, inbox,
                                     os.getuid() if os.name != 'nt' else None,
                                     info.st_gid if os.name != 'nt' else None)
        try:
            received = sync._read_attempt_entries(layout, inbox / state[1])
        except (OSError, ValueError):
            received = None
        if received is None and self.receipt_directory is not None:
            from integracao_bd_dominio import custody_receipts
            try:
                valid = custody_receipts.verify(self.receipt_directory, self.importer_uid, state[1],
                    payload.snapshot_id, hashlib.sha256(payload.snapshot).hexdigest(),
                    hashlib.sha256(payload.manifest).hexdigest())
            except (OSError, ValueError):
                return False
            if not valid:
                return False
        elif received != (payload.snapshot_id + '.snapshot.json', payload.snapshot, payload.manifest):
            return False
        elif os.name != 'nt':
            atomic_inbox._fsync_dir(inbox)
        try:
            self.state.confirm_publication(payload.snapshot_id, state[1])
        except Exception:
            if not self.state.is_published(payload.snapshot_id):
                raise
        return True

    async def __call__(self, payload, sender, nonce):
        return await asyncio.to_thread(self._deliver, payload, sender, nonce)

    async def deliver_authenticated(self, payload, sender, nonce, request_timestamp):
        return await asyncio.to_thread(self._deliver, payload, sender, nonce, request_timestamp)
