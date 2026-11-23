#!/usr/bin/env bash
set -Eeuo pipefail

action=${1:?Usage: ci.sh build|test|publish}
branch=${CI_BRANCH:?Missing branch label}
run_id=${CI_RUN_ID:?Missing build ID}
revision=${CI_REVISION:-$(git rev-parse HEAD)}
[[ "$run_id" =~ ^[a-zA-Z0-9_.-]+$ && "$revision" =~ ^[a-f0-9]{7,64}$ ]]
image="metricsapp-ci:$run_id"
revision_tag=${revision:0:12}
engine=(docker)
if [[ "${CI_DOCKER_SUDO:-0}" == 1 ]]; then engine=(sudo -n docker); fi
dock() { "${engine[@]}" "$@"; }

case "$action" in
  build)
    printf 'Checkout branch: %s\nCommit: %s\n' "$branch" "$revision"
    args=(--pull=false --label "org.opencontainers.image.revision=$revision" --tag "$image")
    if [[ -n "${CI_BUILD_PROXY:-}" ]]; then
        args+=(--network=host --build-arg "HTTPS_PROXY=$CI_BUILD_PROXY" --build-arg "HTTP_PROXY=$CI_BUILD_PROXY")
    fi
    dock build "${args[@]}" --file "${CI_DOCKERFILE:-Dockerfile}" .
    dock run --rm "$image" python --version
    dock image inspect "$image" --format 'BUILT {{.Id}}'
    ;;
  test)
    net="lr4-ci-$run_id"
    db="$net-db"
    web="$net-web"
    db_secret=$(openssl rand -hex 16)
    session_secret=$(openssl rand -hex 24)
    dock network create "$net" >/dev/null
    cleanup() {
        dock rm -f "$web" "$db" >/dev/null 2>&1 || true
        dock network rm "$net" >/dev/null 2>&1 || true
    }
    trap cleanup EXIT
    dock run -d --rm --name "$db" --network "$net" --network-alias db \
      -e POSTGRES_PASSWORD="$db_secret" -e POSTGRES_DB=metrics_db postgres:19.0-trixie >/dev/null
    for attempt in {1..35}; do
        if dock exec "$db" pg_isready -q -h 127.0.0.1 -U postgres -d metrics_db; then break; fi
        sleep 1
    done
    dock exec "$db" pg_isready -h 127.0.0.1 -U postgres -d metrics_db
    dock run -d --rm --name "$web" --network "$net" \
      -e "DATABASE_URL=postgresql+psycopg://postgres:$db_secret@db:5432/metrics_db" \
      -e "SECRET_KEY=$session_secret" "$image" >/dev/null
    for attempt in {1..25}; do
        if dock exec "$web" python -c 'from urllib.request import urlopen
with urlopen("http://127.0.0.1:8000/login", timeout=2) as response:
    assert response.status == 200 and b"MetricsApp" in response.read()
    print("SMOKE OK: GET /login -> HTTP 200, MetricsApp rendered")' 2>/dev/null; then
            exit 0
        fi
        sleep 1
    done
    printf 'Smoke test failed\n' >&2
    exit 1
    ;;
  publish)
    case "$branch" in
      dev|prod) ;;
      *) printf 'SKIP publish for %s\n' "$branch"; exit 0 ;;
    esac
    target=${CI_IMAGE_REPO:?Set CI_IMAGE_REPO to a registry repository}
    for tag in "$branch-$revision_tag" "$branch"; do
        dock tag "$image" "$target:$tag"
        dock push "$target:$tag"
    done
    ;;
  *) printf 'Unknown step %s\n' "$action" >&2; exit 2 ;;
esac
