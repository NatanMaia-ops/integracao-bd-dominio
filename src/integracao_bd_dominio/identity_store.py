"""Armazenamento independente de identidades; ainda não integrado ao painel.

Os métodos de administração recebem o ID de um ator já autenticado; o chamador
deve comprovar a sessão. A autorização do ator é verificada na mesma transação.
"""

import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

_APP_ID = 0x49424449
_MODULES = frozenset({"asos", "vacations"})
_HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, type=Type.ID)
_DUMMY_HASH = _HASHER.hash("dummy-identity-verification-only")


@dataclass(frozen=True)
class User:
    id: str
    login: str
    active: bool
    administrator: bool
    session_version: int


@dataclass(frozen=True)
class PermissionState:
    """Visão do alvo restrita ao escopo do ator; permissões fora dele nunca aparecem aqui."""
    user: User
    modules: frozenset
    companies: frozenset
    actor_companies: frozenset
    token: str


@dataclass(frozen=True)
class BatchResult:
    granted_companies: int
    revoked_companies: int
    granted_modules: int
    revoked_modules: int

    @property
    def changed(self):
        return bool(self.granted_companies or self.revoked_companies or self.granted_modules or self.revoked_modules)


class StateConflictError(RuntimeError):
    """O estado de permissões mudou entre a prévia e a confirmação."""


MAX_BATCH_COMPANIES = 20000


def _company_id(value):
    if type(value) is not int or not 0 <= value <= 9223372036854775807:
        raise ValueError("Empresa inválida")
    return value


def normalize_login(value):
    if not isinstance(value, str):
        raise ValueError("Login inválido")
    normalized = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", normalized):
        raise ValueError("Login inválido")
    return normalized


def _password(value):
    if not isinstance(value, str) or not 1 <= len(value.encode('utf-8')) <= 1024:
        raise ValueError("Senha inválida")
    return value


