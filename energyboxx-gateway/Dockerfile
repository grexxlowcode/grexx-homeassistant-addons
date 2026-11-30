ARG BUILD_FROM
FROM $BUILD_FROM

ARG BUILD_ARCH
ARG FRP_VERSION=0.72.0

RUN apk add --no-cache python3 py3-websocket-client py3-paho-mqtt nginx

# frpc matches the tunnel server's frp version; Alpine's frp package lags behind.
RUN set -eux; \
    case "${BUILD_ARCH}" in \
      aarch64) arch=arm64; sum=02180b857480302fd934e9ddbd50fe2f73229f99062f88756abc6de9df5e95cf ;; \
      amd64) arch=amd64; sum=daf719b32ca2778770bb92955e231a07414d754378b9af328aa2642862479804 ;; \
      *) echo "unsupported architecture ${BUILD_ARCH}"; exit 1 ;; \
    esac; \
    wget -qO /tmp/frp.tar.gz "https://github.com/fatedier/frp/releases/download/v${FRP_VERSION}/frp_${FRP_VERSION}_linux_${arch}.tar.gz"; \
    echo "${sum}  /tmp/frp.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/frp.tar.gz -C /tmp; \
    install -m 755 "/tmp/frp_${FRP_VERSION}_linux_${arch}/frpc" /usr/local/bin/frpc; \
    rm -rf /tmp/frp*

WORKDIR /app

COPY gateway.py setup_page.py remote.py setup.html nginx.conf create_dashboard.py dashboard.json ca.crt icon.png ./

CMD ["/usr/bin/with-contenv", "python3", "/app/gateway.py"]
