#!/usr/bin/env bash
set -euo pipefail
umask 077

cd "$(dirname "${BASH_SOURCE[0]}")"

command -v docker >/dev/null 2>&1 || {
  echo "Docker is required for the local development environment." >&2
  exit 1
}

if [[ ! -f .env.local ]]; then
  cp .env.local.example .env.local
  jwt="$(openssl rand -hex 24)"
  actions_key="$(openssl rand -hex 32)"
  litellm="$(openssl rand -hex 16)"
  sed -i.bak \
    -e "s/replace-with-a-random-local-jwt-secret/$jwt/" \
    -e "s/replace-with-a-random-local-actions-master-key/$actions_key/" \
    -e "s/replace-with-a-random-local-litellm-key/sk-local-$litellm/" \
    -e "s/replace-with-a-local-root-password/local-root-$litellm/" \
    -e "s/replace-with-a-local-database-password/local-db-$litellm/" \
    .env.local
  rm -f .env.local.bak
  echo "Created .env.local with generated local-only secrets."
fi

args=(compose --env-file .env.local -f deploy/compose/dev/compose.yml)
if [[ "${1:-}" == "--workers" ]]; then
  args+=(--profile workers)
  shift
fi

if [[ "${1:-}" == "--down" ]]; then
  docker "${args[@]}" down
else
  for account in ADMIN MANAGER USER; do
    variable="DEMO_${account}_PASSWORD"
    if ! grep -Eq "^[[:space:]]*(export[[:space:]]+)?${variable}[[:space:]]*=" .env.local; then
      password="$(openssl rand -hex 24)"
      printf '\n%s=%s\n' "$variable" "$password" >> .env.local
      unset password
    fi
  done
  docker "${args[@]}" up --build -d
  seeded=false
  for attempt in $(seq 1 12); do
    if docker "${args[@]}" exec -T backend python database/seed_local_demo.py; then
      seeded=true
      break
    fi
    sleep 5
  done
  if [[ "$seeded" != true ]]; then
    echo "Local demo data seeding failed. Check the backend container logs." >&2
    exit 1
  fi
  echo "Dashboard: http://localhost:3000"
  echo "API docs:  http://localhost:8000/docs"
  echo "For newly seeded accounts, see DEMO_*_PASSWORD in .env.local. Existing passwords are unchanged."
fi
