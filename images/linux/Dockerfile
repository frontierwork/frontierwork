FROM ubuntu:24.04@sha256:9c7f200c07e3d4a03e7249d2c16bf66a51120fb876aa2242cf31451412543289

ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8 TZ=Etc/UTC

ARG APT_MIRROR=
ARG APT_SNAPSHOT=

RUN if [ -n "${APT_SNAPSHOT}" ]; then \
      base="https://snapshot.ubuntu.com/ubuntu/${APT_SNAPSHOT}/"; \
    elif [ -n "${APT_MIRROR}" ]; then \
      case "$(dpkg --print-architecture)" in amd64) kind=ubuntu ;; *) kind=ubuntu-ports ;; esac; \
      base="https://${APT_MIRROR}/${kind}/"; \
    else \
      base=""; \
    fi \
    && if [ -n "${base}" ]; then \
      sed -i -E \
        -e "s#http://(archive|security)\.ubuntu\.com/ubuntu/?#${base}#" \
        -e "s#http://ports\.ubuntu\.com/ubuntu-ports/?#${base}#" \
        /etc/apt/sources.list.d/ubuntu.sources \
      && grep -qF "${base}" /etc/apt/sources.list.d/ubuntu.sources \
      && ! grep -Eq "(archive|security|ports)\.ubuntu\.com" /etc/apt/sources.list.d/ubuntu.sources \
      && apt-get -o Acquire::Retries=5 -o Acquire::https::Verify-Peer=false -o Acquire::https::Verify-Host=false update \
      && apt-get -o Acquire::Retries=5 -o Acquire::https::Verify-Peer=false -o Acquire::https::Verify-Host=false \
        install -y --no-install-recommends ca-certificates; \
    else \
      apt-get -o Acquire::Retries=5 update \
      && apt-get -o Acquire::Retries=5 install -y --no-install-recommends ca-certificates; \
    fi \
    && apt-get -o Acquire::Retries=5 update && apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
      curl \
      git \
      python3 \
      python3-venv \
      tzdata \
      gnupg \
      software-properties-common \
      xvfb \
      xfce4 \
      xfce4-terminal \
      dbus-x11 \
      xdotool \
      wmctrl \
      procps \
      imagemagick \
      webp \
      fonts-dejavu-core \
      fonts-liberation \
      fonts-noto-cjk \
      nodejs \
      npm \
      ripgrep \
    && add-apt-repository -y -n ppa:xtradeb/apps \
    && apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 install -y --no-install-recommends chromium \
    && rm -f /etc/apt/sources.list.d/xtradeb-ubuntu-apps-noble.* \
    && rm -rf /var/lib/apt/lists/*

RUN for p in python3 git curl node npm rg Xvfb startxfce4 xfce4-terminal xdotool wmctrl import chromium pgrep pkill; do \
      command -v "$p" >/dev/null || { echo "missing $p"; exit 1; }; \
    done \
    && test -x /usr/bin/chromium

WORKDIR /root
