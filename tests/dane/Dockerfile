# DNSSEC lab of test t35. Test code, not part of the image.
FROM alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
RUN apk add --no-cache drill ldns-tools nsd openssl python3 unbound
CMD ["sh", "/dane/start.sh"]
