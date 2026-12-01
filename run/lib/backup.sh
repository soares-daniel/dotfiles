#!/usr/bin/env bash
# Shared backup helpers for run/*.sh. Source this file; do not execute it.
#
# Backups live beside their original as "<target>.<label>.<timestamp>".
# Only the newest DOTFILES_BACKUP_KEEP backups are kept for each target.

BACKUP_KEEP="${DOTFILES_BACKUP_KEEP:-5}"
BACKUP_DRY_RUN="${BACKUP_DRY_RUN:-0}"

# remove_backup <backup path>
# Single place that deletes a backup, so callers can run in dry-run mode.
remove_backup() {
  local path="$1"
  echo "Pruning old backup: $path"
  [[ "$BACKUP_DRY_RUN" == 1 ]] || rm -rf -- "$path"
}

# prune_backups <target> [suffix]
# Deletes all but the newest $BACKUP_KEEP entries matching
# "<target><suffix>.*". Timestamps sort lexically, so reverse name order is
# newest first. suffix defaults to ".bak" and includes the leading dot.
prune_backups() {
  local target="$1" suffix="${2:-.bak}"
  local dir name f
  dir=$(dirname -- "$target")
  name=$(basename -- "$target")
  [[ -d "$dir" ]] || return 0

  local -a backups=()
  while IFS= read -r -d '' f; do
    backups+=("$f")
  done < <(find "$dir" -mindepth 1 -maxdepth 1 -name "${name}${suffix}.*" -print0 | sort -zr)

  local keep="$BACKUP_KEEP"
  [[ "$keep" =~ ^[0-9]+$ ]] || keep=5

  local i=0
  for f in "${backups[@]+"${backups[@]}"}"; do
    if (( i >= keep )); then
      remove_backup "$f"
    fi
    i=$((i + 1))
  done
}

# backup_path <target> [label]
# Moves target to "<target>.<label>.<timestamp>" (label defaults to "bak"),
# then rotates older backups of the same target.
backup_path() {
  local target="$1" label="${2:-bak}"
  local dest="${target}.${label}.$(date +%Y%m%d_%H%M%S)"
  echo "Backing up $target -> $dest"
  mv -- "$target" "$dest"
  prune_backups "$target" ".${label}"
}
