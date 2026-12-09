#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
python3 -B -c 'import sqlite3, cryptography, reportlab; print("Python, SQLite, cryptography e reportlab: OK")'
python3 -B -m unittest discover -s tests -q
if command -v node >/dev/null; then
  for test in tests/*_ui.cjs; do node "$test"; done
else
  echo 'Node ausente: testes de interface não executados.' >&2
  exit 1
fi
if command -v docker >/dev/null; then
  docker compose version
  echo 'Docker encontrado; valide o daemon e o Compose separadamente.'
else
  echo 'Docker ausente: build e homologação em contêiner pendentes.'
fi
