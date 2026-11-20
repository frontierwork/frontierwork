# The FrontierWork Linux base images. Build them with
#
#     python3 -m frontierwork base
#
# Two targets, one platform:
#
#   shell    Ubuntu 24.04 LTS plus what every task needs
#   desktop  shell plus the desktop a computer-use agent operates
#
# Three pins make a rebuild install the same programs: the digest of the Ubuntu
# image, the instant at which apt reads the archive (APT_SNAPSHOT), and the
# version of every package named below.
#
# Changing a line here changes every task: raise BASE_REVISION in
# frontierwork/spec.py with it. bases/README.md gives the reasons for each
# choice.

FROM ubuntu:24.04@sha256:9c7f200c07e3d4a03e7249d2c16bf66a51120fb876aa2242cf31451412543289 AS shell

# apt reads the Ubuntu archive as it stood at this instant, here and in every
# task image built on top.
ENV APT_SNAPSHOT=20261120T000000Z
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8 TZ=Etc/UTC

# The snapshot server speaks HTTPS only and the Ubuntu image holds no CA
# certificates, so the first two apt calls skip the TLS check to fetch them.
# apt still verifies the archive signature on every index and package. The
# third call checks TLS as usual.
RUN sed -i -E \
      -e "s#http://(archive|security)\.ubuntu\.com/ubuntu/?#https://snapshot.ubuntu.com/ubuntu/${APT_SNAPSHOT}/#" \
      -e "s#http://ports\.ubuntu\.com/ubuntu-ports/?#https://snapshot.ubuntu.com/ubuntu/${APT_SNAPSHOT}/#" \
      /etc/apt/sources.list.d/ubuntu.sources \
    && grep -q "snapshot.ubuntu.com/ubuntu/${APT_SNAPSHOT}/" /etc/apt/sources.list.d/ubuntu.sources \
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

WORKDIR /workspace


FROM shell AS desktop

# Ubuntu's own chromium-browser and firefox packages only install a snap, and a
# snap does not run in a container. ppa:xtradeb/apps ships Chromium as a .deb
# with the launcher at /usr/bin/chromium. The PPA keeps only its newest build,
# so apt reads it at the same instant as the archive.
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
      imagemagick=8:6.9.12.98+dfsg1-5.2build2 \
      webp=1.3.2-0.4build3 \
      fonts-dejavu-core=2.37-8 \
      fonts-liberation=1:2.1.5-3 \
      fonts-noto-cjk=1:20230817+repack1-3 \
      chromium=156.0.8078.73-1xtradeb1.2404.1 \
    && rm -rf /var/lib/apt/lists/*
