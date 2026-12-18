# syntax=docker/dockerfile:1
# orrery's images, one target each, built from the repository root (compose.yml builds them):
#
#   firmware   the firmware service: toolchain, the pinned cFS core and the flight source
#   fsw        a flight computer: the cFS runtime libraries and the slot agent
#   app        control, console and the world: Basilisk, the Python environment and the code
#
# Every image runs as the unprivileged user `orrery` (uid and gid 10001) and carries the code
# it runs. Volume mount points exist in the image, owned by orrery, so named volumes inherit
# that owner. Every stage starts from Wolfi; fsw and app are FROM scratch with only the Wolfi
# packages they run: no package manager, and app has no shell (docs/architecture.md).

ARG WOLFI=cgr.dev/chainguard/wolfi-base:latest@sha256:349d1adbd25aa286f696c7b98fecf82e61949dffb6bc10f408958125ef678464
# The interpreter every stage uses; bsk publishes wheels for 3.12 to 3.14 only.
ARG PYTHON=python-3.12

# ---- the toolchain the cFS build and EdsLib need ----------------------------------------
FROM ${WOLFI} AS toolchain
ARG PYTHON
# cmake-3: the cFS tree declares cmake_minimum_required(VERSION 2.6.4), which CMake 4 rejects.
# gcc-13-default: the GCC major Ubuntu 24.04 ships; the flight apps build with -Werror.
# GNU coreutils, findutils, grep and sed: scripts/firmware.sh hashes with GNU options (grep -z).
RUN apk add --no-cache \
        bash build-base ca-certificates-bundle cmake-3 coreutils expat-dev findutils \
        gcc-13-default git gnutar grep lua5.4-dev pkgconf ${PYTHON} ${PYTHON}-dev sed \
        zeromq-dev
# Wolfi's GCC adds its openssf.spec (-O2, _FORTIFY_SOURCE, zeroed locals) to every call;
# without it and with Ubuntu's two hardening defaults, cFS builds with Ubuntu's flags.
# cFS's sedstool builds with -Werror and calls expat's deprecated XML_GetCurrentLineNumber.
ENV GCC_SPEC_FILE=/dev/null \
    CFLAGS="-fstack-clash-protection -fcf-protection -Wno-error=deprecated-declarations"
RUN addgroup -g 10001 orrery \
    && adduser -D -u 10001 -G orrery -s /bin/bash orrery \
    && install -d -o orrery -g orrery /opt/orrery /var/lib/orrery/control \
        /var/lib/orrery/console /var/lib/orrery/world /var/lib/orrery/firmware \
        /var/lib/orrery/fsw /var/lib/orrery/link

# ---- a runtime root filesystem: Wolfi packages and the orrery user ----------------------
FROM ${WOLFI} AS rootfs
ENV APK_ROOT="--root /rootfs --keys-dir /etc/apk/keys --repositories-file /etc/apk/repositories"
RUN apk add --no-cache --initdb ${APK_ROOT} wolfi-baselayout ca-certificates-bundle \
    && echo 'orrery:x:10001:10001::/home/orrery:/sbin/nologin' >> /rootfs/etc/passwd \
    && echo 'orrery:x:10001:' >> /rootfs/etc/group \
    && install -d -m 1777 /rootfs/tmp \
    && install -d -o 10001 -g 10001 /rootfs/home/orrery /rootfs/opt/orrery \
        /rootfs/var/lib/orrery/control /rootfs/var/lib/orrery/console \
        /rootfs/var/lib/orrery/world /rootfs/var/lib/orrery/firmware \
        /rootfs/var/lib/orrery/fsw /rootfs/var/lib/orrery/link

# ---- the pinned cFS core and the flight-software source ---------------------------------
FROM toolchain AS source
USER orrery
WORKDIR /opt/orrery
# Fetched before the source is copied, so source edits do not fetch the core again.
COPY --chown=orrery cfs_mission/cfs.lock cfs_mission/cfs.lock
COPY --chown=orrery scripts/fetch_cfs.sh scripts/fetch_cfs.sh
RUN scripts/fetch_cfs.sh
COPY --chown=orrery cfs_mission/ cfs_mission/
COPY --chown=orrery edslink/ edslink/
COPY --chown=orrery scripts/firmware.sh scripts/firmware.sh
COPY --chown=orrery services/ services/

