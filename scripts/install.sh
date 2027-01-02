#!/bin/sh
# Installs OpenFactory for the current user:
#   curl -fsSL https://raw.githubusercontent.com/marianditt/openfactory/main/scripts/install.sh | sh
set -eu

fail() {
  printf 'OpenFactory was not installed: %s\n' "$1" >&2
  exit 1
}

# A function, so that a download that breaks off runs nothing.
main() {
  app="$HOME/.local/lib/openfactory"
  launcher="$HOME/.local/bin/openfactory"

  [ "$(uname -sm)" = 'Linux x86_64' ] || fail 'it needs Linux on x86-64.'
  for program in git docker gh node systemctl; do
    command -v "$program" >/dev/null || fail "\"$program\" is missing."
  done
  node -e 'const [a, b] = process.versions.node.split("."); process.exit(a > 24 || (a == 24 && b >= 18) ? 0 : 1)' ||
    fail 'it needs Node 24.18 or newer.'
  docker info >/dev/null 2>&1 || fail 'Docker is not running, or you may not use it.'
  gh auth status >/dev/null 2>&1 || fail 'sign in to GitHub first: gh auth login'

  mkdir -p "$(dirname "$app")" "$(dirname "$launcher")"
  installed=no
  [ ! -e "$app" ] || installed=yes
  if [ "$installed" = no ]; then
    repository=https://github.com/marianditt/openfactory.git
    version=$(git ls-remote --tags --refs --sort=-version:refname "$repository" 'v*' |
      sed -n '1s|.*refs/tags/||p')
    [ -n "$version" ] || fail 'no release was found.'
    git -c advice.detachedHead=false clone --quiet --branch "$version" "$repository" "$app"
  fi
  # Completions of the previous factory would suggest commands that no longer exist.
  rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion/completions/openfactory" \
    "$HOME/.zfunc/_openfactory" "$HOME/.config/fish/completions/openfactory.fish"
  rm -f "$launcher"
  printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$(command -v node)" "$app/apps/factory/cli.ts" >"$launcher"
  chmod +x "$launcher"

  if [ "$installed" = yes ]; then
    echo 'OpenFactory is already installed. Upgrading it.'
    "$launcher" upgrade
    return
  fi
  echo "OpenFactory $version is installed. Start it with: openfactory up"
  case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo "Add $HOME/.local/bin to your PATH first." ;;
  esac
}

main
