# Hardened Postfix without a shell. See README.md.

# The latest stable Alpine, never edge. The release workflow passes name@digest.
ARG ALPINE_IMAGE=alpine:latest

# The start-up program: build, vet and test it. An untested function fails the build.
FROM golang:1.27.5-alpine3.25@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS init-build
WORKDIR /src
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOFLAGS=-trimpath
COPY init/ ./
RUN test -z "$(gofmt -l .)" || { gofmt -d .; exit 1; }
RUN go vet ./... \
 && go test -coverprofile=/tmp/cover.out ./... \
 && go tool cover -func=/tmp/cover.out | tee /tmp/cover.txt \
 && awk '$NF == "0.0%" && $2 != "main" && $2 != "execMaster" { print "untested function: " $0; bad = 1 } END { exit bad }' /tmp/cover.txt \
 && go build -ldflags='-s -w' -o /postfix-init .

# Alpine with Postfix installed. Also the tools image for the queue (README).
FROM ${ALPINE_IMAGE} AS builder
# Stable releases only: edge calls itself x.y.0_alphaDATE and uses the edge repositories.
RUN if ! grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+' /etc/alpine-release || grep -q '/edge/' /etc/apk/repositories; then \
      echo "not a stable Alpine release: $(cat /etc/alpine-release)" >&2; exit 1; fi
# The upgrade covers the packages of the base image, which apk add would leave as they are.
RUN addgroup -g 10025 -S postfix \
 && adduser -u 10025 -S -D -H -h /var/spool/postfix -s /sbin/nologin -G postfix postfix \
 && addgroup -g 10026 -S postdrop \
 && addgroup -g 10030 -S mail-clients \
 && addgroup -g 10031 -S mail-submission \
 && addgroup -g 10032 -S mail-stats \
 && apk upgrade --no-cache \
 && apk add --no-cache postfix postfix-pgsql postfix-ldap postfix-mysql \
      postfix-sqlite postfix-pcre libsasl ca-certificates

# The files of the runtime image, copied one by one.
FROM builder AS rootfs
COPY assemble.sh /usr/local/bin/assemble.sh
RUN sh /usr/local/bin/assemble.sh /rootfs

FROM scratch AS runtime
COPY --from=rootfs /rootfs/ /
COPY --from=init-build /postfix-init /postfix-init
ENTRYPOINT ["/postfix-init"]
STOPSIGNAL SIGTERM
EXPOSE 25 587 465
HEALTHCHECK --interval=30s --timeout=15s --retries=3 --start-period=20s CMD ["/postfix-init", "healthcheck"]
