# bash completion for openfactory
_openfactory() {
  local cur commands
  COMPREPLY=()
  cur="${COMP_WORDS[COMP_CWORD]}"
  commands="up down status doctor reset upgrade uninstall version completion"
  if [ "$COMP_CWORD" -eq 1 ]; then
    COMPREPLY=( $(compgen -W "$commands" -- "$cur") )
    return 0
  fi
  case "${COMP_WORDS[1]}" in
    up)
      COMPREPLY=( $(compgen -W "--foreground --state-dir --dev" -- "$cur") )
      ;;
    down)
      COMPREPLY=( $(compgen -W "--volumes --state-dir --dev" -- "$cur") )
      ;;
    reset)
      COMPREPLY=( $(compgen -W "--force --keep-data --no-docker --state-dir --dev" -- "$cur") )
      ;;
    uninstall)
      COMPREPLY=( $(compgen -W "--force --state-dir --dev" -- "$cur") )
      ;;
    upgrade)
      COMPREPLY=( $(compgen -W "--binary-only --stack-only --state-dir --dev" -- "$cur") )
      ;;
    completion)
      COMPREPLY=( $(compgen -W "bash zsh fish" -- "$cur") )
      ;;
  esac
  return 0
}
complete -F _openfactory openfactory
