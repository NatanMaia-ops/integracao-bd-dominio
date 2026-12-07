"""Reserva local de ingestão. Ainda não autoriza publicação na inbox."""
import os
import re
import sqlite3
import time
from pathlib import Path
from uuid import UUID


class IngestionRejected(ValueError):
    """Reserva recusada sem divulgar os dados da entrega."""


class IngestionState:
    def __init__(self, path, *, max_nonces=100000):
        self.path = Path(path)
        if not self.path.is_absolute() or self.path.is_symlink() or not self.path.is_file():
            raise ValueError('Estado de ingestão inválido')
        if type(max_nonces) is not int or not 1 <= max_nonces <= 1000000:
            raise ValueError('Limite de ingestão inválido')
        self.max_nonces = max_nonces

    @classmethod
    def initialize(cls, path, *, max_nonces=100000):
        path = Path(path)
        if not path.is_absolute() or path.is_symlink():
            raise ValueError('Estado de ingestão inválido')
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        with sqlite3.connect(path) as db:
            db.executescript('''
                PRAGMA application_id=1229080649;
                PRAGMA user_version=1;
                CREATE TABLE deliveries (snapshot_id TEXT PRIMARY KEY, sender TEXT NOT NULL,
                    snapshot_hash TEXT NOT NULL, manifest_hash TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state='reserved'));
                CREATE TABLE nonces (sender TEXT NOT NULL, nonce TEXT NOT NULL,
                    PRIMARY KEY(sender, nonce));
                CREATE TABLE publication_intents (snapshot_id TEXT PRIMARY KEY REFERENCES deliveries(snapshot_id),
                    attempt TEXT NOT NULL UNIQUE, state TEXT NOT NULL CHECK(state='committed'));
            ''')
        return cls(path, max_nonces=max_nonces)

    def reserve(self, sender, nonce, snapshot_id, snapshot_hash, manifest_hash, *, request_timestamp=None):
        if (not isinstance(sender, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', sender)
                or any(not isinstance(x, str) or not re.fullmatch(r'[0-9a-f]{64}', x)
                       for x in (nonce, snapshot_hash, manifest_hash))):
            raise IngestionRejected('Reserva recusada')
        try:
            if str(UUID(snapshot_id)) != snapshot_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise IngestionRejected('Reserva recusada') from None
        with sqlite3.connect(self.path, timeout=5, isolation_level=None) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if db.execute('PRAGMA application_id').fetchone()[0] != 1229080649 or version not in (1, 2, 3):
                    raise IngestionRejected('Estado inválido')
                if request_timestamp is not None:
                    if version != 3 or type(request_timestamp) is not int:
                        raise IngestionRejected('Retenção não provisionada')
                    now = int(time.time())
                    floor = db.execute('SELECT last_time FROM retention_clock WHERE id=1').fetchone()[0]
                    if now < floor or abs(now - request_timestamp) > 300:
                        raise IngestionRejected('Relógio ou timestamp inválido')
                    db.execute('UPDATE retention_clock SET last_time=? WHERE id=1', (now,))
                if db.execute('SELECT count(*) FROM nonces').fetchone()[0] >= self.max_nonces:
                    raise IngestionRejected('Capacidade esgotada')
                try:
                    db.execute('INSERT INTO nonces VALUES (?, ?)', (sender, nonce))
                except sqlite3.IntegrityError:
                    raise IngestionRejected('Reserva recusada') from None
                if request_timestamp is not None:
                    db.execute('INSERT INTO nonce_expirations VALUES (?, ?, ?)',
                               (sender, nonce, max(now, request_timestamp) + 301))
                prior = db.execute('SELECT sender, snapshot_hash, manifest_hash FROM deliveries WHERE snapshot_id=?', (snapshot_id,)).fetchone()
                if prior is not None and prior != (sender, snapshot_hash, manifest_hash):
                    db.execute('COMMIT')
                    raise IngestionRejected('Reserva recusada')
                if prior is None:
                    if db.execute('SELECT count(*) FROM deliveries').fetchone()[0] >= self.max_nonces:
                        raise IngestionRejected('Capacidade de entregas esgotada')
                    db.execute("INSERT INTO deliveries VALUES (?, ?, ?, ?, 'reserved')", (snapshot_id, sender, snapshot_hash, manifest_hash))
                db.execute('COMMIT')
                return 'reserved' if prior is None else 'pending'
            except BaseException:
                if db.in_transaction:
                    db.execute('ROLLBACK')
                raise

    def commit_publication(self, snapshot_id, attempt):
        """Registra intenção durável; não comprova que o diretório foi publicado."""
        if not isinstance(attempt, str) or not re.fullmatch(r'attempt-[0-9a-f]{32}', attempt):
            raise IngestionRejected('Tentativa inválida')
        with sqlite3.connect(self.path, timeout=5, isolation_level=None) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                if db.execute('PRAGMA application_id').fetchone()[0] != 1229080649 or db.execute('PRAGMA user_version').fetchone()[0] not in (1, 2, 3):
                    raise IngestionRejected('Estado inválido')
                if db.execute('SELECT 1 FROM deliveries WHERE snapshot_id=?', (snapshot_id,)).fetchone() is None:
                    raise IngestionRejected('Reserva ausente')
                prior = db.execute('SELECT attempt FROM publication_intents WHERE snapshot_id=?', (snapshot_id,)).fetchone()
                if prior is not None and prior[0] != attempt:
                    raise IngestionRejected('Tentativa divergente')
                if prior is None:
                    db.execute("INSERT INTO publication_intents VALUES (?, ?, 'committed')", (snapshot_id, attempt))
                db.execute('COMMIT')
                return 'committed'
            except BaseException:
                if db.in_transaction:
                    db.execute('ROLLBACK')
                raise

    def publication_status(self, snapshot_id):
        with sqlite3.connect(self.path) as db:
            if db.execute('PRAGMA application_id').fetchone()[0] != 1229080649 or db.execute('PRAGMA user_version').fetchone()[0] not in (1, 2, 3):
                raise IngestionRejected('Estado inválido')
            return db.execute('SELECT state, attempt FROM publication_intents WHERE snapshot_id=?', (snapshot_id,)).fetchone()

    def migrate_publication(self):
        """Migração explícita e transacional para o protocolo de confirmação."""
        with sqlite3.connect(self.path, isolation_level=None) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                if db.execute('PRAGMA application_id').fetchone()[0] != 1229080649 or db.execute('PRAGMA user_version').fetchone()[0] not in (1, 2, 3):
                    raise IngestionRejected('Estado inválido')
                db.execute("CREATE TABLE IF NOT EXISTS publication_intents (snapshot_id TEXT PRIMARY KEY REFERENCES deliveries(snapshot_id), attempt TEXT NOT NULL UNIQUE, state TEXT NOT NULL CHECK(state='committed'))")
                db.execute('CREATE TABLE IF NOT EXISTS publication_confirmations (snapshot_id TEXT PRIMARY KEY, attempt TEXT NOT NULL UNIQUE)')
                db.execute('CREATE TABLE IF NOT EXISTS nonce_expirations (sender TEXT NOT NULL, nonce TEXT NOT NULL, expires INTEGER NOT NULL, PRIMARY KEY(sender, nonce))')
                db.execute('CREATE TABLE IF NOT EXISTS retention_clock (id INTEGER PRIMARY KEY CHECK(id=1), last_time INTEGER NOT NULL)')
                db.execute('INSERT OR IGNORE INTO retention_clock VALUES (1, 0)')
                db.execute('PRAGMA user_version=3')
                db.execute('COMMIT')
            except BaseException:
                if db.in_transaction:
                    db.execute('ROLLBACK')
                raise

    def confirm_publication(self, snapshot_id, attempt):
        with sqlite3.connect(self.path, isolation_level=None) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                if db.execute('SELECT attempt FROM publication_intents WHERE snapshot_id=?', (snapshot_id,)).fetchone() != (attempt,):
                    raise IngestionRejected('Intenção divergente')
                db.execute('INSERT INTO publication_confirmations VALUES (?, ?)', (snapshot_id, attempt))
                db.execute('COMMIT')
            except BaseException:
                if db.in_transaction:
                    db.execute('ROLLBACK')
                raise

    def is_published(self, snapshot_id):
        with sqlite3.connect(self.path) as db:
            return db.execute('SELECT 1 FROM publication_confirmations WHERE snapshot_id=?', (snapshot_id,)).fetchone() is not None

    def maintain_nonces(self, *, dry_run=True, retention_seconds=86400):
        """Inspeciona ou elimina apenas nonces datados cuja janela já expirou."""
        if type(dry_run) is not bool or type(retention_seconds) is not int or not 601 <= retention_seconds <= 31536000:
            raise ValueError('Política de retenção inválida')
        with sqlite3.connect(self.path, timeout=5, isolation_level=None) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                if db.execute('PRAGMA application_id').fetchone()[0] != 1229080649 or db.execute('PRAGMA user_version').fetchone()[0] != 3:
                    raise IngestionRejected('Estado inválido')
                if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise IngestionRejected('Estado inválido')
                if (db.execute('SELECT 1 FROM nonce_expirations e LEFT JOIN nonces n ON n.sender=e.sender AND n.nonce=e.nonce WHERE n.sender IS NULL LIMIT 1').fetchone()
                    or db.execute('SELECT 1 FROM publication_intents i LEFT JOIN deliveries d ON d.snapshot_id=i.snapshot_id WHERE d.snapshot_id IS NULL LIMIT 1').fetchone()
                    or db.execute('SELECT 1 FROM publication_confirmations c LEFT JOIN publication_intents i ON i.snapshot_id=c.snapshot_id AND i.attempt=c.attempt WHERE i.snapshot_id IS NULL LIMIT 1').fetchone()):
                    raise IngestionRejected('Histórico de ingestão divergente')
                now = int(time.time())
                floor = db.execute('SELECT last_time FROM retention_clock WHERE id=1').fetchone()[0]
                if now < floor:
                    raise IngestionRejected('Relógio regressivo')
                cutoff = now - retention_seconds
                count = db.execute('SELECT count(*) FROM nonce_expirations WHERE expires < ?', (cutoff,)).fetchone()[0]
                if not dry_run:
                    db.execute('UPDATE retention_clock SET last_time=? WHERE id=1', (now,))
                    db.execute('DELETE FROM nonces WHERE EXISTS (SELECT 1 FROM nonce_expirations e WHERE e.sender=nonces.sender AND e.nonce=nonces.nonce AND e.expires < ?)', (cutoff,))
                    db.execute('DELETE FROM nonce_expirations WHERE expires < ?', (cutoff,))
                db.execute('COMMIT')
                return {'expired_nonces': count, 'dry_run': dry_run}
            except BaseException:
                if db.in_transaction:
                    db.execute('ROLLBACK')
                raise
