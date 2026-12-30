# =============================================================================
# ~/.zshrc — Configuração do ZSH (Bernardo)
# Otimizado com Zinit Turbo, Powerlevel10k, Tema Solarized Dark, FZF-Tab Preview
# e Kit Modern Unix (eza, bat, fd, rg, delta, zoxide, atuin, sbx)
# =============================================================================

# -----------------------------------------------------------------------------
# 1. Powerlevel10k Instant Prompt (DEVE ficar no topo do arquivo)
# -----------------------------------------------------------------------------
# Prompt engine managed by 'dots theme prompt' (p10k | starship)
_DOTS_PROMPT_ENGINE="starship"
if [[ "$_DOTS_PROMPT_ENGINE" == "p10k" && -r "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh" ]]; then
  source "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh"
fi

# -----------------------------------------------------------------------------
# 2. Otimização de PATH e Variáveis Globais (Zero Subshell Forks)
# -----------------------------------------------------------------------------
export PNPM_HOME="$HOME/.local/share/pnpm"
export NVM_DIR="$HOME/.nvm"
export EDITOR="micro"
export VISUAL="micro"
export COLORTERM="${COLORTERM:-truecolor}"
export MICRO_TRUECOLOR=1

typeset -gU path fpath

[[ -d "$HOME/.local/bin" ]] && path=("$HOME/.local/bin" $path)
[[ -d "$HOME/.opencode/bin" ]] && path=("$HOME/.opencode/bin" $path)
[[ -d "$PNPM_HOME" ]] && path=("$PNPM_HOME" $path)
[[ -d "$PNPM_HOME/bin" ]] && path=("$PNPM_HOME/bin" $path)

