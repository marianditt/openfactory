#!/bin/sh
# OpenFactory installer — curl | sh, no root, no Python.
#
#   curl -fsSL https://raw.githubusercontent.com/marianditt/openfactory/main/scripts/install.sh | sh
#
# Downloads the latest release binary for this architecture, verifies it
# against the published checksums, installs it to ~/.local/bin, and writes
# shell completions for bash, zsh, and fish.
set -eu

REPO="marianditt/openfactory"
PREFIX="${OPENFACTORY_INSTALL_DIR:-$HOME/.local/bin}"
GITHUB="https://github.com/$REPO/releases/latest/download"

say() { printf '%s\n' "$*"; }
die() { printf 'install failed: %s\n' "$*" >&2; exit 1; }

# --- requirements -----------------------------------------------------------
[ "$(uname -s)" = "Linux" ] || die "OpenFactory targets Linux only."
command -v docker >/dev/null 2>&1 || say "warning: docker is not on PATH yet — OpenFactory needs it."

case "$(uname -m)" in
  x86_64) ARCH=amd64 ;;
  aarch64 | arm64)
    die "OpenFactory releases are linux/amd64 only for now. arm64 support is on the roadmap."
    ;;
  *) die "unsupported architecture $(uname -m)." ;;
esac

# --- download the latest release --------------------------------------------
ASSET="openfactory-linux-$ARCH"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

say "downloading the latest OpenFactory release…"
curl -fsSL "$GITHUB/$ASSET" -o "$TMP/openfactory" || die "could not download $ASSET."
curl -fsSL "$GITHUB/checksums.txt" -o "$TMP/checksums.txt" || die "could not download checksums.txt."

EXPECTED="$(grep " $ASSET\$" "$TMP/checksums.txt" | cut -d' ' -f1)"
[ -n "$EXPECTED" ] || die "$ASSET is not covered by checksums.txt."
ACTUAL="$(sha256sum "$TMP/openfactory" | cut -d' ' -f1)"
[ "$EXPECTED" = "$ACTUAL" ] || die "checksum mismatch for $ASSET."

# --- install -----------------------------------------------------------------
mkdir -p "$PREFIX"
mv "$TMP/openfactory" "$PREFIX/openfactory"
chmod 0755 "$PREFIX/openfactory"
say "installed $PREFIX/openfactory"

# --- completions -------------------------------------------------------------
XDG_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
mkdir -p "$XDG_DATA/bash-completion/completions" "$HOME/.zfunc" "$HOME/.config/fish/completions"
"$PREFIX/openfactory" completion bash > "$XDG_DATA/bash-completion/completions/openfactory"
"$PREFIX/openfactory" completion zsh  > "$HOME/.zfunc/_openfactory"
"$PREFIX/openfactory" completion fish > "$HOME/.config/fish/completions/openfactory.fish"
say "installed completions (bash, zsh, fish)"
say "zsh users: ensure ~/.zfunc is on fpath (autoload -Uz compinit; compinit)"

case ":$PATH:" in
  *":$PREFIX:"*) ;;
  *) say "note: $PREFIX is not on your PATH. Add it:"
     say "  echo 'export PATH=\"$PREFIX:\$PATH\"' >> ~/.profile && source ~/.profile" ;;
esac

say ""
say "Start your factory with:  openfactory up"
say "The cockpit opens at http://127.0.0.1:5173 — connect a repository and"
say "an agent runtime there to activate it."
