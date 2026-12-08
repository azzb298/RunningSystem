#!/usr/bin/env python3
"""Manage only the isolated project cluster. Run with backend/.venv/bin/python."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / ".local"
DATA = LOCAL / "postgres"
BIN = ROOT / ".tools/postgres/bin"
CONFIG = dotenv_values(ROOT / ".env")
PORT = 55432


def run(command, *args, check=True):
    return subprocess.run([str(BIN / command), *map(str, args)], check=check,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def owner_connect(database="postgres", autocommit=True):
    return psycopg.connect(host="127.0.0.1", port=PORT, user="running_owner",
                           password=CONFIG["POSTGRES_ADMIN_PASSWORD"],
                           dbname=database, autocommit=autocommit)


def start():
    LOCAL.mkdir(mode=0o700, exist_ok=True)
    if not (DATA / "PG_VERSION").exists():
        # Never initialize over an existing nonempty directory or another server.
        if DATA.exists() and any(DATA.iterdir()):
            raise RuntimeError("Refusing nonempty uninitialized data directory")
        if not CONFIG.get("POSTGRES_ADMIN_PASSWORD"):
            raise RuntimeError("Run scripts/init-env.py first")
        pw = LOCAL / "init-password"
        with open(pw, "x", opener=lambda p, f: os.open(p, f, 0o600)) as file:
            file.write(CONFIG["POSTGRES_ADMIN_PASSWORD"])
        try:
            run("initdb", "-D", DATA, "-U", "running_owner", "--pwfile", pw,
                "--auth-local=scram-sha-256", "--auth-host=scram-sha-256",
                "--encoding=UTF8", "--locale=C")
        finally:
            pw.unlink(missing_ok=True)
        with (DATA / "postgresql.conf").open("a") as file:
            file.write(f"\nlisten_addresses = '127.0.0.1'\nport = {PORT}\n"
                       f"unix_socket_directories = '{LOCAL}'\n")
    if (DATA / "PG_VERSION").read_text().strip() != "17":
        raise RuntimeError("Refusing non-17 data directory")
    if run("pg_ctl", "-D", DATA, "status", check=False).returncode != 0:
        run("pg_ctl", "-D", DATA, "-l", LOCAL / "postgres.log", "-w", "start")
    with owner_connect() as conn:
        for name, key in [("running_dev", "POSTGRES_DEV_PASSWORD"),
                          ("running_test", "POSTGRES_TEST_PASSWORD")]:
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone():
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(name), sql.Literal(CONFIG[key])))
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
                conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(name), sql.Identifier(name)))
            conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(name), sql.Identifier(name)))
    print("Project PostgreSQL 17 ready on loopback:55432; development/test databases separate.")


def stop():
    if (DATA / "PG_VERSION").exists() and run("pg_ctl", "-D", DATA, "status", check=False).returncode == 0:
        run("pg_ctl", "-D", DATA, "-m", "fast", "-w", "stop")
    print("Project PostgreSQL stopped.")


def verify():
    value = str(uuid4())
    with psycopg.connect(CONFIG["TEST_DATABASE_URL"]) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS m0_persistence_probe (id text PRIMARY KEY)")
        conn.execute("INSERT INTO m0_persistence_probe VALUES (%s)", (value,))
    stop()
    start()
    with psycopg.connect(CONFIG["TEST_DATABASE_URL"]) as conn:
        assert conn.execute("SELECT id FROM m0_persistence_probe WHERE id = %s", (value,)).fetchone() == (value,)
        conn.execute("DELETE FROM m0_persistence_probe WHERE id = %s", (value,))
    print("PASS: committed test row survived a real server stop/start.")


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) == 2 else "help"
    if action not in {"start", "stop", "verify"}:
        raise SystemExit("Usage: backend/.venv/bin/python scripts/db-local.py start|stop|verify")
    try:
        {"start": start, "stop": stop, "verify": verify}[action]()
    except Exception as error:
        # Diagnostics stay credential-free; detailed server log is ignored/local.
        print(f"Database operation failed ({type(error).__name__}); inspect .local/postgres.log locally.")
        raise SystemExit(1) from None
