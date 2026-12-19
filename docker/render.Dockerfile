# orrery-render: scryer at the commit scryer.lock pins, run by the render agent
# (services/render.py), which restarts it for every run with cameras.
#
# Two stages keep the Rust toolchain out of the runtime image. The runtime stage
# carries Mesa's lavapipe so rendering works without a GPU; compose.gpu.yml passes
# a host GPU. Built from the repository root by compose.yml. Pinned by digest.
# The runtime image is FROM scratch with only the Wolfi packages it runs: no shell
# and no package manager (docs/architecture.md).

ARG WOLFI=cgr.dev/chainguard/wolfi-base:latest@sha256:349d1adbd25aa286f696c7b98fecf82e61949dffb6bc10f408958125ef678464

FROM ${WOLFI} AS build

# vulkan-loader-dev provides the Vulkan loader headers.
RUN apk add --no-cache bash build-base ca-certificates-bundle curl git pkgconf \
    vulkan-loader-dev

# A pinned Rust version so rebuilds are reproducible. CARGO_HOME/RUSTUP_HOME are
# set before rustup runs so later steps find cargo.
ARG RUST_TOOLCHAIN=1.97.1
ENV CARGO_HOME=/usr/local/cargo \
    RUSTUP_HOME=/usr/local/rustup \
    PATH="/usr/local/cargo/bin:/usr/local/rustup/bin:${PATH}"
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
        | sh -s -- -y --profile minimal --default-toolchain "$RUST_TOOLCHAIN" && \
    cargo --version && rustc --version

# The scryer pin: repository and commit from scryer.lock.
COPY scryer.lock /tmp/scryer.lock
RUN url="$(sed -n 's/^repository = "\(.*\)"$/\1/p' /tmp/scryer.lock)" && \
    rev="$(sed -n 's/^commit = "\([0-9a-f]\{40\}\)"$/\1/p' /tmp/scryer.lock)" && \
    [ -n "$url" ] && [ -n "$rev" ] || { echo "scryer.lock names no repository and commit"; exit 1; } && \
    git clone --filter=blob:none "$url" /src/scryer && \
    git -C /src/scryer checkout --quiet --detach "$rev" && \
    test "$(git -C /src/scryer rev-parse HEAD)" = "$rev" && \
    printf '%s\n' "$rev" > /tmp/scryer.rev && printf '%s\n' "$url" > /tmp/scryer.url && \
    for path in Cargo.toml Cargo.lock crates/scryer/src/main.rs \
                crates/renderer-vk/src/device.rs assets/MANIFEST; do \
        [ -e "/src/scryer/$path" ] || { echo "scryer.lock verify: missing $path"; exit 1; }; \
    done

# --locked builds exactly scryer's Cargo.lock.
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/scryer/target \
    cd /src/scryer && cargo build --release --locked -p scryer && \
    cp target/release/scryer /usr/local/bin/scryer && \
    /usr/local/bin/scryer --help >/dev/null

# scryer has no --version; the render agent reads this file for the flight record.
RUN printf 'version=%s\ncommit=%s\nrepository=%s\n' \
        "$(sed -n 's/^version = "\([^"]*\)".*/\1/p' /src/scryer/Cargo.toml | head -1)" \
        "$(cat /tmp/scryer.rev)" "$(cat /tmp/scryer.url)" > /opt/scryer-VERSION

# Spacecraft models; without one scryer draws a 5.7 m placeholder. Each obj is
# registered in MANIFEST by hash; its material and texture need no entry.
RUN install -d /opt/scryer && cp -r /src/scryer/assets /opt/scryer/assets
COPY docker/render-assets/ /opt/scryer/assets/
RUN for obj in /opt/scryer/assets/*.obj; do \
    spacecraft="$(basename "$obj" .obj)"; \
    printf '%s\t%s.obj\t%s\tMIT\torrery\t-\n' \
        "$spacecraft" "$spacecraft" "$(sha256sum "$obj" | cut -d' ' -f1)" \
        >> /opt/scryer/assets/MANIFEST; \
    done

# vulkan-loader-libs is the loader; mesa provides the lavapipe software ICD; libxext and
# libx11 are what NVIDIA's injected Vulkan driver links against.
FROM ${WOLFI} AS rootfs
RUN apk add --no-cache --initdb --root /rootfs --keys-dir /etc/apk/keys \
        --repositories-file /etc/apk/repositories \
        wolfi-baselayout ca-certificates-bundle libgcc libx11 libxext mesa python-3.12 vulkan-loader-libs \
    && echo 'orrery:x:10001:10001::/home/orrery:/sbin/nologin' >> /rootfs/etc/passwd \
    && echo 'orrery:x:10001:' >> /rootfs/etc/group \
    && install -d -m 1777 /rootfs/tmp \
    && install -d -o 10001 -g 10001 /rootfs/home/orrery /rootfs/opt/orrery \
        /rootfs/var/lib/orrery/render

FROM scratch
COPY --from=rootfs /rootfs/ /
COPY --from=build /usr/local/bin/scryer /usr/local/bin/scryer
COPY --from=build /opt/scryer/assets /opt/scryer/assets
COPY --from=build /src/scryer/LICENSES /opt/scryer/LICENSES
COPY --from=build /opt/scryer-VERSION /opt/scryer/VERSION

LABEL org.opencontainers.image.title="orrery-render" \
      org.opencontainers.image.description="scryer, the headless scene generator behind orrery's cameras, and its render agent" \
      org.opencontainers.image.licenses="MIT"

USER orrery
WORKDIR /opt/orrery
COPY --chown=orrery services/ services/
ENV PYTHONUNBUFFERED=1 \
    HOME=/home/orrery
EXPOSE 8492 5556-5559
CMD ["python3", "-m", "services.render"]
