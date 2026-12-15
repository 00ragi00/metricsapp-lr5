#!/usr/bin/env bash
set -Eeuo pipefail

rules=${1:?Path to trusted SQL rules is required}
checkout=${2:-$PWD}
semgrep=${SEMGREP_BIN:-semgrep}
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
for scope in schema migrations; do
    folder="$checkout/db/$scope"
    if [[ -L "$checkout/db" || -L "$folder" ]]; then
        printf 'SQL directories must not be symbolic links.\n' >&2
        exit 2
    fi
    [[ -d "$folder" ]] || continue
    if [[ -n "$(find "$folder" -type l -print -quit)" ]]; then
        printf 'SQL directories contain a symbolic link.\n' >&2
        exit 2
    fi
    while IFS= read -r -d '' file; do
        relative=${file#"$folder/"}
        install -D -m 600 -- "$file" "$tmp/$scope/$relative"
    done < <(find "$folder" -type f -iname '*.sql' -print0)
done

if [[ -z "$(find "$tmp" -type f -print -quit)" ]]; then
    printf 'No SQL in db/schema or db/migrations in this revision.\n'
    exit 0
fi
cd "$tmp"
export SEMGREP_ENABLE_VERSION_CHECK=0
"$semgrep" scan --config "$rules" --metrics off --error --strict \
    --disable-nosem --no-git-ignore --max-target-bytes=0 .
