# (#358): the KiCad layer (Ubuntu 24.04 + the KiCad 10.0 PPA +
# the pinned KiCad packages + the apt/Python dependencies) is
# our own published base image, docker/Dockerfile.kicad-base,
# pinned here by digest -- CI and local builds of this image
# never touch the PPA, so a PPA supersede can no longer break
# the build the way it did on 2026-12-12 (#356). The ARG exists
# so CI can substitute a locally built base until the first
# publish lands (and for offline builds); the committed default
# is the digest pin, and a deliberate KiCad bump moves it -- see
# the README section on the KiCad base image.
ARG KICAD_BASE_IMAGE=ghcr.io/kaushikray2/ai-router-kicad-base:10.0.9-1@sha256:2a4224d9745c2cad07b19738e35ca2c2af2ec68d3acf0c1e405908ae561acfc0
FROM ${KICAD_BASE_IMAGE}
# The full pinned base reference (tag + digest) is baked into
# the image so every run record can name the exact KiCad base
# it was judged under (#358); run_job.py records it as
# kicad_base_image in the job status.
ARG KICAD_BASE_IMAGE
ENV AIR_KICAD_BASE_IMAGE=${KICAD_BASE_IMAGE}
# v1.9.5 (Phase 1.2): portfolio engines. Freerouting 2.5.0 JVM
# distribution (the native CLI build crashes on KiCad DSNs) and
# KiCadRoutingTools at a pinned commit + its grid_router binary.
# Both are optional at runtime: the worker reports unavailable
# and the portfolio stage skips them when absent.
RUN curl -sL -o /tmp/fr.zip https://github.com/freerouting/freerouting/releases/download/v2.5.0/freerouting-2.5.0-linux-x64.zip \
 && echo "e8ffca14914e5307a2fa9aea723fb93d11b99bebda20d126472da5460c03196e  /tmp/fr.zip" | sha256sum -c - \
 && unzip -q /tmp/fr.zip -d /opt && mv /opt/freerouting-2.5.0-linux-x64 /opt/freerouting && rm /tmp/fr.zip
# v1.11.5 (#126): the grid_router binary build_router.py downloads
# is hash-pinned below (sha256 of the v0.24.2 grid_router-linux-
# x86_64.so release asset, verified against the GitHub API digest
# and a cached copy). A source-build fallback would not match and
# fails the build -- deliberately, like the Freerouting pin above.
RUN git clone -q https://github.com/drandyhaas/KiCadRoutingTools.git /opt/krt \
 && cd /opt/krt && git checkout -q 61565f35053aeeb3a005fafc9f137f9c026e04df \
 && python3 build_router.py --tag v0.24.2 \
 && echo "0d3e028c392081a0266f3f7e5f967ba89c9aafc92559e355e541d5c3b2ea52f2  /opt/krt/rust_router/grid_router.so" | sha256sum -c - \
 && python3 -m pip install --break-system-packages -q "shapely==2.2.0"
COPY ai_router /opt/ai-router/ai_router
# P2.7b (#248): native A* kernel, compiled into the package where
# the ctypes binding (ai_router/astar_kernel.py) looks first. The
# float discipline (-ffp-contract=off, no fast-math) keeps kernel
# costs bit-identical to the Python search it accelerates; the
# worker falls back to Python unchanged if the .so is absent.
COPY native /opt/ai-router/native
RUN g++ -O2 -std=c++17 -ffp-contract=off -fno-fast-math -fPIC -shared \
      /opt/ai-router/native/astar_kernel.cpp -o /opt/ai-router/ai_router/_astar_kernel.so
COPY docker/server.py docker/run_job.py docker/config_page.html docker/auth.py docker/privdrop.py /opt/ai-router/
COPY docker/entrypoint.py /opt/ai-router/entrypoint.py
# Phase 2 (backend-ui): the new web UI's static tree (index.html,
# app.js, app.css, vendored libraries) -- served at / and /static/*.
COPY docker/web /opt/ai-router/web
COPY docker/selftest /opt/ai-router/selftest
ENV AIR_DATA_DIR=/data AIR_PORT=8731
# v1.12.2 (#170): the TraceMaker engine is installed at runtime from
# a release tarball (TRACEMAKER_URL / the config page), never baked
# into this image. The adopted engine generation is the fork tag
# phase-2-end, commit 598c4e51c2938eaf784a433afc2451a432652399 --
# the engine version STRING stays 0.12.1, so pin by tag/commit.
# The tarball for this pin carries a PROVENANCE.txt in its root,
# which the backend surfaces on /health next to the archive sha256.
ENV TRACEMAKER_REF=phase-2-end TRACEMAKER_COMMIT=598c4e51c2938eaf784a433afc2451a432652399
# v1.12.2 (#173): the pinned archive's sha256 -- the build identity
# the version string cannot give (both engine generations report
# 0.12.1). server.py trusts this hash in-band: bootstrap installs
# it over a same-version install, and tm_update accepts it where a
# non-pinned mismatch stays TOFU-refused.
ENV TRACEMAKER_PINNED_SHA256=c6c2f89d34d713c2fada9168537728e6b15f024ad7647c3df4af62a3c14a7354
EXPOSE 8731
# v1.11.5 (#126): the server does not run as root; /data is the
# only writable tree the service needs (job dirs, config,
# tracemaker installs). (#313): airuser's uid is PINNED to 1001
# -- the production data tree is owned by it, and the
# entrypoint below keys on it.
RUN useradd -m --uid 1001 airuser && mkdir -p /data && chown airuser:airuser /data
# (#313): no USER directive: the container starts as root so
# the entrypoint can fix ownership of the /data bind mount
# (which typically arrives owned by root or the host user),
# then it drops to uid 1001 and execs the CMD -- the server
# itself never runs as root.
ENTRYPOINT ["/opt/ai-router/entrypoint.py"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8731/health', timeout=4)"
CMD ["python3", "/opt/ai-router/server.py"]
