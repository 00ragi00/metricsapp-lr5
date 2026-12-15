#!/usr/bin/env bash
set -Eeuo pipefail

# Install this file, the runner scripts and Dockerfile in a trusted directory
# outside the TeamCity checkout. No scripts from the checkout run on the host.
trusted=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
action=${1:?Supply a verification action}
case "$action" in
    sql)
        export SEMGREP_BIN="$HOME/lr6/venv/bin/semgrep"
        exec bash "$trusted/sql-security.sh" "$trusted/sql-security.yml" "$PWD"
        ;;
    ruff|semgrep)
        exec bash "$HOME/lr6/scan.sh" "$action"
        ;;
    build)
        export CI_OFFLINE=1 CI_DOCKERFILE="$trusted/verify.Dockerfile"
        exec bash "$trusted/ci.sh" build
        ;;
    unit)
        if [[ -d tests/unit ]]; then exec bash "$trusted/lr7.sh" unit; fi
        ;;
    integration)
        if [[ -d tests/integration ]]; then exec bash "$trusted/lr7.sh" integration; fi
        ;;
    smoke)
        exec bash "$trusted/ci.sh" test
        ;;
    *)
        exit 2
        ;;
esac
printf 'This revision predates the LR7 test group: %s\n' "$action"
