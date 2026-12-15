#!/usr/bin/env bash
set -Eeuo pipefail

action=${1:?Usage: lr7.sh unit|integration}
run_id=${CI_RUN_ID:?Missing build ID}
[[ "$run_id" =~ ^[a-zA-Z0-9_.-]+$ ]]
image="metricsapp-ci:$run_id"
engine=(docker)
if [[ "${CI_DOCKER_SUDO:-0}" == 1 ]]; then engine=(sudo -n docker); fi
dock() { "${engine[@]}" "$@"; }

common=(--rm -e "TEAMCITY_VERSION=${TEAMCITY_VERSION:-}" --tmpfs /tmp:rw,mode=1777)
sqlite=(-e DATABASE_URL=sqlite:// --network none)
case "$action" in
    unit)
        dock run "${common[@]}" "${sqlite[@]}" "$image" \
            python -m ci.unittest_ci tests/unit
        ;;
    integration)
        dock run "${common[@]}" "${sqlite[@]}" "$image" \
            python -m ci.unittest_ci tests --pattern test_report_search.py

        net="lr7-ci-$run_id"
        db="$net-db"
        db_secret=$(openssl rand -hex 16)
        session_secret=$(openssl rand -hex 24)
        dock network create --internal --opt com.docker.network.bridge.gateway_mode_ipv4=isolated "$net" >/dev/null
        cleanup() {
            dock rm -fv "$db" >/dev/null 2>&1 || true
            dock network rm "$net" >/dev/null 2>&1 || true
        }
        trap cleanup EXIT
        dock run -d --name "$db" --network "$net" \
            --tmpfs /var/lib/postgresql:rw,size=192m \
            -e POSTGRES_PASSWORD="$db_secret" -e POSTGRES_DB=lr7_test postgres:19.0-trixie >/dev/null
        for attempt in {1..100}; do
            if dock exec "$db" pg_isready -q -h 127.0.0.1 -U postgres -d lr7_test; then break; fi
            sleep 1
        done
        dock exec "$db" pg_isready -h 127.0.0.1 -U postgres -d lr7_test
        db_ip=$(dock inspect "$db" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
        [[ "$db_ip" =~ ^[0-9]+(\.[0-9]+){3}$ ]]
        dock run "${common[@]}" --network "$net" \
            -e "DATABASE_URL=postgresql+psycopg://postgres:$db_secret@$db_ip:5432/lr7_test" \
            -e "SECRET_KEY=$session_secret" -e UPLOAD_DIR=/tmp/lr7-uploads "$image" \
            sh -ec 'mkdir -m 700 "$UPLOAD_DIR"; python -m ci.unittest_ci tests/integration'
        ;;
    *)
        printf 'Unknown LR7 test group: %s\n' "$action" >&2
        exit 2
        ;;
esac
