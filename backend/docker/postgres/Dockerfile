# PostgreSQL 16 (Alpine) + pgvector, compiled from source.
#
# Why not the pgvector/pgvector image: that image is Debian (glibc) while the existing data volume
# was initialised by postgres:16-alpine (musl). Different C libraries sort text differently, so
# reusing the volume could silently corrupt text indexes. Building pgvector into the same Alpine
# base keeps the volume valid with no reload. (docs/AGENT_DESIGN.md §7.2)
FROM postgres:16-alpine
ARG PGVECTOR_VERSION=0.8.1
RUN apk add --no-cache --virtual .build-deps git build-base \
 && git clone --branch "v${PGVECTOR_VERSION}" --depth 1 https://github.com/pgvector/pgvector.git /tmp/pgvector \
 && cd /tmp/pgvector \
 && make OPTFLAGS="" with_llvm=no \
 && make install with_llvm=no \
 && cd / && rm -rf /tmp/pgvector && apk del .build-deps
