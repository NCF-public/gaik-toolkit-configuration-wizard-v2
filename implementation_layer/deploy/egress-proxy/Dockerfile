# The way out for the agents' pods: a proxy that opens connections only to the
# hosts on its list. See ../openshift/egress-proxy.yaml.
FROM alpine:3.23

RUN apk upgrade --no-cache && apk add --no-cache squid

COPY squid.conf /etc/squid/squid.conf

USER 1001
EXPOSE 3128
ENTRYPOINT ["squid", "-N", "-f", "/etc/squid/squid.conf"]
