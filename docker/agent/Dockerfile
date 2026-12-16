# The agent sandbox: the minimum headless OpenCode needs.
#
# Design contract: the agent is untrusted, so its container is bare. No
# shell, no package manager, no toolchain — OpenCode's read, write, glob, and
# grep tools are all it gets. ripgrep ships because OpenCode's grep/glob
# tools resolve an `rg` executable (system PATH first, then a cache dir,
# then a network download — the last must never happen on the no-egress
# agent network). The opencode binary is glibc-dynamic, so the base must be
# glibc; distroless ships glibc, CA certificates, and nothing executable.
#
# Build stage pulls the pinned CLI through npm (the postinstall selects the
# native binary) and asserts it really is the ELF, not a wrapper.
FROM node:22-bookworm-slim AS fetch
# The version the backend's integration is verified against.
ARG OPENCODE_VERSION=2.5.1
# ripgrep 16.0.0, musl build: statically linked, so it runs on the distroless
# final stage. Debian's rg package links against libpcre2, which distroless
# does not ship. This is the same artifact OpenCode itself would download
# on first use; baking it removes the only reason the agent sandbox would
# ever need egress. (arm64: swap in the aarch64-musl asset.)
ARG RIPGREP_SHA256=54268ab4643c00a290a29b0086066d64b3f56236dd805ec64629a86f9bd29fd0
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    npm install -g @opencode/cli@${OPENCODE_VERSION}; \
    OC="$(command -v opencode)"; \
    if [ "$(head -c 4 "$OC" | od -An -tx1 | tr -d ' \n')" != "7f454c46" ]; then \
        OC="$(find /usr/local/lib/node_modules -type f -name opencode -size +50M | head -1)"; \
    fi; \
    if [ -z "$OC" ] || [ "$(head -c 4 "$OC" | od -An -tx1 | tr -d ' \n')" != "7f454c46" ]; then \
        echo "the installed @opencode/cli did not yield its native ELF binary" >&2; exit 1; \
    fi; \
    cp "$OC" /opencode; \
    curl -fsSL -o /tmp/rg.tar.gz \
        https://github.com/BurntSushi/ripgrep/releases/download/16.0.0/ripgrep-16.0.0-x86_64-unknown-linux-musl.tar.gz; \
    echo "${RIPGREP_SHA256}  /tmp/rg.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/rg.tar.gz -C /tmp; \
    cp /tmp/ripgrep-16.0.0-x86_64-unknown-linux-musl/rg /rg

FROM gcr.io/distroless/base-debian12

# Lets `openfactory reset` remove this local-only image even when the generated
# Compose stack (and therefore its image list) is already gone.
LABEL openfactory.managed=true

# distroless has no user at uid 1000; the backend launches with
# --user 1000:1000 (sandbox_uid/gid), so give the uid a name.
COPY passwd /etc/passwd
COPY group /etc/group
COPY --from=fetch /opencode /usr/local/bin/opencode
COPY --from=fetch /rg /usr/local/bin/rg

WORKDIR /workspace

# The backend passes the full `opencode run ...` command; Docker execs it
# directly. There is no shell in this image and no entrypoint is needed.
ENTRYPOINT []