class IdentityStore:
    """Banco dedicado já inicializado; exceções de SQLite devem negar acesso."""

    def __init__(self, path):
        self.path = Path(path).resolve()
        if not self.path.is_absolute():
            raise ValueError("Caminho inválido")

    def _connect(self):
        connection = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            if connection.execute("PRAGMA application_id").fetchone()[0] != _APP_ID:
                raise ValueError("Banco de identidade inválido")
            if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("Versão de identidade inválida")
            return connection
        except BaseException:
            connection.close()
            raise

    @classmethod
    def initialize(cls, path):
        """Cria exclusivamente arquivo novo; nunca inicializa banco existente."""
        target = Path(path)
        if not target.is_absolute():
            raise ValueError("Caminho absoluto obrigatório")
        with target.open("xb"):
            pass
        with closing(sqlite3.connect(target)) as db:
            db.executescript('''
                PRAGMA foreign_keys=ON;
                BEGIN IMMEDIATE;
                PRAGMA application_id=1229079625;
                PRAGMA user_version=1;
                CREATE TABLE users (
                    id TEXT PRIMARY KEY NOT NULL,
                    login TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    active INTEGER NOT NULL CHECK(active IN (0,1)),
                    administrator INTEGER NOT NULL CHECK(administrator IN (0,1)),
                    session_version INTEGER NOT NULL CHECK(session_version >= 1)
                );
                CREATE TABLE user_module_permissions (
                    user_id TEXT NOT NULL REFERENCES users(id),
                    module TEXT NOT NULL CHECK(module IN ('asos','vacations')),
                    PRIMARY KEY(user_id, module)
                );
                CREATE TABLE user_company_permissions (
                    user_id TEXT NOT NULL REFERENCES users(id),
                    company_id INTEGER NOT NULL CHECK(company_id >= 0),
                    PRIMARY KEY(user_id, company_id)
                );
                COMMIT;
            ''')
        return cls(target)

    @contextmanager
    def _transaction(self):
        with closing(self._connect()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def _user(row):
        return User(row['id'], row['login'], bool(row['active']),
                    bool(row['administrator']), row['session_version']) if row else None

    @staticmethod
    def _admin(db, actor, version=None):
        if not db.execute("SELECT 1 FROM users WHERE id=? AND active=1 AND administrator=1 AND (? IS NULL OR session_version=?)", (actor, version, version)).fetchone():
            raise PermissionError("Operação não autorizada")

    @staticmethod
    def _keep_admin(db, user_id):
        target = db.execute("SELECT active, administrator FROM users WHERE id=?", (user_id,)).fetchone()
        if target and target['active'] and target['administrator'] and db.execute(
            "SELECT COUNT(*) FROM users WHERE active=1 AND administrator=1"
        ).fetchone()[0] <= 1:
            raise ValueError("É necessário manter um administrador ativo")

    def list_user_access(self, actor, version):
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            self._admin(db, actor, version)
            users = [self._user(row) for row in db.execute("SELECT id,login,active,administrator,session_version FROM users ORDER BY login")]
            modules = {}
            companies = {}
            for row in db.execute("SELECT user_id,module FROM user_module_permissions"):
                modules.setdefault(row[0], []).append(row[1])
            for row in db.execute("SELECT user_id,company_id FROM user_company_permissions ORDER BY company_id"):
                companies.setdefault(row[0], []).append(row[1])
            return [(user, modules.get(user.id, []), companies.get(user.id, [])) for user in users]

    def bootstrap_admin(self, login, password):
        """Apenas para provisionamento confiável inicial de banco vazio."""
        login, password = normalize_login(login), _password(password)
        digest, user_id = _HASHER.hash(password), str(uuid4())
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise PermissionError("Banco já provisionado")
            db.execute("INSERT INTO users VALUES (?, ?, ?, 1, 1, 1)", (user_id, login, digest))
        return self.get_user(user_id)

    def create_user(self, actor, login, password, *, actor_version=None):
        login, password = normalize_login(login), _password(password)
        digest, user_id = _HASHER.hash(password), str(uuid4())
        with self._transaction() as db:
            self._admin(db, actor, actor_version)
            db.execute("INSERT INTO users VALUES (?, ?, ?, 1, 0, 1)", (user_id, login, digest))
        return self.get_user(user_id)

    def get_user(self, user_id):
        with closing(self._connect()) as db:
            return self._user(db.execute("SELECT id,login,active,administrator,session_version FROM users WHERE id=?", (user_id,)).fetchone())

    def get_by_login(self, login):
        with closing(self._connect()) as db:
            return self._user(db.execute("SELECT id,login,active,administrator,session_version FROM users WHERE login=?", (normalize_login(login),)).fetchone())

    def authenticate(self, login, password):
        try:
            login, password = normalize_login(login), _password(password)
            with closing(self._connect()) as db:
                row = db.execute("SELECT * FROM users WHERE login=?", (login,)).fetchone()
            digest = row['password_hash'] if row is not None else _DUMMY_HASH
            if not _HASHER.verify(digest, password) or row is None or not row['active']:
                return None
            # Re-read after password verification so concurrent revocation invalidates the result.
            user = self.get_user(row['id'])
            return user if user and user.active and user.session_version == row['session_version'] else None
        except (ValueError, VerificationError, InvalidHashError, sqlite3.Error, OSError):
            return None

    def set_active(self, actor, user_id, active, *, actor_version=None):
        if type(active) is not bool:
            raise ValueError("Estado inválido")
        with self._transaction() as db:
            self._admin(db, actor, actor_version)
            if not active:
                self._keep_admin(db, user_id)
            changed = db.execute("UPDATE users SET active=?,session_version=session_version+1 WHERE id=? AND active<>?", (int(active), user_id, int(active))).rowcount
            if not changed and not db.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
                raise ValueError("Usuário inexistente")

    def set_administrator(self, actor, user_id, administrator, *, actor_version=None):
        if type(administrator) is not bool:
            raise ValueError("Privilégio inválido")
        with self._transaction() as db:
            self._admin(db, actor, actor_version)
            if administrator:
                target = db.execute("SELECT active FROM users WHERE id=?", (user_id,)).fetchone()
                if not target or not target['active']:
                    raise ValueError("Usuário inexistente ou inativo")
            if not administrator:
                self._keep_admin(db, user_id)
            changed = db.execute("UPDATE users SET administrator=?,session_version=session_version+1 WHERE id=? AND administrator<>?", (int(administrator), user_id, int(administrator))).rowcount
            if not changed and not db.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
                raise ValueError("Usuário inexistente")

    def replace_password(self, actor, user_id, password, *, actor_version=None, require_actor_company_scope=False):
        digest = _HASHER.hash(_password(password))
        with self._transaction() as db:
            self._admin(db, actor, actor_version)
            if require_actor_company_scope and (type(actor_version) is not int or db.execute(
                "SELECT 1 FROM user_company_permissions target WHERE target.user_id=? "
                "AND NOT EXISTS (SELECT 1 FROM user_company_permissions actor "
                "WHERE actor.user_id=? AND actor.company_id=target.company_id) LIMIT 1",
                (user_id, actor),
            ).fetchone()):
                raise PermissionError("Operação não autorizada")
            if not db.execute("UPDATE users SET password_hash=?,session_version=session_version+1 WHERE id=?", (digest, user_id)).rowcount:
                raise ValueError("Usuário inexistente")

    def change_permission(self, actor, user_id, *, module=None, company=None, grant, actor_version=None, require_actor_company=False):
        if type(grant) is not bool or (module is None) == (company is None):
            raise ValueError("Permissão inválida")
        if module is not None:
            if type(module) is not str or module not in _MODULES:
                raise ValueError("Módulo inválido")
            table, column, value = 'user_module_permissions', 'module', module
        else:
            if type(company) is not int or not 0 <= company <= 9223372036854775807:
                raise ValueError("Empresa inválida")
            table, column, value = 'user_company_permissions', 'company_id', company
        with self._transaction() as db:
            self._admin(db, actor, actor_version)
            if company is not None and require_actor_company:
                if type(actor_version) is not int or not db.execute(
                    "SELECT 1 FROM user_company_permissions WHERE user_id=? AND company_id=?",
                    (actor, company),
                ).fetchone():
                    raise PermissionError("Operação não autorizada")
            if not db.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
                raise ValueError("Usuário inexistente")
            if grant:
                db.execute(f"INSERT OR IGNORE INTO {table}(user_id,{column}) VALUES (?,?)", (user_id, value))
            else:
                changed = db.execute(f"DELETE FROM {table} WHERE user_id=? AND {column}=?", (user_id, value)).rowcount
                if changed:
                    db.execute("UPDATE users SET session_version=session_version+1 WHERE id=?", (user_id,))

    @staticmethod
    def _permission_state(db, actor, user_id):
        user = IdentityStore._user(db.execute(
            "SELECT id,login,active,administrator,session_version FROM users WHERE id=?", (user_id,)).fetchone())
        if user is None:
            raise ValueError("Usuário inexistente")
        actor_companies = frozenset(row[0] for row in db.execute(
            "SELECT company_id FROM user_company_permissions WHERE user_id=?", (actor,)))
        companies = frozenset(row[0] for row in db.execute(
            "SELECT company_id FROM user_company_permissions WHERE user_id=?", (user_id,))) & actor_companies
        modules = frozenset(row[0] for row in db.execute(
            "SELECT module FROM user_module_permissions WHERE user_id=?", (user_id,)))
        token = hashlib.sha256(json.dumps(
            [sorted(companies), sorted(modules), sorted(actor_companies)], separators=(",", ":")).encode()).hexdigest()[:32]
        return PermissionState(user, modules, companies, actor_companies, token)

    def permission_state(self, actor, user_id, *, actor_version=None):
        """Leitura transacional do estado editável (alvo restrito ao escopo do ator)."""
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            self._admin(db, actor, actor_version)
            return self._permission_state(db, actor, user_id)

    def apply_permission_batch(self, actor, user_id, *, companies, modules, token, catalog, actor_version):
        """Define, em uma única transação, o conjunto desejado de empresas (dentro do escopo do ator) e módulos.

        `companies` é o conjunto desejado explícito; permissões do alvo fora do escopo do ator são preservadas.
        `token` é o estado que o administrador viu; divergência na mesma transação gera StateConflictError.
        Concessões exigem empresa presente em `catalog` (snapshot fixado) e no escopo do ator.
        """
        if type(actor_version) is not int or not isinstance(token, str):
            raise PermissionError("Operação não autorizada")
        if not isinstance(companies, (set, frozenset)) or not isinstance(modules, (set, frozenset)) \
                or len(companies) > MAX_BATCH_COMPANIES:
            raise ValueError("Lote inválido")
        desired = frozenset(_company_id(item) for item in companies)
        desired_modules = frozenset(modules)
        if not all(type(item) is str for item in desired_modules) or not desired_modules <= _MODULES:
            raise ValueError("Módulo inválido")
        catalog = frozenset(_company_id(item) for item in catalog)
        with self._transaction() as db:
            self._admin(db, actor, actor_version)
            state = self._permission_state(db, actor, user_id)
            if state.token != token:
                raise StateConflictError("Permissões alteradas desde a prévia")
            if not desired <= state.actor_companies:
                raise PermissionError("Operação não autorizada")
            grant, revoke = desired - state.companies, state.companies - desired
            if not grant <= catalog:
                raise ValueError("Empresa inexistente no snapshot")
            grant_modules, revoke_modules = desired_modules - state.modules, state.modules - desired_modules
            db.executemany("INSERT INTO user_company_permissions(user_id,company_id) VALUES (?,?)",
                           [(user_id, item) for item in sorted(grant)])
            db.executemany("INSERT INTO user_module_permissions(user_id,module) VALUES (?,?)",
                           [(user_id, item) for item in sorted(grant_modules)])
            db.executemany("DELETE FROM user_company_permissions WHERE user_id=? AND company_id=?",
                           [(user_id, item) for item in sorted(revoke)])
            db.executemany("DELETE FROM user_module_permissions WHERE user_id=? AND module=?",
                           [(user_id, item) for item in sorted(revoke_modules)])
            if revoke or revoke_modules:
                db.execute("UPDATE users SET session_version=session_version+1 WHERE id=?", (user_id,))
            return BatchResult(len(grant), len(revoke), len(grant_modules), len(revoke_modules))

    def permissions(self, user_id):
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            user = self._user(db.execute("SELECT id,login,active,administrator,session_version FROM users WHERE id=?", (user_id,)).fetchone())
            if not user or not user.active:
                return frozenset(), frozenset()
            modules = frozenset(row[0] for row in db.execute("SELECT module FROM user_module_permissions WHERE user_id=?", (user_id,)))
            companies = frozenset(row[0] for row in db.execute("SELECT company_id FROM user_company_permissions WHERE user_id=?", (user_id,)))
            return modules, companies

    def session_authorization(self, user_id, version):
        """Identidade e permissões obtidas do mesmo snapshot transacional."""
        if not isinstance(user_id, str) or type(version) is not int:
            return None
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            user = self._user(db.execute(
                "SELECT id,login,active,administrator,session_version FROM users WHERE id=?",
                (user_id,),
            ).fetchone())
            if not user or not user.active or user.session_version != version:
                return None
            modules = frozenset(row[0] for row in db.execute(
                "SELECT module FROM user_module_permissions WHERE user_id=?", (user_id,)))
            companies = frozenset(row[0] for row in db.execute(
                "SELECT company_id FROM user_company_permissions WHERE user_id=?", (user_id,)))
            return user, modules, companies

    def is_session_valid(self, user_id, version):
        try:
            if type(version) is not int:
                return False
            user = self.get_user(user_id)
            return bool(user and user.active and user.session_version == version)
        except (sqlite3.Error, OSError, ValueError):
            return False

    def may_access(self, user_id, version, module, company):
        try:
            if type(version) is not int or module not in _MODULES or type(company) is not int:
                return False
            with closing(self._connect()) as db:
                return db.execute('''SELECT 1 FROM users u
                    JOIN user_module_permissions m ON m.user_id=u.id
                    JOIN user_company_permissions c ON c.user_id=u.id
                    WHERE u.id=? AND u.active=1 AND u.session_version=?
                      AND m.module=? AND c.company_id=?''', (user_id, version, module, company)).fetchone() is not None
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return False
