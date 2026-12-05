#!/usr/bin/env bash
# Install the pre-commit personal-data check. Usage: scripts/install-hooks.sh <path-to-private-terms-file>
set -euo pipefail
TERMS="$(readlink -f "${1:?usage: install-hooks.sh <terms-file>}")"
[ -f "$TERMS" ] || { echo "no such file: $TERMS" >&2; exit 1; }
ROOT="$(git rev-parse --show-toplevel)"
cat > "$ROOT/.git/hooks/pre-commit" <<HOOK
#!/usr/bin/env bash
export PII_TERMS_FILE="$TERMS"
exec python3 -I "$ROOT/scripts/pii_scan.py" --staged
HOOK
chmod +x "$ROOT/.git/hooks/pre-commit"
echo "pre-commit hook installed"
