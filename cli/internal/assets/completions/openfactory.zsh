#compdef openfactory
# zsh completion for openfactory
_openfactory() {
  local -a commands
  commands=(
    'up:initialize, start, or update the factory stack'
    'down:stop the factory stack'
    'status:show services, health, version, and pending decisions'
    'doctor:check docker, the state directory, and the running services'
    'reset:delete generated state and OpenFactory Docker artifacts'
    'upgrade:upgrade the CLI binary and the factory stack'
    'uninstall:remove OpenFactory without remains'
    'version:print the installed version'
    'completion:print shell completion scripts'
  )
  _arguments '1: :->command' '*:: :->args'
  case $state in
    command)
      _describe 'command' commands
      ;;
    args)
      case $words[1] in
        up)
          _arguments '--foreground[run attached]' '--state-dir[explicit state directory]:dir:_files -/' '--dev[use the source checkout state]'
          ;;
        down)
          _arguments '--volumes[also remove volumes]' '--state-dir[explicit state directory]:dir:_files -/' '--dev[use the source checkout state]'
          ;;
        reset)
          _arguments '--force[delete without confirmation]' '--keep-data[keep runtime data and workspaces]' '--no-docker[skip Docker cleanup]' '--state-dir[explicit state directory]:dir:_files -/' '--dev[use the source checkout state]'
          ;;
        uninstall)
          _arguments '--force[uninstall without confirmation]' '--state-dir[explicit state directory]:dir:_files -/' '--dev[use the source checkout state]'
          ;;
        upgrade)
          _arguments '--binary-only[only replace the CLI binary]' '--stack-only[only re-apply the current stack]' '--state-dir[explicit state directory]:dir:_files -/' '--dev[use the source checkout state]'
          ;;
        completion)
          _values 'shell' bash zsh fish
          ;;
      esac
      ;;
  esac
}
_openfactory "$@"
