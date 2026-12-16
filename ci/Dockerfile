FROM eclipse-temurin:21-jre@sha256:cff19e6215689161eb6162c11b86b0c60ddf802164f2eaf48d570f8fb79a36c5 AS app
FROM eclipse-temurin:25-jre-noble@sha256:4d4dcd22a86e89648ddee73ca484ae307df38d26c33a7475fe0b0458d2da2c0e AS proxy
FROM postgres:18.4-bookworm@sha256:882236b897e39051d2368c5ccc6cda944904723506b2dfc97f2a8f5bc9afa382 AS installation
RUN rm -f /etc/apt/sources.list.d/pgdg* && apt-get -o APT::Update::Error-Mode=any update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3 curl nginx openssl \
 && rm -rf /var/lib/apt/lists/*
COPY --from=app /opt/java/openjdk /opt/java/openjdk
COPY --from=proxy /opt/java/openjdk /opt/java/velocity
RUN install -d -m 0700 -o postgres -g postgres /out
ENV PATH=/opt/java/openjdk/bin:$PATH JAVA25_HOME=/opt/java/velocity PG_BIN=/usr/lib/postgresql/18/bin HOME=/tmp
USER postgres
WORKDIR /tool
ENTRYPOINT ["python3", "-B", "ci/installation.py", "--assets", "/assets", "--report", "/out/acceptance.json", "--runtime", "/runtime"]

FROM installation AS browser
USER root
COPY --from=proxy /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    sed -i 's|http://deb.debian.org/|https://deb.debian.org/|g' /etc/apt/sources.list.d/debian.sources \
 && apt-get -o APT::Update::Error-Mode=any update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends chromium chromium-driver python3-selenium \
 && rm -rf /var/lib/apt/lists/*
USER postgres
