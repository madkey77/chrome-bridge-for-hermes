#!/usr/bin/env bash
# Scan the working tree (and, with --history, everything ever added in git history) for personal data.
# Usage: check-private.sh [--history] [--require-private] [path]
# Exit 0 clean, 1 hits found (listed as file:line, or "<commit7> <file>: <line>" for history),
# 2 usage error (bad path, or --require-private without a usable literal list).
# Generic patterns are built in and skip docs/superpowers/ and .superpowers/ (they hold samples/notes).
# Literal patterns (one regex per line; blank and # lines ignored) come from
# ${HERMES_CHROME_PRIVATE_PATTERNS:-$HOME/.config/hermes-chrome-bridge/private-patterns.txt}
# and are scanned everywhere except .git/.
set -uo pipefail

history=0 require=0
while [ $# -gt 0 ]; do
  case "$1" in
    --history) history=1; shift ;;
    --require-private) require=1; shift ;;
    *) break ;;
  esac
done
root=$(cd "${1:-$(dirname "$0")/..}" 2>/dev/null && pwd) || { echo "check-private: bad path: ${1:-}" >&2; exit 2; }
private_src=${HERMES_CHROME_PRIVATE_PATTERNS:-$HOME/.config/hermes-chrome-bridge/private-patterns.txt}

tmp=$(mktemp -d) || exit 2
trap 'rm -rf "$tmp"' EXIT
generic="$tmp/generic" private="$tmp/private"
cat > "$generic" <<'PATTERNS'
\b100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}\b
[a-z0-9-]+\.ts\.net
/home/[a-z_][a-z0-9_-]*/
\bDESKTOP-[A-Z0-9]{7}\b
PATTERNS
{ [ -r "$private_src" ] && grep -vE '^[[:space:]]*(#|$)' "$private_src"; } > "$private" 2>/dev/null
if [ ! -s "$private" ]; then
  echo "check-private: warning: no literal patterns in $private_src (generic patterns only)" >&2
  [ "$require" = 1 ] && exit 2
fi

found=0
# Fold a grep status into $found: 0 = hit, 1 = clean, anything else is an error (fail closed).
note() {
  case "$1" in
    0) found=1 ;;
    1) ;;
    *) echo "check-private: grep failed (status $1), invalid pattern?" >&2; exit 2 ;;
  esac
}
# -I skips binary files.
scan() { # scan <patterns-file> [extra grep args...]
  local pats=$1; shift
  [ -s "$pats" ] || return 0
  (cd "$root" && grep -rnEI --exclude-dir=.git "$@" -f "$pats" .)
  note $?
}
scan "$generic" -i --exclude-dir=superpowers --exclude-dir=.superpowers
scan "$private" --exclude-dir=.superpowers  # gitignored local notes, never committed

# Lines added by each commit, as "<commit7> <file>: <line>"; $1 = skip docs/superpowers + .superpowers.
# File headers (---/+++) only count between "diff --git" and the first "@@", never inside hunks.
added_lines() {
  git -C "$root" log -p --all --format='commit %H' | awk -v skip="$1" '
    /^commit [0-9a-f]{40}$/ { sha = substr($2, 1, 7); inhdr = 0; next }
    /^diff --git / { inhdr = 1; file = ""; next }
    inhdr && /^\+\+\+ / {
      name = substr($0, 5)
      sub(/\t$/, "", name)  # git appends a TAB after names containing spaces
      file = (name == "/dev/null") ? "" : substr(name, 3)
      next
    }
    inhdr && /^@@/ { inhdr = 0; next }
    inhdr { next }
    /^\+/ && file != "" {
      if (skip == 1 && file ~ /^(docs\/superpowers|\.superpowers)\//) next
      print sha " " file ": " substr($0, 2)
    }'
}
if [ "$history" = 1 ]; then
  if ! git -C "$root" rev-parse --git-dir >/dev/null 2>&1; then
    echo "check-private: not a git repository: $root" >&2; exit 2
  fi
  added_lines 1 | grep -aEi -f "$generic"
  note ${PIPESTATUS[1]}
  if [ -s "$private" ]; then
    added_lines 0 | grep -aE -f "$private"
    note ${PIPESTATUS[1]}
  fi
fi

exit "$found"
