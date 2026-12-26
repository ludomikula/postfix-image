# Hardened Postfix without a shell. See README.md.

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
FROM alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e AS builder
RUN addgroup -g 10025 -S postfix \
 && adduser -u 10025 -S -D -H -h /var/spool/postfix -s /sbin/nologin -G postfix postfix \
 && addgroup -g 10026 -S postdrop \
 && addgroup -g 10030 -S mail-clients \
 && addgroup -g 10031 -S mail-submission \
 && addgroup -g 10032 -S mail-stats \
 && apk add --no-cache postfix=3.11.8-r0 postfix-pgsql=3.11.8-r0 \
      postfix-ldap=3.11.8-r0 postfix-mysql=3.11.8-r0 postfix-sqlite=3.11.8-r0 postfix-pcre=3.11.8-r0 libsasl=2.1.28-r9 ca-certificates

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
