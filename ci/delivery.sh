#!/usr/bin/env bash
set -Eeuo pipefail

action=${1:?Usage: delivery.sh publish|deploy-stage}
branch=${CI_BRANCH:?Missing branch label}
case "$action:$branch" in
    publish:dev|publish:prod|deploy-stage:dev) ;;
    *) printf 'Skip %s for %s\n' "$action" "$branch"; exit 0 ;;
esac

revision=${CI_REVISION:?Missing commit SHA}
[[ "$revision" =~ ^[a-f0-9]{12,64}$ ]]
repository=${CI_HUB_REPO:?Missing Docker Hub repository}
target="$repository:$branch-${revision:0:12}"
engine=(docker)
if [[ "${CI_DOCKER_SUDO:-0}" == 1 ]]; then engine=(sudo -n docker); fi

case "$action" in
    publish)
        config=$(mktemp -d)
        docker_auth=("${engine[@]}" --config "$config")
        trap '"${docker_auth[@]}" logout >/dev/null 2>&1 || true; rm -f -- "$config/config.json"; rmdir -- "$config"' EXIT
        printf '%s\n' "${CI_HUB_PASSWORD:?Missing Docker Hub password}" |
            "${docker_auth[@]}" login --username "${CI_HUB_USERNAME:?Missing Docker Hub username}" --password-stdin
        "${docker_auth[@]}" tag "metricsapp-ci:${CI_RUN_ID:?Missing build ID}" "$target"
        "${docker_auth[@]}" push "$target"
        ;;
    deploy-stage)
        cd /srv/metrics-lr3
        override=$(mktemp)
        trap 'rm -f -- "$override"' EXIT
        printf 'services:\n  app:\n    image: "%s"\n' "$target" > "$override"
        compose=("${engine[@]}" compose -f docker-compose.yaml -f "$override")
        "${compose[@]}" pull app
        "${compose[@]}" up -d --no-deps --wait --wait-timeout 120 app
        "${compose[@]}" ps app db
        ;;
esac
