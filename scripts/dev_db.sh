#!/usr/bin/env bash
# Start the development PostgreSQL and make sure role and databases exist.
# Uses Docker Compose when a daemon is reachable, otherwise the locally
# installed PostgreSQL cluster. Safe to run repeatedly.
set -euo pipefail

cd "$(dirname "$0")/.."

SQL_ROLE="DO \$\$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'polscan') THEN
    CREATE ROLE polscan LOGIN PASSWORD 'polscan' CREATEDB;
  ELSE
    ALTER ROLE polscan LOGIN PASSWORD 'polscan' CREATEDB;
  END IF;
END
\$\$;"

SQL_DBS="SELECT 'CREATE DATABASE polscan OWNER polscan'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'polscan') \\gexec
SELECT 'CREATE DATABASE polscan_test OWNER polscan'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'polscan_test') \\gexec"

if docker compose version >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  echo "Starting PostgreSQL with Docker Compose"
  docker compose up -d --wait db
  run_psql() { docker compose exec -T db psql -v ON_ERROR_STOP=1 -U polscan -d postgres; }
else
  echo "No Docker daemon reachable; starting the local PostgreSQL service"
  if ! pg_isready -q -h localhost -p 5432; then
    service postgresql start
  fi
  for _ in $(seq 1 30); do
    pg_isready -q -h localhost -p 5432 && break
    sleep 1
  done
  pg_isready -q -h localhost -p 5432
  if [ "$(id -u)" -eq 0 ]; then
    run_psql() { runuser -u postgres -- psql -v ON_ERROR_STOP=1 -d postgres; }
  else
    run_psql() { sudo -u postgres psql -v ON_ERROR_STOP=1 -d postgres; }
  fi
fi

printf '%s\n' "$SQL_ROLE" | run_psql >/dev/null
printf '%s\n' "$SQL_DBS" | run_psql >/dev/null

echo "POLSCAN_DATABASE_URL=postgresql+psycopg://polscan:polscan@localhost:5432/polscan"
echo "POLSCAN_TEST_DATABASE_URL=postgresql+psycopg://polscan:polscan@localhost:5432/polscan_test"
