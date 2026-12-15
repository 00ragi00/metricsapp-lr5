#!/usr/bin/env python3
"""Validate an explicit sequence of PostgreSQL SQL migrations and apply it locally."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCHEMA_OPTIONS = ("--schema-only", "--no-owner", "--no-privileges", "--schema=public")
META_TABLE = "lr8_meta.schema_migrations"
LOCK_SQL = "SELECT pg_advisory_xact_lock(481516, 8);"


class MigrationError(RuntimeError):
    pass


def run(command, *, sql=None, stdin=None, stdout=subprocess.PIPE):
    if stdin is None and sql is None:
        stdin = subprocess.DEVNULL
    try:
        return subprocess.run(command, input=sql, stdin=stdin, stdout=stdout,
                              stderr=subprocess.PIPE, check=True, timeout=300).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        # A client error can include database statements or data. Keep the public log short.
        raise MigrationError(f"{command[0]}: operation failed ({type(exc).__name__})") from None


def normalized(dump):
    return b"\n".join(line for line in dump.splitlines()
                      if not re.fullmatch(rb"\\(?:un)?restrict [A-Za-z0-9]+", line)).rstrip() + b"\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sequence(directory):
    files = {}
    for path in sorted(directory.glob("*.sql")):
        match = re.fullmatch(r"([0-9]{3})_[a-z0-9_]+\.sql", path.name)
        if not match or int(match[1]) in files:
            raise MigrationError(f"Invalid or duplicate migration/snapshot filename: {path.name}")
        files[int(match[1])] = path
    return files


class Release:
    def __init__(self, options):
        self.options = options
        self.docker = ("sudo", "-n", "docker", "exec")
        self.psql = (*self.docker, "-i", "-u", "postgres", options.container, "psql",
                     "-XAt", "--no-password", "--set=ON_ERROR_STOP=1", "-d", options.database)
        files = sequence(ROOT / "schema")
        self.migrations = sequence(ROOT / "migrations")
        self.target = options.version
        if set(self.migrations) != set(range(1, self.target + 1)) \
                or set(files) != set(range(self.target + 1)):
            raise MigrationError("Migration files and snapshots must form a contiguous release")
        self.snapshots = {i: normalized(path.read_bytes()) for i, path in files.items()}
        if len(set(self.snapshots.values())) != len(self.snapshots):
            raise MigrationError("Each schema version must have a distinct snapshot")
        self.checksums = {0: sha(self.snapshots[0])}
        self.checksums.update({i: sha(path.read_bytes().replace(b"\r\n", b"\n"))
                               for i, path in self.migrations.items()})

    def local_command(self, application, *arguments):
        return (*self.docker, "-u", "postgres", self.options.container,
                application, *arguments, "-d", self.options.database)

    def query(self, statement):
        return run((*self.psql, "-c", statement)).decode("utf-8").strip()

    def history(self):
        if self.query(f"SELECT to_regclass('{META_TABLE}') IS NULL") == "t":
            return None
        rows = self.query(f"SELECT version, checksum FROM {META_TABLE} ORDER BY version").splitlines()
        return [tuple(row.split("|")) for row in rows]

    def compare(self, *, final=False):
        if self.options.source:
            source = normalized(run(("ssh", "-F", str(self.options.ssh_config),
                                     "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", self.options.source)))
        else:
            source = self.snapshots[self.target]
        if source != self.snapshots[self.target]:
            raise MigrationError(f"Source schema differs from the Git snapshot of version {self.target:03d}")
        live = normalized(run(self.local_command("pg_dump", *SCHEMA_OPTIONS)))
        current = next((version for version, snapshot in self.snapshots.items() if live == snapshot), None)
        if current is None:
            raise MigrationError(f"Unrecognized target schema, sha256={sha(live)}")
        history = self.history()
        if history is None and current > 1:
            raise MigrationError("Missing history for an automatically managed schema")
        if history is not None and history != self.expected_history(current):
            raise MigrationError("Migration history checksums differ from Git")
        if final and (current != self.target or history is None):
            raise MigrationError("The post-migration target schema or history is incomplete")

        source_name = self.options.source or "Git"
        print(f"Schema {source_name} = Git {self.target:03d}; target {current:03d}; "
              f"pending SQL: {', '.join(f'{i:03d}' for i in range(current + 1, self.target + 1)) or 'none'}",
              flush=True)
        print(f"Application schema sha256={sha(live)}", flush=True)
        return current, history

    def expected_history(self, version):
        return [(str(i), self.checksums[i]) for i in range(version + 1)]

    def target_identity(self):
        return self.query("SELECT system_identifier FROM pg_control_system()") + ":" + \
            self.query("SELECT oid FROM pg_database WHERE datname=current_database()")

    def private_backup_path(self):
        base = self.options.backup_dir.resolve()
        request = self.options.build
        if not request or not re.fullmatch(r"[a-zA-Z0-9_.-]+", request) or request in {".", ".."}:
            raise MigrationError("Provide a valid unique build ID for the backup")
        if not base.is_dir() or base.stat().st_mode & 0o077:
            raise MigrationError("Backup base directory must exist and have mode 0700")
        return base / request

    def backup(self):
        current, _ = self.compare()
        path = self.private_backup_path()
        path.mkdir(mode=0o700)
        partial = path / "metrics_db.partial"
        archive = path / "metrics_db.dump"
        with partial.open("xb") as stream:
            run(self.local_command("pg_dump", "--format=custom"), stdout=stream)
        self.check_archive(partial)
        partial.rename(archive)
        manifest = {
            "build": self.options.build,
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "database": self.target_identity(),
            "schema": sha(self.snapshots[current]),
            "bytes": archive.stat().st_size,
            "sha256": file_sha(archive),
        }
        (path / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"Backup verified by pg_restore --list: {archive} ({manifest['bytes']} bytes, "
              f"sha256={manifest['sha256']}, UTC={manifest['created_utc']}, build={manifest['build']})",flush=True)

    def check_archive(self, archive):
        with archive.open("rb") as stream:
            run((*self.docker, "-i", "-u", "postgres", self.options.container,
                 "pg_restore", "--list"), stdin=stream, stdout=subprocess.DEVNULL)

    def verify_backup(self, current):
        path = self.private_backup_path()
        archive = path / "metrics_db.dump"
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        if manifest["build"] != self.options.build or manifest["database"] != self.target_identity() \
                or manifest["schema"] != sha(self.snapshots[current]) \
                or manifest["bytes"] != archive.stat().st_size or manifest["sha256"] != file_sha(archive):
            raise MigrationError("Backup manifest does not match the target and current build")
        self.check_archive(archive)
        print("Pre-migration backup verified again", flush=True)

    def apply(self):
        current, history = self.compare()
        # A repeated build at target version still checks the catalog and history.
        if current == self.target and history is not None:
            self.compare(final=True)
            return
        if self.options.backup_dir:
            self.verify_backup(current)

        statements = [LOCK_SQL, "SET LOCAL lock_timeout = '5s';",
                      "CREATE SCHEMA IF NOT EXISTS lr8_meta;",
                      f"""CREATE TABLE IF NOT EXISTS {META_TABLE} (
                          version integer PRIMARY KEY,
                          checksum character(64) NOT NULL,
                          applied_at timestamptz NOT NULL DEFAULT now(),
                          origin text NOT NULL
                      );"""]
        if history is None and self.history() is not None:
            raise MigrationError("Migration history changed during preflight")
        if history is None:
            for version in range(current + 1):
                statements.append(self.ledger_insert(version, "verified snapshot"))
            print(f"Registering existing schema as version {current:03d} after full schema check",flush=True)
        for version in range(current + 1, self.target + 1):
            print(f"Applying {self.migrations[version].name}", flush=True)
            statements.append(self.migrations[version].read_text(encoding="utf-8"))
            statements.append(self.ledger_insert(version, "Git migration"))
        run((*self.psql, "--single-transaction", "-f", "-"),
            sql="\n".join(statements).encode("utf-8"))
        self.compare(final=True)

    def ledger_insert(self, version, origin):
        return (f"INSERT INTO {META_TABLE}(version, checksum, origin) "
                f"VALUES ({version}, '{self.checksums[version]}', '{origin}');")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("compare", "backup", "apply", "verify"))
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--source", choices=("lr8-test-schema", "lr8-stage-schema"))
    parser.add_argument("--ssh-config", type=Path, default=Path.home() / "lr8/ssh/config")
    parser.add_argument("--container", default="metrics-lr3-db-1")
    parser.add_argument("--database", default="metrics_db")
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--build")
    parser.add_argument("--lock-dir", type=Path, default=Path.home() / "lr8")
    args = parser.parse_args()

    os.umask(0o077)
    try:
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", item) for item in (args.database, args.container)):
            raise MigrationError("Invalid local database or container name")
        if args.action == "backup" and args.backup_dir is None:
            raise MigrationError("Backup directory is required")
        with (args.lock_dir / f"migration-{args.container}-{args.database}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = Release(args)
            if args.action in {"compare", "verify"}:
                release.compare(final=args.action == "verify")
            else:
                getattr(release, args.action)()
    except (MigrationError, OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Migration stopped: {exc}\n")


if __name__ == "__main__":
    main()
