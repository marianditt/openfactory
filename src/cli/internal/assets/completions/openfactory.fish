# fish completion for openfactory
complete -c openfactory -f

complete -c openfactory -n '__fish_use_subcommand' -a up -d 'initialize, start, or update the factory stack'
complete -c openfactory -n '__fish_use_subcommand' -a down -d 'stop the factory stack'
complete -c openfactory -n '__fish_use_subcommand' -a status -d 'show services, health, version, and pending decisions'
complete -c openfactory -n '__fish_use_subcommand' -a doctor -d 'check docker, the state directory, and the running services'
complete -c openfactory -n '__fish_use_subcommand' -a reset -d 'delete generated state and OpenFactory Docker artifacts'
complete -c openfactory -n '__fish_use_subcommand' -a upgrade -d 'upgrade the CLI binary and the factory stack'
complete -c openfactory -n '__fish_use_subcommand' -a uninstall -d 'remove OpenFactory without remains'
complete -c openfactory -n '__fish_use_subcommand' -a version -d 'print the installed version'
complete -c openfactory -n '__fish_use_subcommand' -a completion -d 'print shell completion scripts'

complete -c openfactory -n '__fish_seen_subcommand_from up' -l foreground -d 'run attached'
complete -c openfactory -n '__fish_seen_subcommand_from down' -l volumes -d 'also remove volumes'
complete -c openfactory -n '__fish_seen_subcommand_from reset' -l force -d 'delete without confirmation'
complete -c openfactory -n '__fish_seen_subcommand_from reset' -l keep-data -d 'keep runtime data and workspaces'
complete -c openfactory -n '__fish_seen_subcommand_from reset' -l no-docker -d 'skip Docker cleanup'
complete -c openfactory -n '__fish_seen_subcommand_from uninstall' -l force -d 'uninstall without confirmation'
complete -c openfactory -n '__fish_seen_subcommand_from upgrade' -l binary-only -d 'only replace the CLI binary'
complete -c openfactory -n '__fish_seen_subcommand_from upgrade' -l stack-only -d 'only re-apply the current stack'

complete -c openfactory -n '__fish_seen_subcommand_from completion' -a 'bash zsh fish'
complete -c openfactory -l state-dir -d 'explicit state directory' -r
complete -c openfactory -l dev -d 'use the source checkout state'
