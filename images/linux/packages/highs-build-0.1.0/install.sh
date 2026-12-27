#!/usr/bin/env bash
set -euo pipefail

apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  build-essential=12.10ubuntu1 \
  gcc=4:13.2.0-7ubuntu1 \
  g++=4:13.2.0-7ubuntu1 \
  cmake=3.28.3-1build7 \
  ninja-build=1.11.1-2 \
  ccache=4.9.1-1 \
  pkg-config=1.8.1-2build1 \
  zlib1g-dev=1:1.3.dfsg-3.1ubuntu2.3
rm -rf /var/lib/apt/lists/*

cat > /etc/ccache.conf << "CCEOF"
max_size = 2G
no_hash_dir = true
base_dir = /
CCEOF

python3 -c 'from pathlib import Path
p = Path("/usr/local/bin/highs-toolchain")
p.write_text("#!/usr/bin/env bash\nset -euo pipefail\ng++ --version | head -n 1\ncmake --version | head -n 1\nninja --version\nccache --version | head -n 1\n")
p.chmod(0o755)
'
