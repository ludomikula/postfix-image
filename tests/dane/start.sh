# Signs two zones and a root, serves them behind a validating resolver and
# receives their mail. The trust anchor of bogus.test is not the key that signed
# it. Postfix asks for the root's NS record to see that the resolver validates.
set -eu
ADDRESS=10.231.61.54
mkdir -p /lab /certs
cd /lab

openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=mx -keyout /certs/relay.pem -out mx.crt 2>/dev/null
cat mx.crt >> /certs/relay.pem
MATCHING=$(openssl x509 -in mx.crt -noout -pubkey | openssl pkey -pubin -outform der | sha256sum | cut -d' ' -f1)
OTHER=$(printf other | sha256sum | cut -d' ' -f1)

for zone in dane.test bogus.test; do
  {
    printf '$ORIGIN %s.\n$TTL 60\n@ SOA ns hostmaster 1 3600 600 86400 60\n@ NS ns\nns A %s\n' $zone $ADDRESS
    for name in good bad plain unusable; do printf '%s MX 10 mx-%s\nmx-%s A %s\n' $name $name $name $ADDRESS; done
    printf '_25._tcp.mx-good TLSA 3 1 1 %s\n_25._tcp.mx-bad TLSA 3 1 1 %s\n' $MATCHING $OTHER
    # Usage 1 is one that Postfix cannot use.
    printf '_25._tcp.mx-unusable TLSA 1 1 1 %s\n' $OTHER
  } > $zone.zone
  ldns-signzone $zone.zone "$(ldns-keygen -a ECDSAP256SHA256 -k $zone)"
done
cat Kdane.test.+*.ds > anchors
cat "$(ldns-keygen -a ECDSAP256SHA256 -k bogus.test).ds" >> anchors
printf '$ORIGIN .\n$TTL 60\n@ SOA ns. hostmaster. 1 3600 600 86400 60\n@ NS ns.\nns. A %s\n' $ADDRESS > root.zone
KEY=$(ldns-keygen -a ECDSAP256SHA256 -k .)
ldns-signzone -o . root.zone "$KEY"
cat "$KEY.ds" >> anchors

cat > nsd.conf <<END
server:
  ip-address: 127.0.0.1@5353
  username: ""
  zonesdir: "/lab"
remote-control:
  control-enable: no
zone:
  name: "."
  zonefile: root.zone.signed
zone:
  name: dane.test
  zonefile: dane.test.zone.signed
zone:
  name: bogus.test
  zonefile: bogus.test.zone.signed
END
cat > unbound.conf <<END
server:
  interface: 0.0.0.0
  access-control: 10.231.0.0/16 allow
  do-not-query-localhost: no
  username: ""
  chroot: ""
  local-zone: "test." nodefault
  module-config: "validator iterator"
  trust-anchor-file: "/lab/anchors"
stub-zone:
  name: "."
  stub-addr: 127.0.0.1@5353
stub-zone:
  name: "dane.test"
  stub-addr: 127.0.0.1@5353
stub-zone:
  name: "bogus.test"
  stub-addr: 127.0.0.1@5353
END
nsd -c /lab/nsd.conf
# The receiver of the other stand-ins, which offers STARTTLS on every port but MX_PORT.
python3 -c 'import sys; sys.path.insert(0, "/peers"); import peers; peers.MX_PORT = None; peers.TCP(("", 25), peers.Receiver).serve_forever()' &
exec unbound -d -c /lab/unbound.conf
