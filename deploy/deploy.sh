#!/usr/bin/env bash
# Blue/Green-Deploy. Server: /usr/local/lib/companion/deploy.sh, root:root 0755
# (Aufruf nur ueber /usr/local/sbin/companion-deploy). Repo-Vorlage: deploy/deploy.sh.
set -euo pipefail
TAG="${1:?Usage: deploy.sh <git-tag>}"
tag_re='^v[0-9]+\.[0-9]+\.[0-9]+$'
[[ "$TAG" =~ $tag_re ]] || { echo "FEHLER: ungueltiger Tag '$TAG'" >&2; exit 1; }
BASE=/home/betacodex
ACTIVE_FILE="$BASE/active_color"
current="$(cat "$ACTIVE_FILE")"
if [ "$current" = "blue" ]; then target="green"; target_port=8001; else target="blue"; target_port=8000; fi
echo "==> Aktuell aktiv: $current | Deploy-Ziel: $target (Port $target_port), Tag $TAG"
# Nur Nachfahren des aktiven Tags (kein Rollback, kein Seitenzweig); ohne exakten Tag: Abbruch.
active_tag="$(git -C "$BASE/releases/$current" describe --tags --exact-match 2>/dev/null)" || {
  echo "FEHLER: aktiver Release ($current) hat keinen exakten Tag - Abbruch." >&2; exit 1; }
cd "$BASE/releases/$target"
git fetch --tags -q
git merge-base --is-ancestor "refs/tags/$active_tag" "refs/tags/$TAG" || {
  echo "FEHLER: $TAG ist kein Nachfahre des aktiven Tags $active_tag - Abbruch." >&2; exit 1; }
git checkout -q "refs/tags/$TAG"
cmp -s "$(realpath "${BASH_SOURCE[0]}")" deploy/deploy.sh || echo "::warning::deploy.sh weicht vom Repo ab"
source venv/bin/activate
pip install -q -r requirements.txt
deactivate
echo "==> Starte $target neu"
sudo -n /usr/bin/systemctl restart "betacodex-$target.service"
echo "==> Warte auf Health-Check (bis zu 60s)"
healthy=false
for _ in $(seq 1 30); do
  if response="$(curl -sf "http://127.0.0.1:$target_port/api/version" 2>/dev/null)" && printf '%s' "$response" | grep -qF "\"$TAG\""; then healthy=true; break; fi
  sleep 2
done
if [ "$healthy" != "true" ]; then echo "FEHLER: $target antwortet nicht auf /api/version - Cutover abgebrochen, $current bleibt live." >&2; sudo -n /usr/bin/systemctl stop "betacodex-$target.service" || true; exit 1; fi
echo "==> Health-Check OK - schalte Caddy auf Port $target_port um"
sudo -n /usr/local/sbin/companion-farbe "$target" || { echo "FEHLER: Caddy-Umschaltung auf $target gescheitert - $current bleibt live." >&2; sudo -n /usr/bin/systemctl stop "betacodex-$target.service" || true; exit 1; }
echo -n "$target" > "$ACTIVE_FILE"
echo "==> Stoppe alte Farbe ($current)"
sudo -n /usr/bin/systemctl stop "betacodex-$current.service"
echo "==> Deploy abgeschlossen: $target ist jetzt aktiv (Tag $TAG)"
