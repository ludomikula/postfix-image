# LDAP server of test t28. Test code, not part of the image.
FROM alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
RUN apk add --no-cache openldap openldap-back-mdb
COPY slapd.conf access.ldif /srv/
RUN mkdir /srv/db && slapadd -f /srv/slapd.conf -l /srv/access.ldif
CMD ["slapd", "-f", "/srv/slapd.conf", "-h", "ldap:///", "-d", "stats"]
