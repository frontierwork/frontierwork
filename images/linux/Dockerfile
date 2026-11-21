FROM ubuntu:24.04@sha256:9c7f200c07e3d4a03e7249d2c16bf66a51120fb876aa2242cf31451412543289

ENV APT_SNAPSHOT=20261120T000000Z
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8 TZ=Etc/UTC

ARG APT_MIRROR=

RUN base="https://snapshot.ubuntu.com/ubuntu/${APT_SNAPSHOT}/" \
    && if [ -n "${APT_MIRROR}" ]; then \
         case "$(dpkg --print-architecture)" in amd64) kind=ubuntu ;; *) kind=ubuntu-ports ;; esac; \
         base="https://${APT_MIRROR}/${kind}/"; \
       fi \
    && sed -i -E \
      -e "s#http://(archive|security)\.ubuntu\.com/ubuntu/?#${base}#" \
      -e "s#http://ports\.ubuntu\.com/ubuntu-ports/?#${base}#" \
      /etc/apt/sources.list.d/ubuntu.sources \
    && grep -qF "${base}" /etc/apt/sources.list.d/ubuntu.sources \
    && ! grep -Eq "(archive|security|ports)\.ubuntu\.com" /etc/apt/sources.list.d/ubuntu.sources \
    && apt-get -o Acquire::https::Verify-Peer=false -o Acquire::https::Verify-Host=false update \
    && apt-get -o Acquire::https::Verify-Peer=false -o Acquire::https::Verify-Host=false \
      install -y --no-install-recommends \
      ca-certificates=20260816ubuntu0.24.04.2 \
    && apt-get update && apt-get install -y --no-install-recommends \
      curl=8.5.0-2ubuntu10.16 \
      git=1:2.43.0-1ubuntu7.4 \
      python3=3.12.3-0ubuntu2.1 \
      python3-venv=3.12.3-0ubuntu2.1 \
      tzdata=2026e-0ubuntu0.24.04.1 \
    && rm -rf /var/lib/apt/lists/*

RUN apt-get update && apt-get install -y --no-install-recommends \
      gnupg=2.4.4-2ubuntu17.6 \
      software-properties-common=0.99.49.4 \
    && add-apt-repository -y -n ppa:xtradeb/apps \
    && sed -i -E \
      "s#https?://ppa\.launchpadcontent\.net/xtradeb/apps/ubuntu/?#https://snapshot.ppa.launchpadcontent.net/xtradeb/apps/ubuntu/${APT_SNAPSHOT}/#" \
      /etc/apt/sources.list.d/xtradeb-ubuntu-apps-noble.sources \
    && grep -q "snapshot.ppa.launchpadcontent.net/xtradeb/apps/ubuntu/${APT_SNAPSHOT}/" \
      /etc/apt/sources.list.d/xtradeb-ubuntu-apps-noble.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
      xvfb=2:21.1.12-1ubuntu1.9 \
      xfce4=4.18 \
      xfce4-terminal=1.1.3-1build1 \
      dbus-x11=1.14.10-4ubuntu4.1 \
      xdotool=1:3.20160805.1-5build1 \
      wmctrl=1.07-7ubuntu3 \
      procps=2:4.0.4-4ubuntu3.3 \
      imagemagick=8:6.9.12.98+dfsg1-5.2build2 \
      webp=1.3.2-0.4build3 \
      fonts-dejavu-core=2.37-8 \
      fonts-liberation=1:2.1.5-3 \
      fonts-noto-cjk=1:20230817+repack1-3 \
      chromium=156.0.8078.73-1xtradeb1.2404.1 \
      nodejs=18.19.1+dfsg-6ubuntu5 \
      npm=9.2.0~ds1-2 \
      ripgrep=14.1.0-1 \
    && rm -rf /var/lib/apt/lists/*

RUN for p in python3 git curl node npm rg Xvfb startxfce4 xfce4-terminal xdotool wmctrl import chromium pgrep pkill; do \
      command -v "$p" >/dev/null || { echo "missing $p"; exit 1; }; \
    done \
    && test -x /usr/bin/chromium

WORKDIR /workspace
