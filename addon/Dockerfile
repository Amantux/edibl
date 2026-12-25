# Home Assistant add-on image for Edibl.
#
# Built by .github/workflows/addon.yml on native amd64/aarch64 runners, so
# nothing builds on the device. The BUILD CONTEXT IS THE REPO ROOT (the commit
# the workflow checked out), not addon/: the backend and entrypoint are COPYed
# from that checkout. They used to be `git clone --branch master`'d inside the
# build, a RUN line whose text never changed, so BuildKit served it from cache
# and a published image carried whatever master was the last time the cache
# missed (amd64 1.6.40–1.6.44 all shipped the 1.6.39 backend; 1.6.45 differed
# per architecture). COPY is keyed on file content, so a changed file always
# rebuilds its layer, and both architectures get the same bytes.
#
# The Vue frontend is pre-built and vendored in addon/webroot.
ARG BUILD_FROM=python:3.11-slim-bookworm
FROM ${BUILD_FROM}

ENV PYTHONUNBUFFERED=1 \
    EDIBL_DATA_DIR=/data \
    EDIBL_FRONTEND_DIST=/app/frontend/dist \
    EDIBL_PORT=7746

# gosu: privileged setup runs as root, servers drop to a non-root user (same as
# the standalone image + docker-entrypoint.sh).
RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r app && useradd -r -g app -u 1000 -m -d /home/app app

WORKDIR /app
# Dependencies first, so a backend-only change reuses this layer. git is a
# BUILD-only dependency (pip clones the foodcore VCS pin), installed and purged
# in one layer exactly as the standalone image does.
COPY backend/requirements.txt /app/backend/requirements.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && pip install --no-cache-dir -r /app/backend/requirements.txt \
    && apt-get purge -y --auto-remove git \
    && rm -rf /var/lib/apt/lists/*

# Assert the foodcore ARTIFACT, not merely that `import foodcore` succeeds (same
# check as the standalone Dockerfile, which explains why): its USDA dataset is
# package data a packaging change can silently drop, and a wheel has already
# shipped that imported cleanly while missing a subpackage.
RUN python3 -c "import foodcore, gzip, os; \
p = os.path.join(os.path.dirname(foodcore.__file__), 'data', 'usda-sr-legacy-2018-04.sqlite.gz'); \
assert os.path.isfile(p), 'the shipped reference dataset is missing from the installed wheel'; \
assert len(gzip.open(p, 'rb').read(64)) == 64, 'the shipped reference dataset is not readable gzip'; \
__import__('foodcore.rules.rulesets', fromlist=['x']).allergen_ruleset(); \
__import__('foodcore.allergens', fromlist=['x']); \
__import__('foodcore.convert', fromlist=['x']); \
print('foodcore', foodcore.__version__, '+ dataset', round(os.path.getsize(p) / 1e6, 1), 'MB')"

COPY backend/ /app/backend/
COPY docker-entrypoint.sh /app/docker-entrypoint.sh
# Pre-built frontend (vendored).
COPY addon/webroot /app/frontend/dist
COPY addon/run.sh /run.sh
COPY addon/register-discovery.py /register-discovery.py
COPY addon/tree-hash.sh /tree-hash.sh

# Prove the image holds the commit being released. EDIBL_TREE_SHA256 is
# addon/tree-hash.sh computed by the workflow over the checkout; recompute it
# over what was actually copied and refuse to build on any difference. Declared
# this late so the ARGs only invalidate the cheap layers below.
ARG EDIBL_REVISION=unknown
ARG EDIBL_TREE_SHA256=
RUN if [ -z "${EDIBL_TREE_SHA256}" ]; then \
        echo "EDIBL_TREE_SHA256 build-arg is required: sh addon/tree-hash.sh backend docker-entrypoint.sh addon/run.sh addon/register-discovery.py" >&2; \
        exit 1; \
    fi \
    && actual="$(sh /tree-hash.sh /app/backend /app/docker-entrypoint.sh /run.sh /register-discovery.py)" \
    && if [ "${actual}" != "${EDIBL_TREE_SHA256}" ]; then \
        echo "image content ${actual} != expected ${EDIBL_TREE_SHA256} for ${EDIBL_REVISION}" >&2; \
        exit 1; \
    fi \
    && printf '%s\n' "${EDIBL_REVISION}" > /app/REVISION \
    && echo "image content verified for ${EDIBL_REVISION}: ${actual}"
LABEL org.opencontainers.image.revision="${EDIBL_REVISION}"

RUN chmod +x /run.sh /app/docker-entrypoint.sh \
    && mkdir -p /data && chown -R app:app /app /data

CMD [ "/run.sh" ]