# Resolve versão mais recente do Node via glob nativo do Zsh (0ms, sem ls/tail)
if [[ -d "$NVM_DIR/versions/node" ]]; then
  local -a _nvm_nodes=("$NVM_DIR"/versions/node/v*(NOn))
  (( ${#_nvm_nodes} )) && [[ -d "${_nvm_nodes[1]}/bin" ]] && path=("${_nvm_nodes[1]}/bin" $path)
  unset _nvm_nodes
fi

# -----------------------------------------------------------------------------
# 3. Tema Solarized Dark — FZF, Bat e Manpages Coloridas
# -----------------------------------------------------------------------------
export BAT_THEME="Solarized (dark)"

if (( $+commands[bat] )); then
  export MANPAGER="sh -c 'col -bx | bat -l man -p'"
  export MANROFFOPT="-c"
fi

if (( $+commands[fd] )); then
  export FZF_DEFAULT_COMMAND='fd --type f --hidden --follow --exclude .git --exclude node_modules'
  export FZF_CTRL_T_COMMAND="$FZF_DEFAULT_COMMAND"
  export FZF_ALT_C_COMMAND='fd --type d --hidden --follow --exclude .git --exclude node_modules'
fi

# Paleta oficial Solarized Dark (#002b36 / #073642 / #839496 / #268bd2 / #2aa198 / #859900 / #b58900)
export FZF_DEFAULT_OPTS="\
  --height=45% --layout=reverse --border=rounded --info=inline-right \
  --pointer='▶' --marker='✓' \
  --color=fg:#839496,bg:#002b36,hl:#b58900 \
  --color=fg+:#eee8d5,bg+:#073642,hl+:#cb4b16 \
  --color=info:#268bd2,prompt:#859900,pointer:#2aa198 \
  --color=marker:#859900,spinner:#2aa198,header:#586e75,border:#073642"

# -----------------------------------------------------------------------------
# 4. ZINIT (Gerenciador de Plugins Ultra-Rápido) & Prompt Imediato
# -----------------------------------------------------------------------------
ZINIT_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}/zinit/zinit.git"
if [[ ! -d "$ZINIT_HOME" ]]; then
  mkdir -p "$(dirname "$ZINIT_HOME")"
  git clone --depth 1 https://github.com/zdharma-continuum/zinit.git "$ZINIT_HOME"
fi
source "${ZINIT_HOME}/zinit.zsh"

# Carrega o Powerlevel10k imediatamente para liberar o Instant Prompt
# zinit ice depth=1; zinit light romkatv/powerlevel10k
# [[ ! -f ~/.p10k.zsh ]] || source ~/.p10k.zsh

# -----------------------------------------------------------------------------
# 5. Autocompletion (compinit com cache de 24h ANTES do fzf-tab)
# -----------------------------------------------------------------------------
setopt localoptions extendedglob
autoload -Uz compinit
if [[ -n ${ZDOTDIR:-$HOME}/.zcompdump(#qN.m-1) ]]; then
  compinit -C
else
  compinit
fi

# Configurações do eza e fzf-tab (live preview com eza --tree e bat)
zstyle ':omz:plugins:eza' 'dirs-first' yes
zstyle ':omz:plugins:eza' 'git-status' yes
zstyle ':omz:plugins:eza' 'header' yes
zstyle ':omz:plugins:eza' 'icons' yes

zstyle ':completion:*:git-checkout:*' sort false
zstyle ':completion:*:descriptions' format '[%d]'
zstyle ':completion:*' list-colors ${(s.:.)LS_COLORS}
zstyle ':completion:*' menu no
# Completion filtering: ignore invalid/non-existent commands, prioritize real
# commands over history, suppress internal functions and aliases that return null
zstyle ':completion:*' tag-order 'commands functions aliases'
zstyle ':completion:*:commands' ignore-parents pwd soft
zstyle ':completion:*' ignored-patterns '(#b).zcompdump*'
zstyle ':completion:*' accept-exact '*(N)'
zstyle ':completion:*' completer _complete _expand
zstyle ':completion:*' use-cache on
zstyle ':completion:*' cache-path "${XDG_CACHE_HOME:-$HOME/.cache}/zsh"
zstyle ':fzf-tab:*' switch-group '<' '>'
zstyle ':fzf-tab:*' fzf-flags '--color=fg:#839496,bg:#002b36,hl:#b58900,fg+:#eee8d5,bg+:#073642,hl+:#cb4b16,info:#268bd2,prompt:#859900,pointer:#2aa198,marker:#859900,spinner:#2aa198,header:#586e75' '--bind=tab:accept'
zstyle ':fzf-tab:complete:cd:*' fzf-preview 'eza -1 --color=always --icons --git $realpath 2>/dev/null'
zstyle ':fzf-tab:complete:*:*' fzf-preview 'if [[ -d $realpath ]]; then eza --tree --level=2 --color=always --icons $realpath 2>/dev/null; elif [[ -f $realpath ]]; then bat --color=always --style=numbers --line-range=:200 $realpath 2>/dev/null || cat $realpath; fi'

# AeroGris desktop shell theme overlay (generated by aerogris-theme; optional/portable)
[[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/aerogris/shell.zsh" ]] && source "${XDG_CONFIG_HOME:-$HOME/.config}/aerogris/shell.zsh"

# -----------------------------------------------------------------------------
# 6. Plugins e Ferramentas em Zinit Turbo Mode (0ms no boot do terminal)
# -----------------------------------------------------------------------------
# Snippets Oh-My-Zsh e fzf-tab (carregados em background logo após o prompt)
zinit wait lucid light-mode for \
    OMZL::git.zsh \
    OMZL::directories.zsh \
    OMZP::git \
    OMZP::direnv \
    OMZP::eza \
    Aloxaf/fzf-tab \
    zsh-users/zsh-autosuggestions \
    atinit"ZINIT[COMPINIT_OPTS]=-C; zicdreplay" \
        zsh-users/zsh-syntax-highlighting

# Zoxide, Atuin e completion do Agent Sandbox em background
zinit wait lucid light-mode for \
    atinit'(( $+commands[zoxide] )) && { unalias zi 2>/dev/null; eval "$(zoxide init zsh)"; }' zdharma-continuum/null \
    atinit'[[ -f "$HOME/.atuin/bin/env" ]] && . "$HOME/.atuin/bin/env"; (( $+commands[atuin] )) && eval "$(atuin init zsh)"' zdharma-continuum/null \
    atinit'[[ -f "$HOME/Workspace/agent-sandbox/local/bin/sbx-completion.zsh" ]] && source "$HOME/Workspace/agent-sandbox/local/bin/sbx-completion.zsh"' zdharma-continuum/null

# -----------------------------------------------------------------------------
# 7. Teclado, Histórico e Comportamento
# -----------------------------------------------------------------------------
bindkey -e

HISTFILE="$HOME/.zhistory"
SAVEHIST=10000
HISTSIZE=10000
setopt share_history
setopt hist_expire_dups_first
setopt hist_ignore_dups
setopt hist_verify

# -----------------------------------------------------------------------------
# 8. Lazy Loading de Ferramentas (NVM)
# -----------------------------------------------------------------------------
if [[ -s "$NVM_DIR/nvm.sh" ]]; then
  nvm() {
    unset -f nvm
    source "$NVM_DIR/nvm.sh"
    nvm "$@"
  }
fi

# -----------------------------------------------------------------------------
# 9. Aliases do Desenvolvedor & Kit Modern Unix
# -----------------------------------------------------------------------------
# Sistema & Configuração
alias zshconfig="micro $HOME/.zshrc"
alias zshreload="source $HOME/.zshrc"
alias ff="fastfetch"

# Kit Modern Unix (Fallbacks seguros)
(( $+commands[bat] ))  && alias cat="bat --paging=never" && alias ccat="/bin/cat"
(( $+commands[rg] ))   && alias rg="rg --smart-case"
(( $+commands[duf] ))  && alias df="duf"
(( $+commands[ncdu] )) && alias du="ncdu"

# Dotfiles & Ambiente de Terminal (~/Workspace/dotfiles)
# dots e uma FUNCAO (nao alias) para recarregar o shell automaticamente apos
# 'dots apply'/'dots theme' quando ~/.zshrc ou ~/.p10k.zsh mudam — evita o
# 'source ~/.zshrc' manual. Processo filho nao alcanca o shell pai, por isso a
# recarga precisa morar aqui e nao no binario.
dots() {
  local _bin="${commands[dots]:-$HOME/Workspace/dotfiles/bin/dots}"
  local _tracked=("$HOME/.zshrc" "$HOME/.p10k.zsh")
  local _before="" _after="" _f _rc
  for _f in "${_tracked[@]}"; do
    [[ -f "$_f" ]] && _before+="$_f:$(md5sum "$_f" 2>/dev/null)"$'\n'
  done
  "$_bin" "$@"
  _rc=$?
  for _f in "${_tracked[@]}"; do
    [[ -f "$_f" ]] && _after+="$_f:$(md5sum "$_f" 2>/dev/null)"$'\n'
  done
  if [[ "$_before" != "$_after" ]]; then
    echo "dots: ~/.zshrc ou ~/.p10k.zsh alterado — recarregando shell..."
    source "$HOME/.zshrc"
  fi
  return $_rc
}
alias dstatus="dots status"
alias ddiff="dots diff"
alias dcollect="dots collect"
alias dapply="dots apply"
alias dupdate="dots update"
alias dprofile="dots profile"
alias dcheck="dots check-update"
alias dtheme="dots theme"
alias ddoctor="dots doctor"
alias dbench="dots bench"

# OpenCode & Remoto
alias oc-remote="oc-remote"
alias ocd="oc-remote"

# -----------------------------------------------------------------------------
# 10. Update Checker Silencioso de Dotfiles (0ms no boot, cache 12h via precmd)
# -----------------------------------------------------------------------------
if [[ -o interactive && -t 1 && -z "${ZSH_EXECUTION_STRING:-}" && "${DOTS_NO_UPDATE_CHECK:-0}" != "1" ]]; then
  _dots_startup_update_hook() {
    precmd_functions=(${precmd_functions:#_dots_startup_update_hook})
    unfunction _dots_startup_update_hook 2>/dev/null

    local _cfg="${XDG_CONFIG_HOME:-$HOME/.config}/dots/config"
    local _cache="${XDG_CACHE_HOME:-$HOME/.cache}/dots/update-check.env"
    local _enabled=1 _interval_h=12 _k _v

    if [[ -r "$_cfg" ]]; then
      while IFS='=' read -r _k _v; do
        case "$_k" in
          UPDATE_CHECK) [[ -n "$_v" ]] && _enabled="$_v" ;;
          UPDATE_INTERVAL_HOURS) [[ "$_v" == <-> && "$_v" -gt 0 ]] && _interval_h="$_v" ;;
        esac
      done < "$_cfg"
    fi
    [[ "$_enabled" == "0" ]] && return 0

    local _last=0 _behind=0 _ahead=0 _subj="" _cached_head="" _repo=""
    if [[ -r "$_cache" ]]; then
      while IFS='=' read -r _k _v; do
        case "$_k" in
          LAST_CHECK_EPOCH) [[ "$_v" == <-> ]] && _last="$_v" ;;
          REMOTE_BEHIND)    [[ "$_v" == <-> ]] && _behind="$_v" ;;
          REMOTE_AHEAD)     [[ "$_v" == <-> ]] && _ahead="$_v" ;;
          LATEST_SUBJECT)   _subj="$_v" ;;
          LOCAL_HEAD)       _cached_head="$_v" ;;
          REPO_ROOT)        _repo="$_v" ;;
        esac
      done < "$_cache"
    fi

    # Valida cache contra .git/HEAD local sem spawnar git (0 forks):
    # se o usuario ja deu git pull manualmente, suprime o banner obsoleto.
    if (( _behind > 0 )) && [[ -n "$_repo" && -r "$_repo/.git/HEAD" ]]; then
      local _head_raw="" _live_head=""
      IFS= read -r _head_raw < "$_repo/.git/HEAD"
      if [[ "$_head_raw" == ref:\ * ]]; then
        local _ref="${_head_raw#ref: }"
        [[ -r "$_repo/.git/$_ref" ]] && IFS= read -r _live_head < "$_repo/.git/$_ref"
      else
        _live_head="$_head_raw"
      fi
      if [[ -n "$_live_head" && -n "$_cached_head" && "$_live_head" != "$_cached_head" ]]; then
        _behind=0
        _ahead=0
        _last=0
      fi
    fi

    if (( _behind > 0 && _ahead > 0 )); then
      printf '\033[38;5;215m⚡ dotfiles:\033[0m branch divergiu do origin (%d local, %d remoto) — rode \033[38;5;117mdstatus\033[0m\n' \
        "$_ahead" "$_behind"
    elif (( _behind > 0 )); then
      printf '\033[38;5;215m⚡ dotfiles:\033[0m %d atualização(ões) disponível(is)%s — rode \033[38;5;117mdupdate\033[0m\n' \
        "$_behind" "${_subj:+ ($_subj)}"
    fi

    zmodload -F zsh/datetime p:EPOCHSECONDS 2>/dev/null || return 0
    if (( EPOCHSECONDS - _last >= _interval_h * 3600 )); then
      local _bin="${commands[dots]:-$HOME/Workspace/dotfiles/bin/dots}"
      [[ -x "$_bin" ]] && { "$_bin" check-update --quiet </dev/null >/dev/null 2>&1 &! }
    fi
  }

  (( ${precmd_functions[(Ie)_dots_startup_update_hook]:-0} )) || precmd_functions+=(_dots_startup_update_hook)
fi

alias tagy='toad acp "agy acp"'

# Taskwarrior shortcuts & daily brief (optional/portable)
[[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/task/shell.zsh" ]] && source "${XDG_CONFIG_HOME:-$HOME/.config}/task/shell.zsh"

# Starship Prompt (fallback sem Nerd Font no terminal embutido do Antigravity / Remote-SSH)
if [[ -r "$HOME/.config/starship-plain.toml" ]] && [[ -n "${ANTIGRAVITY_VSCODE_HOST:-}" || -n "${AGY_REQUIRE_AUTHENTICATED_UI_BOOTSTRAP:-}" || -n "${ANTIGRAVITY_APP_DATA_DIR:-}" || -n "${ANTIGRAVITY_AGENT:-}" || -n "${JETSKI_APP_DATA_DIR:-}" ]]; then
  export STARSHIP_CONFIG="$HOME/.config/starship-plain.toml"
fi
eval "$(starship init zsh)"

