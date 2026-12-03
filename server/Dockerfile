# syntax=docker/dockerfile:1@sha256:4edf897a3ffa55b89f906fc8cc78afdb3f1834cc9c7083565e611a8a7d5fe99e
ARG LEGACY_IMAGE=davesnowdon/nao-bridge@sha256:792fc4c8b46b0645898494555d39460d654058a44a24b94592bfb4066283ee86
ARG MODERN_BASE=ubuntu:24.04@sha256:fe81560990fae86dc4743202b2cb4d3df98d0bcf949173cecef15ce1127ef852
# The published os-base stage, davesnowdon/nao-bridge-os-base:20261106T180000Z.
# Set OS_BASE=os-base to build that stage from the snapshot service instead.
ARG OS_BASE=davesnowdon/nao-bridge-os-base@sha256:eed23d49e41e555ec0b7e0e038f861e9c42aecf3fc447a2cb4c12f40e2068311
FROM ${LEGACY_IMAGE} AS legacy
COPY server/packaging/collect_legacy.py /tmp/collect_legacy.py
RUN /usr/bin/python2.7 /tmp/collect_legacy.py

# The locked OS packages. This stage is also published as an image so that an
# ordinary build does not need the snapshot service; see server/packaging/README.md.
FROM ${MODERN_BASE} AS os-base
COPY server/packaging/os-packages.lock /opt/nao-bridge/os-packages.lock
COPY server/packaging/ubuntu.sources /etc/apt/sources.list.d/ubuntu.sources
# Bootstrap HTTPS trust from the same locked package before apt is available over TLS.
ADD --checksum=sha256:f9fbacd417b515450b831032cc39d18059e9874e67525679a43c16071dabf9a0 \
    https://snapshot.ubuntu.com/ubuntu/20261106T180000Z/pool/main/c/ca-certificates/ca-certificates_20260816ubuntu0.24.04.2_all.deb /tmp/ca-certificates.deb
RUN dpkg-deb --extract /tmp/ca-certificates.deb /tmp/ca-bootstrap \
    && mkdir -p /etc/ssl/certs \
    && cat /tmp/ca-bootstrap/usr/share/ca-certificates/mozilla/*.crt > /etc/ssl/certs/ca-certificates.crt \
    && rm -rf /tmp/ca-bootstrap /tmp/ca-certificates.deb \
    && apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=20 update --error-on=any \
    && DEBIAN_FRONTEND=noninteractive xargs -a /opt/nao-bridge/os-packages.lock \
       apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=20 install -y --no-install-recommends \
    && dpkg-query -W '-f=${binary:Package}=${Version}\n' | LC_ALL=C sort > /tmp/resolved-packages \
    && diff -u /opt/nao-bridge/os-packages.lock /tmp/resolved-packages \
    && rm -rf /var/lib/apt/lists/*

FROM ${OS_BASE} AS runtime
# A published base can lag behind the repository. Fail if its packages or its
# snapshot differ from the files in this checkout. Neither check uses the network.
# Only the two files are mounted, so that editing anything else in
# server/packaging does not invalidate this layer and those after it.
RUN --mount=type=bind,source=server/packaging/os-packages.lock,target=/tmp/os-packages.lock \
    --mount=type=bind,source=server/packaging/ubuntu.sources,target=/tmp/ubuntu.sources \
    dpkg-query -W '-f=${binary:Package}=${Version}\n' | LC_ALL=C sort \
       | diff -u /tmp/os-packages.lock - \
    && cmp /tmp/ubuntu.sources /etc/apt/sources.list.d/ubuntu.sources
COPY --from=legacy /bundle/ /
ADD --checksum=sha256:c298e20f34658bfc98eb9b84191d552e349b7a1e5cd7d6d9dfd46befafb1dae6 \
    https://files.pythonhosted.org/packages/06/b3/75fe60c81b9992eda0f4dd6245c308f47cd4634b62490e50b42ebeb60bbb/qi-1.6.7-cp27-none-manylinux1_x86_64.whl /tmp/qi.whl
ADD --checksum=sha256:126343c54daff4068efc1ac269518d0cc202d57857794948103dd1454e8881be \
    https://github.com/astral-sh/python-build-standalone/releases/download/20261026/cpython-3.13.18%2B20261026-x86_64-unknown-linux-gnu-install_only.tar.gz /tmp/python.tar.gz
RUN mkdir -p /opt/modern \
    && tar -xzf /tmp/python.tar.gz -C /opt/modern --strip-components=1 \
    && /opt/modern/bin/python3 -m zipfile -e /tmp/qi.whl /opt/legacy/qi167 \
    && rm /tmp/python.tar.gz /tmp/qi.whl
ENV PATH=/opt/modern/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONPATH=/opt/nao-bridge \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY server/requirements.lock /opt/nao-bridge/requirements.lock
RUN python3 -m pip install --no-cache-dir --only-binary=:all: --require-hashes \
    -r /opt/nao-bridge/requirements.lock && python3 -m pip check
COPY server/nao_bridge /opt/nao-bridge/nao_bridge
COPY server/agent /opt/nao-bridge/agent
RUN mkdir -p /var/lib/nao-bridge/assets && chown ubuntu:ubuntu /var/lib/nao-bridge/assets
ENV NAO_BRIDGE_ASSET_DIR=/var/lib/nao-bridge/assets
USER ubuntu
WORKDIR /opt/nao-bridge
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000/health/live', timeout=2)"
ENTRYPOINT ["/opt/modern/bin/python3", "-m", "nao_bridge.main"]
CMD ["--host", "0.0.0.0"]
