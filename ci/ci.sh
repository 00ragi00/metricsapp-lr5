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
    if [[ "${CI_OFFLINE:-0}" = 1 ]]; then
        args+=(--network=none)
    elif [[ -n "${CI_BUILD_PROXY:-}" ]]; then
        args+=(--network=host --build-arg "HTTPS_PROXY=$CI_BUILD_PROXY" --build-arg "HTTP_PROXY=$CI_BUILD_PROXY")
    fi
    dock build "${args[@]}" --file "${CI_DOCKERFILE:-Dockerfile}" .
    dock run --rm "$image" python --version
    dock image inspect "$image" --format 'BUILT {{.Id}}'
    ;;
  test)
    if [[ -d tests ]]; then
        dock run --rm --network none -e DATABASE_URL=sqlite:// "$image" python -m unittest discover -s tests -v
    fi
    net="lr4-ci-$run_id"
    db="$net-db"
    web="$net-web"
    db_secret=$(openssl rand -hex 16)
    session_secret=$(openssl rand -hex 24)
    dock network create --internal --opt com.docker.network.bridge.gateway_mode_ipv4=isolated "$net" >/dev/null
    cleanup() {
        dock rm -fv "$web" "$db" >/dev/null 2>&1 || true
        dock network rm "$net" >/dev/null 2>&1 || true
    }
    trap cleanup EXIT
    dock run -d --name "$db" --network "$net" --network-alias db \
      --tmpfs /var/lib/postgresql:rw,size=192m \
      -e POSTGRES_PASSWORD="$db_secret" -e POSTGRES_DB=metrics_db postgres:19.0-trixie >/dev/null
    for attempt in {1..100}; do
        if dock exec "$db" pg_isready -q -h 127.0.0.1 -U postgres -d metrics_db; then break; fi
        sleep 1
    done
    if ! dock exec "$db" pg_isready -h 127.0.0.1 -U postgres -d metrics_db; then
        dock logs "$db" 2>&1 | tail -25
        exit 1
    fi
    db_ip=$(dock inspect "$db" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
    [[ "$db_ip" =~ ^[0-9]+(\.[0-9]+){3}$ ]]
    app_args=(--network "$net"
      -e "DATABASE_URL=postgresql+psycopg://postgres:$db_secret@$db_ip:5432/metrics_db"
      -e "SECRET_KEY=$session_secret")
    # Create the schema once before Gunicorn starts its parallel workers.
    dock run --rm "${app_args[@]}" "$image" python -m init_db >/dev/null
    dock run -d --name "$web" "${app_args[@]}" "$image" \
      gunicorn --bind 0.0.0.0:8000 --workers 1 --timeout 90 app:app >/dev/null
    for attempt in {1..55}; do
        if dock exec "$web" python -c 'import urllib.request; r=urllib.request.urlopen("http://127.0.0.1:8000/login", timeout=3); assert r.status == 200 and b"MetricsApp" in r.read()' >/dev/null 2>&1; then
            printf 'SMOKE OK: GET /login -> HTTP 200, MetricsApp rendered\n'
            exit 0
        fi
        sleep 2
    done
    dock inspect "$web" --format 'Container status={{.State.Status}} exit={{.State.ExitCode}}'
    dock logs "$web" 2>&1 | sed -E 's/(password=)[^ ]+/\1[redacted]/g' | tail -25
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