# ---- the EdsLib runtime database and CPython binding the world loads --------------------
FROM source AS eds
RUN EDSLINK_PYTHON=/usr/bin/python3 EDSLINK_BUILD_DIR=/tmp/edslink \
        EDSLINK_DIST=/opt/orrery/eds-dist bash edslink/build.sh \
    && rm -rf /tmp/edslink

# ---- the cFS EDS packages, without the rest of the core ----------------------------------
FROM source AS cfs-eds
RUN find cfs_mission/cFS -path '*/eds/*.xml' -print0 | tar --null -cf /tmp/cfs-eds.tar -T -

# ---- the firmware service ---------------------------------------------------------------
FROM source AS firmware
# USER is part of cFE's compiled-in build identity; a fixed value keeps builds reproducible.
ENV ORRERY_SOURCE=/opt/orrery \
    ORRERY_FIRMWARE_WORK=/var/lib/orrery/firmware \
    HOME=/tmp \
    USER=orrery-build \
    PYTHONUNBUFFERED=1
EXPOSE 8480
CMD ["python3", "-m", "services.firmware"]

# ---- a flight computer --------------------------------------------------------------------
# bash runs container-start, busybox gives it cp, zeromq is bsk_link's libzmq.
FROM rootfs AS fsw-rootfs
ARG PYTHON
RUN apk add --no-cache ${APK_ROOT} bash busybox libstdc++ ${PYTHON} zeromq

FROM scratch AS fsw
COPY --from=fsw-rootfs /rootfs/ /
USER orrery
WORKDIR /opt/orrery
COPY --chown=orrery services/ services/
ENV PYTHONUNBUFFERED=1 \
    HOME=/home/orrery
EXPOSE 8490
CMD ["python3", "-m", "services.fsw"]

# ---- the console's web app ----------------------------------------------------------------
FROM ${WOLFI} AS web
RUN apk add --no-cache nodejs-22 npm
WORKDIR /web
COPY console/web/package.json console/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY console/web/ ./
RUN npm run build

# ---- the Python environment and the code, assembled with the toolchain ------------------
FROM toolchain AS app-build
COPY --from=ghcr.io/astral-sh/uv:0.12.0 /uv /usr/local/bin/uv
RUN install -d -o orrery -g orrery /opt/venv /opt/support_data /opt/edslink
USER orrery
WORKDIR /opt/orrery
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON=/usr/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/tmp/uv-cache \
    PATH=/opt/venv/bin:$PATH \
    BSK_SUPPORT_DATA_CACHE=/opt/support_data \
    HOME=/tmp
COPY --chown=orrery pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev --group console && rm -rf /tmp/uv-cache
# Ephemeris kernels land in the image, so a flight needs no network.
COPY --chown=orrery sim/__init__.py sim/kernels.py sim/
RUN python -m sim.kernels
COPY --from=eds --chown=orrery /opt/orrery/eds-dist /opt/edslink/dist
COPY --chown=orrery . .
COPY --from=web --chown=orrery /web/dist console/web/dist
# Uplink encoding, the [[events]] uplink check and generated definitions read these.
COPY --from=cfs-eds --chown=orrery /tmp/cfs-eds.tar /tmp/cfs-eds.tar
RUN tar -xf /tmp/cfs-eds.tar && rm /tmp/cfs-eds.tar

FROM rootfs AS app-rootfs
ARG PYTHON
RUN apk add --no-cache ${APK_ROOT} libgomp libstdc++ ${PYTHON}

# ---- control, console and the world -------------------------------------------------------
FROM scratch AS app
COPY --from=app-rootfs /rootfs/ /
COPY --from=app-build --chown=orrery /opt/venv /opt/venv
COPY --from=app-build --chown=orrery /opt/support_data /opt/support_data
COPY --from=app-build --chown=orrery /opt/edslink /opt/edslink
COPY --from=app-build --chown=orrery /opt/orrery /opt/orrery
USER orrery
WORKDIR /opt/orrery
ENV PATH=/opt/venv/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    BSK_SUPPORT_DATA_CACHE=/opt/support_data \
    EDSLINK_DIST=/opt/edslink/dist \
    OMP_NUM_THREADS=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
EXPOSE 8400 8470 8491
CMD ["python", "-m", "control", "serve"]
