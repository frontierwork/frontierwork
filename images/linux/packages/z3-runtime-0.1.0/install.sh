#!/bin/bash
set -euo pipefail

apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  build-essential=12.10ubuntu1 \
  g++=4:13.2.0-7ubuntu1 \
  cmake=3.28.3-1build7 \
  ninja-build=1.11.1-2 \
  ccache=4.9.1-1 \
  libgmp-dev=2:6.3.0+dfsg-2ubuntu6.1 \
  python3-dev=3.12.3-0ubuntu2.1
rm -rf /var/lib/apt/lists/*

mkdir -p /opt/z3-ccache /tmp/ccache-local
cat > /etc/ccache.conf <<'CCEOF'
remote_storage = file:///opt/z3-ccache
base_dir = /
hash_dir = false
max_size = 4G
sloppiness = time_macros,include_file_mtime,include_file_ctime,file_macro
CCEOF
chmod 0644 /etc/ccache.conf

rm -rf /tmp/z3-seed
mkdir -p /tmp/z3-seed
tar -xzf files/z3-s0.tar.gz --strip-components=1 -C /tmp/z3-seed
rm -f files/z3-s0.tar.gz
(
  cd /tmp/z3-seed
  CCACHE_DIR=/tmp/ccache-local cmake -B build-rel -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_COMPILER=/usr/bin/c++ \
    -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
    -DZ3_INCLUDE_GIT_HASH=OFF \
    -DZ3_INCLUDE_GIT_DESCRIBE=OFF \
    -DZ3_BUILD_LIBZ3_SHARED=ON \
    -DZ3_USE_LIB_GMP=ON
  CCACHE_DIR=/tmp/ccache-local ninja -C build-rel -j"$(nproc)" z3 libz3
  rm -rf build-rel
  CCACHE_DIR=/tmp/ccache-local cmake -B build-rwdi -G Ninja \
    -DCMAKE_BUILD_TYPE=RelWithDebInfo \
    -DCMAKE_CXX_COMPILER=/usr/bin/c++ \
    -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
    -DZ3_INCLUDE_GIT_HASH=OFF \
    -DZ3_INCLUDE_GIT_DESCRIBE=OFF \
    -DZ3_BUILD_LIBZ3_SHARED=ON \
    -DZ3_USE_LIB_GMP=ON
  CCACHE_DIR=/tmp/ccache-local ninja -C build-rwdi -j"$(nproc)" z3 libz3
  rm -rf build-rwdi
)
rm -rf /tmp/z3-seed /tmp/ccache-local
chmod -R a+rX,go-w /opt/z3-ccache

for tool in gcc g++ cc c++; do
  ln -sf /usr/bin/ccache "/usr/local/bin/$tool"
done

cat > /etc/ccache.conf <<'CCEOF'
remote_storage = file:///opt/z3-ccache|read-only
base_dir = /
hash_dir = false
max_size = 4G
sloppiness = time_macros,include_file_mtime,include_file_ctime,file_macro
CCEOF
chmod 0644 /etc/ccache.conf

printf '%s\n' '#!/bin/sh' 'echo "z3-toolchain-0.1.0"' 'g++ --version | head -n 1' 'cmake --version | head -n 1' 'ninja --version' > /usr/local/bin/z3-toolchain
chmod 0755 /usr/local/bin/z3-toolchain
