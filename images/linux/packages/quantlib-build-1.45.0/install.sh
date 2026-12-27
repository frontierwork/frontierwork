apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  build-essential=12.10ubuntu1 \
  gcc=4:13.2.0-7ubuntu1 \
  g++=4:13.2.0-7ubuntu1 \
  cmake=3.28.3-1build7 \
  ninja-build=1.11.1-2 \
  ccache=4.9.1-1 \
  pkg-config=1.8.1-2build1 \
  libboost-dev=1.83.0.1ubuntu2 \
  libboost-test-dev=1.83.0.1ubuntu2 \
  libboost-system-dev=1.83.0.1ubuntu2 \
  libboost-timer-dev=1.83.0.1ubuntu2
rm -rf /var/lib/apt/lists/*
printf '%s\n' \
  '#!/bin/sh' \
  'set -eu' \
  'echo "g++: $(g++ --version | head -n 1)"' \
  'echo "cmake: $(cmake --version | head -n 1)"' \
  'echo "ninja: $(ninja --version)"' \
  'echo "boost: $(dpkg-query -W -f=\${Version} libboost-dev)"' \
  > /usr/local/bin/quantlib-toolchain
chmod 755 /usr/local/bin/quantlib-toolchain
