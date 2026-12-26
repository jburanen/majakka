# syntax=docker/dockerfile:1.7
ARG PYTHON_VERSION=3.12

# ---- build ---------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# SAML (python3-saml -> xmlsec) needs libxmlsec1. lxml and xmlsec are built from
# source against the same system libxml2; mixing lxml's bundled libxml2 with the
# system one breaks signature validation at runtime.
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential pkg-config \
      libxml2-dev libxslt1-dev libxmlsec1-dev libxmlsec1-openssl zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
# 1) Dependencies only, in their own layer: rebuilt when pyproject.toml changes,
#    not on every source edit (lxml/xmlsec take minutes to compile).
COPY pyproject.toml LICENSE ./
RUN touch README.md && mkdir -p src/majakka && echo '__version__ = "0"' > src/majakka/__init__.py \
 && pip wheel --wheel-dir /wheels --no-binary lxml,xmlsec ".[postgres,saml]" \
 && rm -f /wheels/majakka-*.whl
# 2) The application itself.
COPY README.md ./
COPY src ./src
RUN pip wheel --wheel-dir /wheels --no-deps .

# ---- runtime -------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS runtime
ARG VERSION=dev
LABEL org.opencontainers.image.title="majakka" \
      org.opencontainers.image.description="Modular lab oversight and patch orchestration" \
      org.opencontainers.image.version="${VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MAJAKKA_CONFIG_FILE=/config/majakka.yaml \
    MAJAKKA_DATA_DIR=/data \
    MAJAKKA_SECRETS_DIR=/run/secrets

RUN apt-get update \
 && apt-get install -y --no-install-recommends openssh-client tini \
      libxml2 libxslt1.1 libxmlsec1 libxmlsec1-openssl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home /data --shell /usr/sbin/nologin majakka \
 && mkdir -p /config /data /plugins \
 && chown majakka:majakka /data

COPY --from=build /wheels /wheels
RUN pip install /wheels/*.whl && rm -rf /wheels \
 && python -c "import xmlsec, onelogin.saml2.auth"

USER majakka
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8080 8443

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4).status==200 else 1)"

# The commit it was built from, shown in the sidebar: scripts/deploy-dev.sh passes it. Last, so
# that a new commit rebuilds nothing else.
ARG COMMIT=""
ENV MAJAKKA_COMMIT=${COMMIT}

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["majakka", "serve"]
