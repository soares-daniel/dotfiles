#!/usr/bin/env bash
set -euo pipefail

# Remove accumulated dotfiles backups. run/setup.sh and run/test.sh create
# "<target>.bak.<YYYYmmdd_HHMMSS>" (and "<target>.pre-stow.bak.<...>") beside
# the original. This script deletes backups that are either older than
# DOTFILES_BACKUP_MAX_AGE_DAYS or beyond the newest DOTFILES_BACKUP_KEEP for
# their target.
#
# Usage:
#   ./run/clean-backups.sh [--apply] [root]
#
# root defaults to $HOME. Without --apply nothing is removed.
#
# Env:
#   DOTFILES_BACKUP_KEEP            backups kept per target (default 5)
#   DOTFILES_BACKUP_MAX_AGE_DAYS    age cutoff in days (default 30)

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/backup.sh
. "$SCRIPT_DIR/lib/backup.sh"

APPLY=0
ROOT=""
for arg in "$@"; do
  case "$arg" in
    -a | --apply) APPLY=1 ;;
    -h | --help) sed -n '4,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "Unknown option: $arg" >&2; exit 2 ;;
    *) ROOT="$arg" ;;
  esac
done

ROOT="${ROOT:-${DOTFILES_BACKUP_ROOT:-$HOME}}"
MAX_AGE_DAYS="${DOTFILES_BACKUP_MAX_AGE_DAYS:-30}"

[[ "$MAX_AGE_DAYS" =~ ^[0-9]+$ ]] || { echo "DOTFILES_BACKUP_MAX_AGE_DAYS must be a number" >&2; exit 2; }
[[ "$BACKUP_KEEP" =~ ^[0-9]+$ ]] || BACKUP_KEEP=5
[[ -d "$ROOT" ]] || { echo "Not a directory: $ROOT" >&2; exit 2; }
CUTOFF=$(date -d "-${MAX_AGE_DAYS} days" +%Y%m%d)

BACKUP_DRY_RUN=$((APPLY == 1 ? 0 : 1))

echo "Root: $ROOT"
echo "Keeping: newest $BACKUP_KEEP per target, nothing older than $MAX_AGE_DAYS days (before $CUTOFF)"

# Newest first, so the per-target rank tells us what the rotation would keep.
mapfile -d '' -t backups < <(
  find "$ROOT" -xdev \
    \( -name .cache -o -name .git -o -name node_modules -o -name Trash \) -prune -o \
    \( -type f -o -type d \) -regextype posix-extended \
    -regex '.*\.(pre-stow\.)?bak\.[0-9]{8}_[0-9]{6}' -print0 2>/dev/null | sort -zr
)

declare -A rank=()
victims=()
for path in "${backups[@]+"${backups[@]}"}"; do
  name="${path##*/}"
  [[ "$name" =~ ^(.+)\.(pre-stow\.)?bak\.([0-9]{8})_[0-9]{6}$ ]] || continue
  target="${path%/*}/${BASH_REMATCH[1]}"
  stamp="${BASH_REMATCH[3]}"

  seen=${rank[$target]:-0}
  rank[$target]=$((seen + 1))

  if [[ "$stamp" < "$CUTOFF" ]] || ((seen >= BACKUP_KEEP)); then
    victims+=("$path")
  fi
done

if (( ${#victims[@]} == 0 )); then
  echo "No backups to prune."
  exit 0
fi

size=$(du -sch -- "${victims[@]}" 2>/dev/null | tail -1 | cut -f1)
for path in "${victims[@]}"; do
  remove_backup "$path"
done

if [[ "$BACKUP_DRY_RUN" == 1 ]]; then
  echo "Dry run: would remove ${#victims[@]} backup(s), $size. Re-run with --apply."
else
  echo "Removed ${#victims[@]} backup(s), $size."
fi
