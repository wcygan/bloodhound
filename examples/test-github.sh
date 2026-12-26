#!/bin/sh
# Exercise external package rules outside the checkout's Blood workspace.
set -eu
if [ "$#" -gt 1 ]; then
    echo "usage: $0 [match.dem]" >&2
    exit 2
fi
src=$(CDPATH= cd "$(dirname "$0")/github" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/bloodhound-consumer.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
cp "$src/main.blood" "$src/package.blood" "$tmp/"
(
    cd "$tmp"
    grep -Eq 'rev: "[0-9a-f]{40}"' package.blood
    grep -Fq 'https://github.com/wcygan/bloodhound.git' package.blood
    blood pkg lock
    diff -u "$src/package.lock" package.lock
    blood pkg fetch
    blood check
    blood test
    blood build --opt 3 -o ./consumer
)
if [ "$#" -eq 1 ]; then
    "$tmp/consumer" "$1"
fi
