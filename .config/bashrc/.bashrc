#!/bin/bash
# ~/.bashrc: Main loader with auto-detection

# Auto-detect context
DOTFILES_CONTEXT="personal"
[[ -d "$HOME/softdev" ]] && DOTFILES_CONTEXT="work"
[[ -n "${DOTFILES_CONTEXT_OVERRIDE:-}" ]] && DOTFILES_CONTEXT="$DOTFILES_CONTEXT_OVERRIDE"

# Source common base
[[ -f "$HOME/.config/bashrc/.bashrc.common" ]] && source "$HOME/.config/bashrc/.bashrc.common"

# Source context-specific config
[[ -f "$HOME/.config/bashrc/.bashrc.$DOTFILES_CONTEXT" ]] && source "$HOME/.config/bashrc/.bashrc.$DOTFILES_CONTEXT"

# Source local overrides (never tracked)
[[ -f ~/.bashrc.local ]] && source ~/.bashrc.local

alias cddatafactory="cd ~/softdev/code/ics2-ssa-data-factory"


[ -f "/home/d-a-soares/.ssa/completion/ssa.bash" ] && source "/home/d-a-soares/.ssa/completion/ssa.bash" # SSA CLI completion

# Vite+ bin (https://viteplus.dev)
. "/home/d-a-soares/.config/vite-plus/env"
