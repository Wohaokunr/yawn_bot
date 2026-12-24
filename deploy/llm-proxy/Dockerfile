FROM scratch
COPY --chmod=0555 mihomo /mihomo
COPY --chmod=0444 ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
ENTRYPOINT ["/mihomo", "-d", "/etc/mihomo/state", "-f", "/etc/mihomo/config.yaml"]
