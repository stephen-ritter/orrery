# orrery-render — the scene generator the cameras fly on, built from the pin.
#
# scryer answers the `vizInterface` scene socket (tcp/5556) and returns the
# frames the Basilisk camera module receives. It is built here rather than
# hunted for: the source is a commit in `scryer.lock`, and the only way a cold
# machine gets a camera flight is `scripts/image.sh render` or `fleet.sh up`.
#
#   build:  scripts/image.sh render
#   run:    scripts/renderer.sh stage <scenario.toml>        (via fleet.sh)
#
# Two stages on purpose. The Rust toolchain that builds seven crates has nothing
# in common with what runs them, and the runtime layer is what every seat
# pulls: the binary, its assets, the license inventory, and a Vulkan loader.
#
# Rendering is headless and needs no display, but it is not device-free: Vulkan
# requires a loader plus an ICD. The runtime stage carries Mesa's software
# rasterizer (lavapipe), so the image renders on a machine with no GPU at all;
# `docker/render-gpu.yml` hands the container the host device when a seat wants
# real hardware, and which of the two ran is in the flight's renderer record.
#
# Same base as docker/basilisk.Dockerfile on purpose: one toolchain judgment for
# the yard, pinned by digest rather than by tag (standing policy: version pins
# are the cross-session contract).

FROM ubuntu:24.04@sha256:4fbb8e6a8395de5a7550b33509421a2bafbc0aab6c06ba2cef9ebffbc7092d90 AS build

# git: the pin is a commit, so it is fetched, not copied. build-essential +
# pkg-config: the crate's C-side build requirements. libvulkan-dev: the loader
# headers, present so a build failure names a missing header rather than a
# mystery link error.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    curl \
    git \
    libvulkan-dev \
    pkg-config \
    && rm -rf /var/lib/apt/lists/*

# A pinned toolchain, not "stable": scryer's workspace declares a minimum
# (rust-version) and the yard builds one version, so a rebuild in a year draws
# the same frames it draws today. CARGO_HOME/RUSTUP_HOME are set before the
# installer runs, otherwise rustup lands in root's $HOME and the build step
# cannot see cargo.
ARG RUST_TOOLCHAIN=1.97.1
ENV CARGO_HOME=/usr/local/cargo \
    RUSTUP_HOME=/usr/local/rustup \
    PATH="/usr/local/cargo/bin:/usr/local/rustup/bin:${PATH}"
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
        | sh -s -- -y --profile minimal --default-toolchain "$RUST_TOOLCHAIN" && \
    cargo --version && rustc --version

# The pin arrives as build args. `scripts/image.sh render` reads them from
# scryer.lock, so this file holds no copy of the version and cannot drift from
# it; a bare `docker build` here says who to ask instead of building something
# that is not the yard's generator.
ARG SCRYER_URL
ARG SCRYER_REV
RUN if [ -z "$SCRYER_URL" ] || [ -z "$SCRYER_REV" ]; then \
        echo "SCRYER_URL/SCRYER_REV are not set: build through scripts/image.sh render, which reads scryer.lock"; \
        exit 1; \
    fi && \
    git clone --filter=blob:none "$SCRYER_URL" /src/scryer && \
    git -C /src/scryer checkout --quiet --detach "$SCRYER_REV" && \
    test "$(git -C /src/scryer rev-parse HEAD)" = "$SCRYER_REV" && \
    for path in Cargo.toml Cargo.lock crates/scryer/src/main.rs \
                crates/renderer-vk/src/device.rs assets/MANIFEST; do \
        [ -e "/src/scryer/$path" ] || { echo "scryer.lock verify: missing $path"; exit 1; }; \
    done

# --locked: the crate's committed Cargo.lock is the build, so a dependency
# resolution change is a deliberate commit upstream, not a surprise here. The
# cache mount keeps a rebuild from re-downloading the registry.
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/scryer/target \
    cd /src/scryer && cargo build --release --locked -p scryer && \
    cp target/release/scryer /usr/local/bin/scryer && \
    /usr/local/bin/scryer --help >/dev/null

# The generator has no --version flag, so the record a flight carries about it
# comes from this file: the crate's own version beside the commit it came from.
RUN printf 'version=%s\ncommit=%s\n' \
        "$(sed -n 's/^version = "\([^"]*\)".*/\1/p' /src/scryer/Cargo.toml | head -1)" \
        "$SCRYER_REV" > /opt/scryer-VERSION

FROM ubuntu:24.04@sha256:4fbb8e6a8395de5a7550b33509421a2bafbc0aab6c06ba2cef9ebffbc7092d90

# libvulkan1 is the loader; mesa-vulkan-drivers carries lavapipe, the software
# ICD that makes "no GPU" a working configuration instead of a refusal.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libvulkan1 \
    mesa-vulkan-drivers \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /usr/local/bin/scryer /usr/local/bin/scryer
COPY --from=build /src/scryer/assets /opt/scryer/assets
COPY --from=build /src/scryer/LICENSES /opt/scryer/LICENSES
COPY --from=build /opt/scryer-VERSION /opt/scryer/VERSION

# Each vehicle draws from declared geometry. Without a model key the generator
# draws its own stand-in, a 5.7 m solar array that fills a formation frame. An
# assets directory is indexed through MANIFEST, so each obj is appended there by
# hash; a material and its image are read beside the obj and need no entry.
COPY render-assets/ /opt/scryer/assets/
RUN for craft in chief deputy; do \
    printf '%s\t%s.obj\t%s\tMIT\torrery\t-\n' \
        "$craft" "$craft" "$(sha256sum "/opt/scryer/assets/$craft.obj" | cut -d' ' -f1)" \
        >> /opt/scryer/assets/MANIFEST; \
    done

# Stamped from the build args, so the image names the commit it holds rather
# than one written into this file.
ARG SCRYER_URL
ARG SCRYER_REV
LABEL org.opencontainers.image.title="orrery-render" \
      org.opencontainers.image.description="scryer: the headless scene generator behind orrery's cameras" \
      org.opencontainers.image.revision="$SCRYER_REV" \
      org.opencontainers.image.source="$SCRYER_URL" \
      org.opencontainers.image.licenses="MIT"

# The bind is the contract with the world: it owns tcp/5556 and answers whenever
# the first scene message lands. Compose supplies the endpoint and the asset
# path; the world never needs to know the generator is a container.
ENTRYPOINT ["/usr/local/bin/scryer"]
CMD ["--bind", "tcp://127.0.0.1:5556", "--assets", "/opt/scryer/assets"]
