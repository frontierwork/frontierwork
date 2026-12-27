#!/bin/bash
set -euo pipefail

apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  build-essential=12.10ubuntu1 \
  g++=4:13.2.0-7ubuntu1 \
  autoconf=2.71-3 \
  flex=2.6.4-8.2build1 \
  bison=2:3.8.2+dfsg-1ubuntu0.24.04.1 \
  libfl2=2.6.4-8.2build1 \
  libfl-dev=2.6.4-8.2build1 \
  help2man=1.49.3 \
  zlib1g-dev=1:1.3.dfsg-3.1ubuntu2.3 \
  ccache=4.9.1-1 \
  python3-distro=1.9.0-1 \
  iverilog=12.0-2build2
rm -rf /var/lib/apt/lists/*

mkdir -p /opt/verilator-ccache /tmp/ccache-local
cat > /etc/ccache.conf <<'CCEOF'
remote_storage = file:///opt/verilator-ccache
base_dir = /
hash_dir = false
max_size = 4G
sloppiness = pch_defines,time_macros,include_file_mtime,include_file_ctime,file_macro
CCEOF
chmod 0644 /etc/ccache.conf

rm -rf /tmp/verilator-seed
mkdir -p /tmp/verilator-seed
tar -xzf files/verilator-s0.tar.gz --strip-components=1 -C /tmp/verilator-seed
rm -f files/verilator-s0.tar.gz
(
  cd /tmp/verilator-seed
  autoconf
  ./configure --quiet
  CCACHE_DIR=/tmp/ccache-local make -C src -j"$(nproc)" ../bin/verilator_bin
)
rm -rf /tmp/verilator-seed /tmp/ccache-local
chmod -R a+rX,go-w /opt/verilator-ccache

cat > /etc/ccache.conf <<'CCEOF'
remote_storage = file:///opt/verilator-ccache|read-only
base_dir = /
hash_dir = false
max_size = 4G
sloppiness = pch_defines,time_macros,include_file_mtime,include_file_ctime,file_macro
CCEOF
chmod 0644 /etc/ccache.conf

printf '%s\n' '#!/bin/sh' 'echo "verilator-toolchain-0.1.0"' 'g++ --version | head -n 1' 'autoconf --version | head -n 1' 'flex --version' 'bison --version | head -n 1' > /usr/local/bin/verilator-toolchain
chmod 0755 /usr/local/bin/verilator-toolchain
